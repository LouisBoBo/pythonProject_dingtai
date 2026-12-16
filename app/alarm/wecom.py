"""企业微信 / 消息中心推送。

- webhook：企微群机器人 markdown 卡片（旧通道，保留）
- api：鼎泰消息中心 MessagePush（Title=故障码+描述，Content=AI 根因与方案）
"""

from __future__ import annotations

import ipaddress
import json
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Optional
from urllib.parse import parse_qs, quote, urlsplit

import httpx

if TYPE_CHECKING:
    from app.alarm.settings import AlarmSettings
    from app.alarm.types import AlarmEvent

logger = logging.getLogger(__name__)

HOST = "qyapi.weixin.qq.com"
PATH = "/cgi-bin/webhook/send"
MD_MAX_BYTES = 4090
TRUNCATE_NOTE = "\n\n…（内容过长已截断，完整版见事件记录）"
_SEND_TIMEOUT_SEC = 10.0
# 云元数据 / 链路本地等危险目标；厂区内网私网 IP 仍允许（MessagePush 场景）
_BLOCKED_MSG_API_HOSTNAMES = frozenset(
    {
        "localhost",
        "metadata",
        "metadata.google.internal",
        "instance-data",
    }
)


@dataclass
class WecomDelivery:
    status: str  # sent / dry_run / failed / skipped
    error: str = ""


class WecomConfigError(ValueError):
    pass


def normalize_webhook_key(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    if "://" in text or text.lower().startswith(HOST):
        url = text if "://" in text else f"https://{text}"
        parsed = urlsplit(url)
        if (parsed.hostname or "").lower() != HOST:
            raise WecomConfigError(f"Webhook 须为 {HOST}")
        key = (parse_qs(parsed.query).get("key") or [""])[0].strip()
        if not key:
            raise WecomConfigError("Webhook URL 中缺少 key 参数")
        return key
    return text


def build_webhook_url(key: str) -> str:
    safe = (key or "").strip()
    if not safe:
        raise WecomConfigError("未配置企业微信 Webhook Key")
    return f"https://{HOST}{PATH}?key={quote(safe, safe='')}"


def truncate_bytes(text: str, max_bytes: int) -> str:
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    note_bytes = len(TRUNCATE_NOTE.encode("utf-8"))
    keep = max(0, max_bytes - note_bytes)
    return raw[:keep].decode("utf-8", errors="replace") + TRUNCATE_NOTE


async def deliver_wecom_markdown(
    content: str,
    settings: "AlarmSettings",
) -> WecomDelivery:
    """旧通道：企业微信群机器人 Webhook（markdown）。保留供回切，勿删。"""
    text = str(content or "").strip()
    if not text:
        return WecomDelivery("failed", "告警内容为空，未推送")
    if not settings.wecom_enabled:
        return WecomDelivery("skipped", "未开启企微推送（WECOM_PUSH_ENABLED）")
    try:
        key = normalize_webhook_key(settings.wecom_key)
    except WecomConfigError as exc:
        return WecomDelivery("failed", str(exc))
    if not key:
        return WecomDelivery("skipped", "未配置 Webhook（WECOM_WEBHOOK_KEY）")

    payload = {
        "msgtype": "markdown",
        "markdown": {"content": truncate_bytes(text, MD_MAX_BYTES)},
    }
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if settings.wecom_dry_run:
        logger.info("wecom dry-run markdown %s bytes", len(text.encode("utf-8")))
        return WecomDelivery("dry_run")

    url = build_webhook_url(key)
    headers = {"Content-Type": "application/json; charset=utf-8"}
    async with httpx.AsyncClient(timeout=_SEND_TIMEOUT_SEC, follow_redirects=False) as client:
        for attempt in (1, 2):
            try:
                response = await client.post(url, content=body.encode("utf-8"), headers=headers)
                raw = response.text
                try:
                    errcode = int((json.loads(raw) or {}).get("errcode") or 0)
                except (ValueError, TypeError):
                    errcode = 0 if response.is_success else -1
                if not response.is_success or errcode != 0:
                    raise RuntimeError(raw[:200] or f"HTTP {response.status_code}")
                return WecomDelivery("sent")
            except Exception as exc:  # noqa: BLE001 - 失败后重试一次
                if attempt == 2:
                    return WecomDelivery("failed", str(exc)[:500])
    return WecomDelivery("failed", "企业微信推送失败")


def build_msg_push_title(event: "AlarmEvent") -> str:
    """Title = 设备故障编码 + 故障描述。"""
    code = str(getattr(event, "fault_code", "") or "").strip()
    desc = str(getattr(event, "message", "") or "").strip()
    if code and desc:
        return f"{code} {desc}"
    return code or desc or "设备故障告警"


def build_msg_push_content(
    *,
    diagnosis: Optional[dict[str, Any]] = None,
    fallback: str = "",
) -> str:
    """Content = AI 分析的故障根因 + 解决方案（工作流 diagnosis.markdown）。"""
    if isinstance(diagnosis, dict):
        body = str(diagnosis.get("markdown") or "").strip()
        if body:
            return body
    text = str(fallback or "").strip()
    return text or "AI 诊断服务暂不可用，请按设备手册与现场情况处置。"


def build_msg_api_payload(
    content: str,
    *,
    title: str,
) -> dict[str, str]:
    """鼎泰消息中心 MessagePush 请求体：Title + Content。"""
    return {
        "Title": (title or "设备故障告警").strip() or "设备故障告警",
        "Content": truncate_bytes(str(content or "").strip(), MD_MAX_BYTES),
    }


def validate_msg_api_url(raw: str) -> str:
    """校验 MessagePush URL：仅 http(s)、须有主机；拒绝链路本地/元数据/本机回环。

    厂区内网私网地址（如 192.168.x）允许。配置错误时抛 WecomConfigError。
    """
    url = (raw or "").strip()
    if not url:
        raise WecomConfigError("未配置消息推送 API（WECOM_MSG_API_URL）")
    parsed = urlsplit(url)
    scheme = (parsed.scheme or "").lower()
    if scheme not in {"http", "https"}:
        raise WecomConfigError("WECOM_MSG_API_URL 仅允许 http 或 https")
    if parsed.username is not None or parsed.password is not None:
        raise WecomConfigError("WECOM_MSG_API_URL 不允许内嵌账号密码")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise WecomConfigError("WECOM_MSG_API_URL 缺少主机名")
    if host in _BLOCKED_MSG_API_HOSTNAMES or host.endswith(".localhost"):
        raise WecomConfigError(f"WECOM_MSG_API_URL 禁止目标主机: {host}")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        if ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast:
            raise WecomConfigError(f"WECOM_MSG_API_URL 禁止目标地址: {host}")
    return url


def _msg_api_response_ok(response: httpx.Response) -> tuple[bool, str]:
    """HTTP 2xx 视为成功；若 JSON 显式失败字段则判失败。"""
    raw = (response.text or "")[:500]
    if not response.is_success:
        return False, raw or f"HTTP {response.status_code}"
    try:
        data = json.loads(response.text) if response.text else None
    except (ValueError, TypeError):
        return True, ""
    if not isinstance(data, dict):
        return True, ""
    if "errcode" in data:
        try:
            if int(data.get("errcode") or 0) != 0:
                return False, raw
        except (TypeError, ValueError):
            return False, raw
    for key in ("Success", "success", "IsSuccess", "isSuccess"):
        if key in data and data.get(key) is False:
            return False, raw
    for key in ("Code", "code", "statusCode"):
        if key not in data:
            continue
        try:
            code = int(data.get(key))
        except (TypeError, ValueError):
            continue
        # 常见：0/200 成功；其它失败（文档失败示例为 404）
        if code not in (0, 200):
            return False, raw
    return True, ""


async def deliver_wecom_via_msg_api(
    content: str,
    settings: "AlarmSettings",
    *,
    title: Optional[str] = None,
) -> WecomDelivery:
    """新通道：调用鼎泰消息中心 POST /api/msg/MessagePush/Push。"""
    text = str(content or "").strip()
    if not text:
        return WecomDelivery("failed", "告警内容为空，未推送")
    if not settings.wecom_enabled:
        return WecomDelivery("skipped", "未开启企微推送（WECOM_PUSH_ENABLED）")
    try:
        url = validate_msg_api_url(settings.wecom_msg_api_url)
    except WecomConfigError as exc:
        # 空 URL 视为未配置（跳过）；其它校验失败视为配置错误
        if not (settings.wecom_msg_api_url or "").strip():
            return WecomDelivery("skipped", str(exc))
        return WecomDelivery("failed", str(exc))

    push_title = (title or settings.wecom_msg_api_title or "设备故障告警").strip()
    payload = build_msg_api_payload(text, title=push_title)
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if settings.wecom_dry_run:
        logger.info(
            "wecom msg-api dry-run title=%s content_bytes=%s url=%s",
            push_title,
            len(text.encode("utf-8")),
            url,
        )
        return WecomDelivery("dry_run")

    headers = {"Content-Type": "application/json; charset=utf-8"}
    token = (settings.wecom_msg_api_token or "").strip()
    if token:
        headers["Authorization"] = (
            token if token.lower().startswith("bearer ") else f"Bearer {token}"
        )

    timeout = float(settings.wecom_msg_api_timeout_sec or _SEND_TIMEOUT_SEC)
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
        for attempt in (1, 2):
            try:
                response = await client.post(
                    url, content=body.encode("utf-8"), headers=headers
                )
                ok, err = _msg_api_response_ok(response)
                if not ok:
                    raise RuntimeError(err or f"HTTP {response.status_code}")
                return WecomDelivery("sent")
            except Exception as exc:  # noqa: BLE001 - 失败后重试一次
                if attempt == 2:
                    return WecomDelivery("failed", str(exc)[:500])
    return WecomDelivery("failed", "消息中心推送失败")


async def deliver_alarm_push(
    content: str,
    settings: "AlarmSettings",
    *,
    title: Optional[str] = None,
    event: Optional["AlarmEvent"] = None,
    diagnosis: Optional[dict[str, Any]] = None,
) -> WecomDelivery:
    """告警推送入口：按 WECOM_PUSH_CHANNEL 选择 api / webhook（默认 api）。

    - webhook：推送完整 markdown 卡片（content）
    - api：Title=故障码+描述，Content=AI 诊断 markdown（无 AI 时用降级说明）
    """
    channel = (settings.wecom_channel or "api").strip().lower()
    if channel == "webhook":
        return await deliver_wecom_markdown(content, settings)

    if event is not None:
        api_title = build_msg_push_title(event)
        api_content = build_msg_push_content(
            diagnosis=diagnosis,
            fallback=(
                "设备已恢复"
                if bool(getattr(event, "cleared", False))
                else "AI 诊断服务暂不可用，请按设备手册与现场情况处置。"
            ),
        )
        return await deliver_wecom_via_msg_api(
            api_content, settings, title=api_title
        )

    # 摘要等无 event 场景：沿用传入 title/content
    return await deliver_wecom_via_msg_api(content, settings, title=title)
