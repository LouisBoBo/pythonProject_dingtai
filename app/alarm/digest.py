"""抑制摘要：被降噪拦下的事件按窗口汇总成一张卡片。

静默时段不发送摘要（摘要本身也是推送）。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, Callable, Optional

from app.alarm import wecom
from app.alarm.policy import in_quiet_hours
from app.alarm.settings import AlarmSettings
from app.alarm.state import DigestEntry, RuntimeState, collect_digest, reset_suppressed
from app.alarm.util import format_local_hm, now_sec

logger = logging.getLogger(__name__)

MIN_COUNT = 2
MAX_ROWS = 20


def render_digest_card(entries: list[DigestEntry], window_min: int, now: int) -> str:
    total = sum(entry.count for entry in entries)
    lines = [
        "## 设备故障抑制摘要",
        f"- 统计窗口：最近 {window_min} 分钟（生成于 {format_local_hm(now)}）",
        f"- 抑制总数：{total}",
    ]
    for entry in entries[:MAX_ROWS]:
        fault = f" / {entry.fault}" if entry.fault else ""
        lines.append(
            f"- {entry.equipment}{fault}：{entry.count} 次"
            f"（最后 {format_local_hm(entry.last_event_at)}）"
        )
    if len(entries) > MAX_ROWS:
        lines.append(f"- 其余 {len(entries) - MAX_ROWS} 项已省略")
    lines.extend(
        [
            "",
            "> 同一故障活跃期间未升级、冷却或超过小时配额的告警不再单独推送。",
        ]
    )
    return "\n".join(lines)


class DigestRunner:
    def __init__(
        self,
        settings: AlarmSettings,
        state: RuntimeState,
        save: Callable[[], None],
        deliver: Optional[Callable[[str], Awaitable[wecom.WecomDelivery]]] = None,
        quiet_check: Optional[Callable[[int], bool]] = None,
        log: Optional[Callable[[str], None]] = None,
        now: Optional[Callable[[], int]] = None,
    ) -> None:
        self._settings = settings
        self._state = state
        self._save = save
        self._deliver = deliver or (
            lambda content: wecom.deliver_wecom_markdown(content, settings)
        )
        self._quiet_now = quiet_check or (
            lambda current: in_quiet_hours(current, settings.quiet_hours)
        )
        self._log = log or (lambda message: logger.info(message))
        self._clock = now or now_sec
        self._task: Optional[asyncio.Task[None]] = None

    async def run_once(self) -> dict:
        """立即执行一次摘要，返回本次投递结果（无内容时 dispatched=False）。"""
        now = self._clock()
        if self._quiet_now(now):
            return {"dispatched": False, "entries": 0}
        entries = collect_digest(self._state, MIN_COUNT)
        if not entries:
            return {"dispatched": False, "entries": 0}
        card = render_digest_card(entries, self._settings.digest_interval_min, now)
        delivery = await self._deliver(card)
        ok = delivery.status in ("sent", "dry_run")
        if ok:
            reset_suppressed(self._state)
            self._save()
            self._log(f"已发送抑制摘要：{len(entries)} 项")
        else:
            self._log(f"抑制摘要未送达（{delivery.status}）：{delivery.error or ''}")
        return {"dispatched": ok, "delivery": delivery, "entries": len(entries)}

    def start(self) -> None:
        if self._task is not None:
            return
        self._task = asyncio.create_task(self._loop(), name="alarm-digest")

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass
        self._task = None

    async def _loop(self) -> None:
        interval = max(1, self._settings.digest_interval_min) * 60
        while True:
            await asyncio.sleep(interval)
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - 摘要失败不能拖垮服务
                logger.exception("抑制摘要执行失败")
