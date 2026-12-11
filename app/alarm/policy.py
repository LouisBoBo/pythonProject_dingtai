"""推送降噪策略：控制流只认结构化字段与状态，不扫用户可见正文。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from app.alarm.settings import AlarmSettings, QuietHours
from app.alarm.state import RuntimeState, pushes_in_last_hour, state_key
from app.alarm.types import AlarmEvent, severity_rank
from app.alarm.util import local_hour_minute


@dataclass(frozen=True)
class PolicyDecision:
    notify: bool
    reason: str = ""
    message: str = ""
    counted: bool = False


def in_quiet_hours(now: int, quiet: Optional[QuietHours]) -> bool:
    if quiet is None:
        return False
    minute = local_hour_minute(now)
    if quiet.start_min < quiet.end_min:
        return quiet.start_min <= minute < quiet.end_min
    return minute >= quiet.start_min or minute < quiet.end_min


def evaluate_policy(
    event: AlarmEvent,
    settings: AlarmSettings,
    state: RuntimeState,
    now: int,
) -> PolicyDecision:
    """
    顺序：恢复 → 严重度 → critical 例外 → 静默 → 小时配额 → 状态未变化 → 冷却。
    """
    key_state = state.keys.get(state_key(event))
    active = bool(key_state and key_state.active_since is not None)

    if event.cleared:
        if active:
            return PolicyDecision(notify=True)
        return PolicyDecision(
            notify=False,
            reason="cleared_not_notified",
            message="该故障此前未推送过，恢复事件不单独通知",
            counted=False,
        )

    if event.severity == "critical":
        return PolicyDecision(notify=True)

    if severity_rank(event.severity) < severity_rank(settings.min_severity_to_push):
        return PolicyDecision(
            notify=False,
            reason="below_min_severity",
            message=f"严重度 {event.severity} 低于推送门槛 {settings.min_severity_to_push}",
            counted=False,
        )

    if in_quiet_hours(now, settings.quiet_hours):
        return PolicyDecision(
            notify=False,
            reason="quiet_hours",
            message="静默时段内只推送 critical，其余进入摘要",
            counted=True,
        )

    if (
        pushes_in_last_hour(state, event.equipment_code, now)
        >= settings.max_pushes_per_equipment_hour
    ):
        return PolicyDecision(
            notify=False,
            reason="hourly_cap",
            message=f"该设备一小时推送已达上限 {settings.max_pushes_per_equipment_hour} 条",
            counted=True,
        )

    if active and key_state:
        last_rank = severity_rank(key_state.last_severity) if key_state.last_severity else -1
        if severity_rank(event.severity) <= last_rank:
            return PolicyDecision(
                notify=False,
                reason="state_unchanged",
                message="同一故障仍在活跃状态且严重度未升级，只计数不重复推送",
                counted=True,
            )
        return PolicyDecision(notify=True)

    if settings.cooldown_sec > 0 and key_state and key_state.last_notified_at > 0:
        wait = settings.cooldown_sec - (now - key_state.last_notified_at)
        if wait > 0:
            return PolicyDecision(
                notify=False,
                reason="cooldown",
                message=f"同设备同故障码冷却中（剩余 {wait}s）",
                counted=True,
            )

    return PolicyDecision(notify=True)
