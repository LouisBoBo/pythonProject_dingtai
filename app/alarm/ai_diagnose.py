"""告警 AI 诊断：复用本服务的 Dify 中转能力，模型 Key 不离开服务端。

Node 版通过 HTTP 调本服务的 /api/equipment/ai-diagnose；并入同一进程后
直接复用 DifyClient，拼 query 的规则保持一致。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.config import get_settings
from app.services.dify_client import (
    DifyClient,
    DifyError,
    build_fault_query,
    is_dify_configured,
)

if TYPE_CHECKING:
    from app.alarm.settings import AlarmSettings
    from app.alarm.types import AlarmDiagnosis, AlarmEvent

from app.alarm.types import AppError


def build_fault_desc(event: "AlarmEvent") -> str:
    """把入站字段拼成维修诊断接口需要的故障描述（接口自行拼设备编号）。"""
    lines = [f"故障码：{event.fault_code}"]
    if event.message:
        lines.append(f"现象：{event.message}")
    lines.append(f"严重度：{event.severity}")
    lines.append(f"发生时间：{event.occurred_at}")
    if event.line_code:
        lines.append(f"产线：{event.line_code}")
    if event.station_code:
        lines.append(f"工位：{event.station_code}")
    return "\n".join(lines)


def ai_diagnose_configured() -> bool:
    try:
        return is_dify_configured(get_settings())
    except Exception:  # noqa: BLE001 - 状态展示不应因配置异常中断
        return False


async def diagnose_alarm(
    event: "AlarmEvent",
    alarm_settings: "AlarmSettings",
) -> "AlarmDiagnosis":
    dify_settings = get_settings()
    timeout_seconds = max(1.0, alarm_settings.ai_timeout_ms / 1000)
    dify_settings = dify_settings.model_copy(
        update={"dify_timeout_seconds": timeout_seconds}
    )
    query = build_fault_query(
        equipment_code=event.equipment_code,
        fault_desc=build_fault_desc(event),
        equipment_name=event.equipment_name or None,
    )
    client = DifyClient(dify_settings)
    try:
        result = await client.chat_messages(query=query, user=alarm_settings.ai_user)
    except DifyError as exc:
        # DifyError 无 .message 属性，用 str(exc) 避免二次 AttributeError 漏出
        raise AppError("ai_diagnose_failed", str(exc) or "Dify 调用失败") from exc
    except Exception as exc:  # noqa: BLE001 - 统一转成业务异常供流水线降级
        raise AppError("ai_diagnose_failed", f"AI 诊断返回异常：{exc}") from exc

    markdown = str(result.get("answer") or "").strip()
    if not markdown:
        raise AppError("ai_diagnose_failed", "AI 诊断未返回有效内容")
    return {
        "provider": "mes_ai_diagnose",
        "markdown": markdown,
        "conversation_id": str(result.get("conversation_id") or ""),
        "message_id": str(result.get("message_id") or ""),
        "repair_id": None,
    }
