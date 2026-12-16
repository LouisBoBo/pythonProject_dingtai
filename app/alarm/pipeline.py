"""单事件处理流水线：降噪策略 → AI 诊断（可重试）→ 企微推送。

AI 诊断不可用时仍推送降级卡片，保证「有采集就有告警」。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Awaitable, Callable, Optional

from app.alarm import ai_diagnose, wecom
from app.alarm.policy import evaluate_policy
from app.alarm.settings import AlarmSettings
from app.alarm.state import (
    RuntimeState,
    note_notified,
    note_recovery,
    note_seen,
    note_suppressed,
)
from app.alarm.store import finish_alarm, get_alarm, is_terminal_status, update_alarm
from app.alarm.types import (
    AppError,
    AlarmDiagnosis,
    AlarmEvent,
    render_degraded_card,
    render_diagnosis_card,
    render_recovery_card,
)
from app.alarm.util import now_sec

logger = logging.getLogger(__name__)

DeliverFn = Callable[..., Awaitable[wecom.WecomDelivery]]
DiagnoseFn = Callable[[AlarmEvent], Awaitable[AlarmDiagnosis]]


@dataclass
class ProcessorOptions:
    settings: AlarmSettings
    state: RuntimeState
    save: Callable[[], None]
    deliver: Optional[DeliverFn] = None
    diagnose: Optional[DiagnoseFn] = None
    log: Optional[Callable[[str], None]] = None
    now: Optional[Callable[[], int]] = None


async def _default_deliver(
    content: str,
    settings: AlarmSettings,
    *,
    event: Optional[AlarmEvent] = None,
    diagnosis: Optional[AlarmDiagnosis] = None,
) -> wecom.WecomDelivery:
    return await wecom.deliver_alarm_push(
        content,
        settings,
        event=event,
        diagnosis=diagnosis,
    )


def _error_of(exc: BaseException) -> dict[str, str]:
    if isinstance(exc, AppError):
        return {"code": exc.code, "message": exc.message}
    return {"code": "internal_error", "message": str(exc)[:500]}


def _delivery_ok(delivery: wecom.WecomDelivery) -> bool:
    return delivery.status in ("sent", "dry_run")


async def _diagnose_with_retry(
    event: AlarmEvent,
    settings: AlarmSettings,
    diagnose: DiagnoseFn,
    log: Callable[[str], None],
) -> tuple[Optional[AlarmDiagnosis], Optional[dict[str, str]]]:
    """AI 诊断失败不阻断推送：返回 (None, 错误) 由调用方改用降级卡片。"""
    attempts = 1 + max(0, settings.analysis_retry)
    last_error: Optional[dict[str, str]] = None
    for attempt in range(1, attempts + 1):
        try:
            return await diagnose(event), None
        except Exception as exc:  # noqa: BLE001 - AI 失败按降级处理
            last_error = _error_of(exc)
            log(
                f"事件 {event.event_id} AI 诊断第 {attempt}/{attempts} 次失败："
                f"{last_error['message']}"
            )
    return None, last_error


def create_processor(options: ProcessorOptions) -> Callable[[str], Awaitable[None]]:
    settings = options.settings
    state = options.state
    save = options.save
    deliver = options.deliver or (
        lambda content, **kwargs: _default_deliver(content, settings, **kwargs)
    )
    diagnose = options.diagnose or (
        lambda event: ai_diagnose.diagnose_alarm(event, settings)
    )
    log = options.log or (lambda message: logger.info(message))
    clock = options.now or now_sec

    async def push(
        event: AlarmEvent,
        card: str,
        extra: Optional[dict] = None,
    ) -> None:
        update_alarm(settings.data_root, event.event_id, {"status": "pushing"})
        extra = extra or {}
        diagnosis = extra.get("diagnosis")
        delivery = await deliver(card, event=event, diagnosis=diagnosis)
        now = clock()
        patch = {"summary": card, **extra}
        if _delivery_ok(delivery):
            if event.cleared:
                note_recovery(state, event, now)
            else:
                note_notified(state, event, now)
            finish_alarm(
                settings.data_root,
                event.event_id,
                "pushed",
                {
                    **patch,
                    "delivery_status": delivery.status,
                    "delivery_error": "",
                    "error": None,
                },
            )
            return
        code = "wecom_unconfigured" if delivery.status == "skipped" else "wecom_failed"
        finish_alarm(
            settings.data_root,
            event.event_id,
            "failed",
            {
                **patch,
                "delivery_status": delivery.status,
                "delivery_error": delivery.error or "",
                "status_reason": "delivery_failed",
                "error": {
                    "code": code,
                    "message": delivery.error or "企微推送失败",
                },
            },
        )

    async def process(event_id: str) -> None:
        event = get_alarm(settings.data_root, event_id)
        if not event or is_terminal_status(event.status):
            return

        now = clock()
        note_seen(state, event, now, settings.active_reset_sec)
        try:
            decision = evaluate_policy(event, settings, state, now)
            if not decision.notify:
                if decision.counted:
                    note_suppressed(state, event, now)
                finish_alarm(
                    settings.data_root,
                    event_id,
                    "suppressed",
                    {
                        "status_reason": decision.reason,
                        "summary": "",
                        "error": None,
                    },
                )
                return

            if event.cleared:
                await push(event, render_recovery_card(event))
                return

            update_alarm(
                settings.data_root,
                event_id,
                {"status": "analyzing", "status_reason": ""},
            )
            diagnosis, error = await _diagnose_with_retry(event, settings, diagnose, log)
            if diagnosis:
                update_alarm(
                    settings.data_root,
                    event_id,
                    {"status": "analyzed", "diagnosis": diagnosis, "status_reason": ""},
                )
                await push(event, render_diagnosis_card(event, diagnosis), {"diagnosis": diagnosis})
                return

            update_alarm(
                settings.data_root,
                event_id,
                {"status": "analyzed", "status_reason": "ai_unavailable", "error": error},
            )
            log(f"事件 {event_id} 使用降级卡片推送（AI 不可用）")
            await push(
                event,
                render_degraded_card(event),
                {"status_reason": "ai_unavailable", "error": error},
            )
        finally:
            save()

    return process
