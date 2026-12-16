"""告警管理接口（仅本机回环，不暴露公网）。

GET /api/alarms/health        状态视图
GET /api/alarms/events        最近事件
GET /api/alarms/ingest-token  入站 token（供同机后端读取）
"""

from __future__ import annotations

from typing import Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.alarm.service import AlarmManager
from app.alarm.store import list_alarms

router = APIRouter(prefix="/api/alarms", tags=["设备故障告警"])

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "::ffff:127.0.0.1"})
_LOCAL_PAGE_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _manager(request: Request) -> Optional[AlarmManager]:
    return getattr(request.app.state, "alarm", None)


def _is_allowed_origin(origin: str) -> bool:
    """仅放行无 Origin（curl/本机脚本）或本机 http(s) 页面；拒绝 Origin: null（file:// 盗取）。"""
    if not origin:
        return True
    if origin.lower() == "null":
        return False
    parsed = urlsplit(origin)
    if parsed.scheme not in {"http", "https"}:
        return False
    return (parsed.hostname or "") in _LOCAL_PAGE_HOSTS


def _admin_denied(request: Request) -> Optional[JSONResponse]:
    host = request.client.host if request.client else ""
    if host not in _LOOPBACK_HOSTS:
        return JSONResponse(
            status_code=403, content={"ok": False, "detail": "管理接口仅允许本机访问"}
        )
    origin = request.headers.get("origin") or ""
    if not _is_allowed_origin(origin):
        return JSONResponse(
            status_code=403,
            content={"ok": False, "detail": "拒绝非本机页面访问管理接口"},
        )
    return None


def _limit_of(raw: Optional[str]) -> int:
    try:
        number = int(float(raw)) if raw is not None else 50
    except (TypeError, ValueError):
        return 50
    return max(1, min(200, number))


@router.get(
    "/health",
    summary="告警子系统状态",
    description="查看告警入站是否在跑、队列与配置摘要。无需参数；仅本机（127.0.0.1）可访问。",
)
async def alarm_health(request: Request):
    denied = _admin_denied(request)
    if denied is not None:
        return denied
    manager = _manager(request)
    if manager is None:
        return {"ok": True, "running": False}
    return manager.status_view(str(request.base_url))


@router.get(
    "/events",
    summary="最近故障事件",
    description=(
        "分页查看最近入站事件（含诊断结果）。可选查询参数 limit（1–200，默认 50）。"
        "仅本机（127.0.0.1）可访问。"
    ),
)
async def alarm_events(request: Request):
    denied = _admin_denied(request)
    if denied is not None:
        return denied
    manager = _manager(request)
    if manager is None:
        return JSONResponse(
            status_code=503, content={"ok": False, "detail": "告警子系统尚未就绪"}
        )
    items = list_alarms(manager.settings.data_root, _limit_of(request.query_params.get("limit")))
    return {"ok": True, "count": len(items), "items": [item.to_dict() for item in items]}


@router.get(
    "/ingest-token",
    summary="读取入站 token",
    description=(
        "无需任何参数，直接 Execute 即可。"
        "返回 JSON 里的 `token` 字段，填到 `/hooks/mes/alarms` 的 "
        "`Authorization: Bearer <token>` 或 `X-Alarm-Token`。"
        "安全限制：仅允许本机回环访问（127.0.0.1 / ::1）；"
        "远程同事不能从自己电脑直调，需运维在服务器本机执行或代发 token。"
    ),
    responses={
        200: {
            "description": "成功；body 含 token / token_path / configured",
            "content": {
                "application/json": {
                    "example": {
                        "ok": True,
                        "token": "a1b2c3d4e5...",
                        "token_path": "/data/credentials/alarm_ingest.token",
                        "configured": True,
                    }
                }
            },
        },
        403: {"description": "非本机访问被拒绝"},
        503: {"description": "告警子系统尚未就绪"},
    },
)
async def alarm_ingest_token(request: Request):
    denied = _admin_denied(request)
    if denied is not None:
        return denied
    manager = _manager(request)
    if manager is None:
        return JSONResponse(
            status_code=503, content={"ok": False, "detail": "告警子系统尚未就绪"}
        )
    return {
        "ok": True,
        "token": manager.settings.token,
        "token_path": str(manager.settings.token_path),
        "configured": bool(manager.settings.token),
    }
