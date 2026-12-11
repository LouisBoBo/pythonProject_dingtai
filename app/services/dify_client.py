"""Dify chat-messages 调用封装。"""

from __future__ import annotations

import logging
import re
from typing import Any, Optional

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)

# 部分模型会把思维链包在 <think>…</think> 中，MES 展示前去掉
_THINK_BLOCK_RE = re.compile(r"<think>[\s\S]*?</think>", re.IGNORECASE)

PLACEHOLDER_API_KEYS = frozenset(
    {
        "",
        "app-xxxxxxxxxxxxxxxxxxxxxxxx",
        "app-请替换为你的密钥",
    }
)


def is_dify_configured(settings: "Settings") -> bool:
    key = settings.dify_api_key.strip()
    return bool(key) and key not in PLACEHOLDER_API_KEYS


class DifyError(Exception):
    """调用 Dify 失败时抛出。"""

    def __init__(self, message: str, status_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class DifyClient:
    """对 Dify Chatbot / Chatflow 的 POST /v1/chat-messages 封装。"""

    def __init__(self, settings: Settings) -> None:
        self._base = settings.dify_api_base.rstrip("/")
        self._api_key = settings.dify_api_key.strip()
        self._timeout = settings.dify_timeout_seconds
        self._ssl_verify = settings.dify_ssl_verify

    def _ensure_configured(self) -> None:
        if self._api_key in PLACEHOLDER_API_KEYS:
            raise DifyError("未配置有效的 DIFY_API_KEY，请在 .env 中填写应用 API Key")
        try:
            self._api_key.encode("ascii")
        except UnicodeEncodeError as exc:
            raise DifyError("DIFY_API_KEY 含非法字符，请使用 Dify 控制台生成的 app- 密钥") from exc

    async def chat_messages(
        self,
        *,
        query: str,
        user: str,
        conversation_id: str = "",
        inputs: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """
        blocking 模式调用 Dify，返回完整 JSON。

        成功响应中重点字段：
        - answer: 助手回复文本
        - conversation_id / message_id: 会话与消息标识
        """
        self._ensure_configured()

        url = f"{self._base}/chat-messages"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "inputs": inputs or {},
            "query": query,
            "response_mode": "blocking",
            "user": user,
            "conversation_id": conversation_id or "",
        }

        logger.info(
            "调用 Dify chat-messages user=%s query_len=%s",
            user,
            len(query),
        )

        try:
            async with httpx.AsyncClient(
                timeout=self._timeout,
                verify=self._ssl_verify,
            ) as client:
                resp = await client.post(url, headers=headers, json=payload)
        except httpx.TimeoutException as exc:
            logger.warning("Dify 请求超时: %s", exc)
            raise DifyError("诊断服务超时，请稍后重试") from exc
        except httpx.ConnectError as exc:
            logger.exception("Dify 连接失败 base=%s", self._base)
            hint = ""
            if "WRONG_VERSION_NUMBER" in str(exc) and self._base.startswith("https://"):
                hint = "（疑似服务端是 HTTP，请把 DIFY_API_BASE 改为 http://）"
            raise DifyError(f"诊断服务暂不可用{hint}") from exc
        except httpx.HTTPError as exc:
            logger.exception("Dify 网络异常")
            raise DifyError("诊断服务暂不可用") from exc

        if resp.status_code == 401:
            raise DifyError("Dify API Key 无效或已失效", status_code=401)
        if resp.status_code >= 400:
            detail = _safe_error_text(resp)
            logger.error("Dify 返回错误 status=%s body=%s", resp.status_code, detail)
            raise DifyError("诊断服务暂不可用", status_code=resp.status_code)

        data = resp.json()
        if not isinstance(data, dict) or "answer" not in data:
            logger.error("Dify 响应缺少 answer: %s", data)
            raise DifyError("诊断服务返回格式异常")
        answer = data.get("answer")
        if isinstance(answer, str):
            data["answer"] = _THINK_BLOCK_RE.sub("", answer).strip()
        return data


def build_fault_query(
    *,
    equipment_code: str,
    fault_desc: str,
    equipment_name: Optional[str] = None,
) -> str:
    """把设备信息拼成给 Dify 的 query。"""
    if equipment_name:
        device = f"{equipment_name}（编号：{equipment_code}）"
    else:
        device = equipment_code
    return (
        f"设备：{device}，故障现象：{fault_desc}。"
        f"请分析故障原因并给出解决方案。"
    )


def _safe_error_text(resp: httpx.Response) -> str:
    try:
        return resp.text[:500]
    except Exception:
        return "<unreadable>"
