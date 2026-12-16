"""MES 故障事件入站 Webhook。

POST /hooks/mes/alarms         MES 推送故障事件（Bearer token，快 ACK 后入队）
GET  /hooks/mes/alarms/health  公开健康探针（不泄露业务数据）
"""

from __future__ import annotations

import datetime as dt
import hmac
import logging
import re
from typing import Annotated, Optional

from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from app.alarm.service import INGEST_PATH, SERVICE_NAME, AlarmManager
from app.alarm.store import reserve_alarm
from app.alarm.types import AppError, parse_alarm_payload
from app.alarm.util import now_sec
from app.schemas.alarm_ingest import (
    ALARM_INGEST_EXAMPLE_FAULT,
    ALARM_INGEST_EXAMPLE_RECOVERY,
    AlarmIngestRequest,
    AlarmIngestResponse,
)

logger = logging.getLogger(__name__)

MAX_BODY = 256 * 1024
_BEARER_RE = re.compile(r"^Bearer\s+(.+)$", re.IGNORECASE)

# 入站走 Request 原始 body（先限流再解析），OpenAPI 需内联 schema，
# 否则 $ref AlarmIngestRequest 不会进入 components，Swagger 会退化成 "string"。
_INGEST_REQUEST_BODY_OPENAPI = {
    "required": True,
    "content": {
        "application/json": {
            "schema": AlarmIngestRequest.model_json_schema(),
            "example": ALARM_INGEST_EXAMPLE_FAULT,
            "examples": {
                "fault": {
                    "summary": "故障上报（常用）",
                    "description": "必填：event_id / equipment_code / fault_code / occurred_at",
                    "value": ALARM_INGEST_EXAMPLE_FAULT,
                },
                "recovery": {
                    "summary": "恢复 / 消警",
                    "description": "cleared=true 时走恢复卡片逻辑",
                    "value": ALARM_INGEST_EXAMPLE_RECOVERY,
                },
            },
        }
    },
}

router = APIRouter()


def _manager(request: Request) -> Optional[AlarmManager]:
    return getattr(request.app.state, "alarm", None)


def _json(status_code: int, payload: dict) -> JSONResponse:
    return JSONResponse(status_code=status_code, content=payload)


def _read_ingest_token(
    authorization: Optional[str],
    x_alarm_token: Optional[str],
) -> str:
    auth = (authorization or "").strip()
    match = _BEARER_RE.match(auth)
    if match:
        return match.group(1).strip()
    return (x_alarm_token or "").strip()


def _secrets_equal(expected: str, actual: str) -> bool:
    """常量时间比较；长度不同时返回 False（避免 compare_digest 抛 ValueError → 500）。"""
    if not expected or not actual:
        return False
    left = expected.encode("utf-8")
    right = actual.encode("utf-8")
    if len(left) != len(right):
        return False
    return hmac.compare_digest(left, right)


@router.get(
    f"{INGEST_PATH}/health",
    summary="设备故障入站健康探针",
    description="公开探活，不校验 token；返回服务名与入站路径。",
    tags=["设备故障告警"],
)
async def ingest_health() -> dict:
    return {
        "ok": True,
        "service": SERVICE_NAME,
        "ingest": INGEST_PATH,
        "time": dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z"),
    }


@router.post(
    INGEST_PATH,
    summary="MES 故障事件入站",
    description=(
        "MES 推送设备故障 / 恢复事件。鉴权：`Authorization: Bearer <token>` "
        "或请求头 `X-Alarm-Token`（二选一）。校验通过后先落账并立即 200 ACK，"
        "再异步排队做降噪 / AI 诊断 / 企微推送。"
        "同一 `event_id` 幂等；请求体上限 256 KiB。"
    ),
    tags=["设备故障告警"],
    response_model=AlarmIngestResponse,
    # 请求体在函数内限流后再校验；OpenAPI 内联完整 schema + 示例，便于对接方阅读
    openapi_extra={"requestBody": _INGEST_REQUEST_BODY_OPENAPI},
    responses={
        200: {
            "description": "已受理或幂等命中（duplicate=true）",
            "model": AlarmIngestResponse,
            "content": {
                "application/json": {
                    "examples": {
                        "accepted": {
                            "summary": "首次受理",
                            "value": {
                                "ok": True,
                                "accepted": True,
                                "duplicate": False,
                                "event_id": "evt-20260310-001",
                                "status": "queued",
                            },
                        },
                        "duplicate": {
                            "summary": "重复投递（幂等）",
                            "value": {
                                "ok": True,
                                "accepted": False,
                                "duplicate": True,
                                "event_id": "evt-20260310-001",
                                "status": "pushed",
                            },
                        },
                    }
                }
            },
        },
        401: {
            "description": "缺少或错误的 Bearer / X-Alarm-Token",
            "model": AlarmIngestResponse,
            "content": {
                "application/json": {
                    "example": {
                        "ok": False,
                        "code": "unauthorized",
                        "detail": "缺少或错误的 Bearer token",
                    }
                }
            },
        },
        400: {
            "description": "字段不合法（如缺少 event_id、occurred_at 非 ISO-8601、raw 类型错误）",
            "model": AlarmIngestResponse,
            "content": {
                "application/json": {
                    "example": {
                        "ok": False,
                        "code": "invalid_payload",
                        "detail": "缺少必填字段 event_id",
                    }
                }
            },
        },
        413: {
            "description": "请求体超过 256 KiB",
            "model": AlarmIngestResponse,
            "content": {
                "application/json": {
                    "example": {
                        "ok": False,
                        "code": "payload_too_large",
                        "detail": "请求体超过 256 KiB",
                    }
                }
            },
        },
        503: {
            "description": "入站服务未就绪或本机未配置 token",
            "model": AlarmIngestResponse,
            "content": {
                "application/json": {
                    "example": {
                        "ok": False,
                        "code": "ingest_not_ready",
                        "detail": "入站服务尚未就绪",
                    }
                }
            },
        },
    },
)
async def ingest_alarm(
    request: Request,
    authorization: Annotated[
        Optional[str],
        Header(
            description="入站鉴权，格式：Bearer <token>（与 X-Alarm-Token 二选一）",
        ),
    ] = None,
    x_alarm_token: Annotated[
        Optional[str],
        Header(
            alias="X-Alarm-Token",
            description="入站 token 明文（与 Authorization 二选一）",
        ),
    ] = None,
) -> JSONResponse:
    # 先鉴权、再按 Content-Length / 实读体积限流，最后才 JSON 解析，
    # 避免超大 body 先被 Pydantic 吃进内存。
    manager = _manager(request)
    if manager is None or not manager.running:
        return _json(503, {"ok": False, "code": "ingest_not_ready", "detail": "入站服务尚未就绪"})
    if not manager.settings.token:
        return _json(
            503,
            {"ok": False, "code": "ingest_not_ready", "detail": "入站未就绪：缺少本机 token"},
        )
    if not _secrets_equal(
        manager.settings.token,
        _read_ingest_token(authorization, x_alarm_token),
    ):
        return _json(
            401,
            {"ok": False, "code": "unauthorized", "detail": "缺少或错误的 Bearer token"},
        )

    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > MAX_BODY:
                return _json(
                    413,
                    {"ok": False, "code": "payload_too_large", "detail": "请求体超过 256 KiB"},
                )
        except ValueError:
            pass

    raw = await request.body()
    if len(raw) > MAX_BODY:
        return _json(
            413,
            {"ok": False, "code": "payload_too_large", "detail": "请求体超过 256 KiB"},
        )

    try:
        body = AlarmIngestRequest.model_validate_json(raw)
    except ValidationError:
        return _json(
            400,
            {"ok": False, "code": "invalid_payload", "detail": "请求 JSON 或字段不合法"},
        )
    except ValueError:
        return _json(
            400,
            {"ok": False, "code": "invalid_payload", "detail": "请求体不是合法 JSON"},
        )

    parsed = body.model_dump(exclude_none=True)
    try:
        event = parse_alarm_payload(parsed, now_sec())
    except AppError as exc:
        return _json(400, {"ok": False, "code": exc.code, "detail": exc.message})

    try:
        created, stored = reserve_alarm(manager.settings.data_root, event)
    except Exception:  # noqa: BLE001 - 账本写入失败统一 500
        logger.exception("事件落账失败")
        return _json(500, {"ok": False, "code": "ledger_error", "detail": "事件账本写入失败"})

    if not created:
        # 幂等：同 event_id 重复投递只回当前状态，不重复分析/推送。
        # 若上次入队后来不及处理（如进程重启），重复投递顺带补一次入队。
        manager.enqueue(stored)
        return _json(
            200,
            {
                "ok": True,
                "accepted": False,
                "duplicate": True,
                "event_id": stored.event_id,
                "status": stored.status,
            },
        )

    manager.enqueue(stored)
    return _json(
        200,
        {
            "ok": True,
            "accepted": True,
            "duplicate": False,
            "event_id": stored.event_id,
            "status": "queued",
        },
    )
