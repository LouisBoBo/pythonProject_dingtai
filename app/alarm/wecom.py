"""企业微信机器人 Webhook 推送（markdown 卡片）。"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Optional
from urllib.parse import parse_qs, quote, urlsplit

import httpx

if TYPE_CHECKING:
    from app.alarm.settings import AlarmSettings

logger = logging.getLogger(__name__)

HOST = "qyapi.weixin.qq.com"
PATH = "/cgi-bin/webhook/send"
MD_MAX_BYTES = 4090
TRUNCATE_NOTE = "\n\n…（内容过长已截断，完整版见事件记录）"
_SEND_TIMEOUT_SEC = 10.0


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
    async with httpx.AsyncClient(timeout=_SEND_TIMEOUT_SEC) as client:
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
