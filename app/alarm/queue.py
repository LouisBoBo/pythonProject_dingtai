"""进程内业务队列：

- 同设备串行（默认 1 个在途），全局并发有上限
- 同设备同故障码仅保留最新一条，旧条目记 superseded
- 单设备排队上限，溢出淘汰最旧的非 critical 条目
- 非 critical 排队超过 TTL 记 expired；critical 不受排队槽位限制
- 重启后从账本恢复未终态事件
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable, Optional

from app.alarm.settings import AlarmSettings
from app.alarm.store import (
    finish_alarm,
    get_alarm,
    is_terminal_status,
    scan_non_terminal,
    update_alarm,
)
from app.alarm.types import AlarmEvent
from app.alarm.util import now_sec

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class QueueItem:
    event_id: str
    equipment: str
    fault_code: str
    severity: str
    received_at: int
    critical: bool


@dataclass(frozen=True)
class QueueLimits:
    per_equipment: int
    global_concurrency: int
    ttl_sec: int
    max_per_equipment: int


@dataclass(frozen=True)
class QueueSnapshot:
    pending: int
    inflight: int
    inflight_global: int
    per_equipment_inflight: dict[str, int]

    def to_dict(self) -> dict:
        return {
            "pending": self.pending,
            "inflight": self.inflight,
            "inflight_global": self.inflight_global,
            "per_equipment_inflight": dict(self.per_equipment_inflight),
        }


def queue_limits_of(settings: AlarmSettings) -> QueueLimits:
    return QueueLimits(
        per_equipment=settings.max_inflight_per_equipment,
        global_concurrency=settings.max_inflight_global,
        ttl_sec=settings.queue_ttl_sec,
        max_per_equipment=settings.queue_max_per_equipment,
    )


def queue_item_of(event: AlarmEvent) -> QueueItem:
    return QueueItem(
        event_id=event.event_id,
        equipment=event.equipment_code,
        fault_code=event.fault_code,
        severity=event.severity,
        received_at=event.received_at or now_sec(),
        critical=event.severity == "critical",
    )


def select_startable(
    pending: list[QueueItem],
    inflight_per_equipment: dict[str, int],
    inflight_global: int,
    limits: QueueLimits,
) -> list[QueueItem]:
    """纯选择函数：critical 优先，其余按到达时间 FIFO。

    critical 可越过单设备并发槽位，但仍受全局并发限制。
    """
    ordered = sorted(
        pending, key=lambda item: (0 if item.critical else 1, item.received_at)
    )
    slots = dict(inflight_per_equipment)
    global_count = inflight_global
    selected: list[QueueItem] = []
    for item in ordered:
        if global_count >= limits.global_concurrency:
            break
        if not item.critical and slots.get(item.equipment, 0) >= limits.per_equipment:
            continue
        selected.append(item)
        slots[item.equipment] = slots.get(item.equipment, 0) + 1
        global_count += 1
    return selected


class AlarmQueue:
    def __init__(
        self,
        data_root: Path,
        limits: QueueLimits,
        process: Callable[[str], Awaitable[None]],
        log: Optional[Callable[[str], None]] = None,
        now: Optional[Callable[[], int]] = None,
    ) -> None:
        self._data_root = data_root
        self._limits = limits
        self._process = process
        self._log = log or (lambda message: logger.info(message))
        self._clock = now or now_sec
        self._pending: list[QueueItem] = []
        self._inflight_per: dict[str, int] = {}
        self._inflight_global = 0
        self._wake = asyncio.Event()
        self._task: Optional[asyncio.Task[None]] = None
        self._run_tasks: set[asyncio.Task[None]] = set()
        self._stopped = False

    @property
    def size(self) -> int:
        return len(self._pending)

    def snapshot(self) -> QueueSnapshot:
        return QueueSnapshot(
            pending=len(self._pending),
            inflight=self._inflight_global,
            inflight_global=self._inflight_global,
            per_equipment_inflight=dict(self._inflight_per),
        )

    def enqueue(self, event: AlarmEvent) -> None:
        """入队并立即尝试调度；同 equipment+fault 的旧排队条目被新事件取代。"""
        if self._stopped:
            return
        current = get_alarm(self._data_root, event.event_id)
        if not current or is_terminal_status(current.status):
            return
        if any(item.event_id == event.event_id for item in self._pending):
            return

        item = queue_item_of(current)
        superseded: list[QueueItem] = []
        kept: list[QueueItem] = []
        for pending_item in self._pending:
            if (
                pending_item.equipment == item.equipment
                and pending_item.fault_code == item.fault_code
            ):
                superseded.append(pending_item)
            else:
                kept.append(pending_item)
        self._pending = kept
        for old in superseded:
            finish_alarm(
                self._data_root,
                old.event_id,
                "superseded",
                {"status_reason": f"superseded_by:{item.event_id}"},
            )
            self._log(f"事件 {old.event_id} 被 {item.event_id} 取代（同设备同故障码）")

        self._pending.append(item)
        self._enforce_cap(item.equipment)
        update_alarm(self._data_root, item.event_id, {"status": "queued", "status_reason": ""})
        self._wake.set()

    def _enforce_cap(self, equipment: str) -> None:
        """单设备排队超限时淘汰最旧的非 critical 条目；critical 不淘汰。"""
        cap = max(1, self._limits.max_per_equipment)
        while True:
            rows = [item for item in self._pending if item.equipment == equipment]
            if len(rows) <= cap:
                return
            victims = sorted(
                (item for item in rows if not item.critical),
                key=lambda item: item.received_at,
            )
            if not victims:
                return
            victim = victims[0]
            self._remove_pending(victim.event_id)
            finish_alarm(
                self._data_root,
                victim.event_id,
                "superseded",
                {"status_reason": "queue_overflow"},
            )
            self._log(
                f"事件 {victim.event_id} 排队溢出被淘汰（设备 {equipment} 上限 {cap}）"
            )

    def recover(self) -> int:
        """重启恢复：analyzing/analyzed 回到 queued；pushing 标记失败避免重复推送。"""
        resumed = 0
        for event in scan_non_terminal(self._data_root):
            if event.status in ("analyzing", "analyzed"):
                update_alarm(
                    self._data_root,
                    event.event_id,
                    {"status": "queued", "status_reason": "recovered_after_restart"},
                )
                event.status = "queued"
            elif event.status == "pushing":
                finish_alarm(
                    self._data_root,
                    event.event_id,
                    "failed",
                    {
                        "status_reason": "interrupted_during_push",
                        "error": {
                            "code": "interrupted",
                            "message": "推送过程中进程中断，未重复推送以免重复告警",
                        },
                    },
                )
                continue
            if is_terminal_status(event.status):
                continue
            # 停机期间不消耗排队 TTL：恢复后从当前时刻重新计时。
            item = queue_item_of(event)
            item = QueueItem(
                event_id=item.event_id,
                equipment=item.equipment,
                fault_code=item.fault_code,
                severity=item.severity,
                received_at=self._clock(),
                critical=item.critical,
            )
            if any(pending.event_id == item.event_id for pending in self._pending):
                continue
            self._pending.append(item)
            resumed += 1
        self._pending.sort(key=lambda item: item.received_at)
        if resumed > 0:
            self._log(f"从账本恢复 {resumed} 条未完成事件")
            self._wake.set()
        return resumed

    def start(self) -> None:
        if self._stopped or self._task is not None:
            return
        self._task = asyncio.create_task(self._loop(), name="alarm-queue")

    async def stop(self) -> None:
        self._stopped = True
        self._wake.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        tasks = list(self._run_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._run_tasks.clear()

    def _remove_pending(self, event_id: str) -> None:
        self._pending = [item for item in self._pending if item.event_id != event_id]

    async def _loop(self) -> None:
        while not self._stopped:
            self._wake.clear()
            now = self._clock()
            self._expire(now)
            self._dispatch()
            timeout = 1.0 if self._pending else 60.0
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=timeout)
            except asyncio.TimeoutError:
                pass

    def _expire(self, now: int) -> None:
        ttl = max(1, self._limits.ttl_sec)
        expired = [
            item
            for item in self._pending
            if not item.critical and now - item.received_at > ttl
        ]
        for item in expired:
            self._remove_pending(item.event_id)
            finish_alarm(
                self._data_root,
                item.event_id,
                "expired",
                {
                    "status_reason": "queue_ttl_exceeded",
                    "error": {
                        "code": "queue_timeout",
                        "message": f"排队超过 {ttl}s 未处理，已过期",
                    },
                },
            )
            self._log(f"事件 {item.event_id} 排队超时（>{ttl}s）已过期")

    def _dispatch(self) -> None:
        selected = select_startable(
            self._pending, self._inflight_per, self._inflight_global, self._limits
        )
        for item in selected:
            self._remove_pending(item.event_id)
            self._inflight_per[item.equipment] = (
                self._inflight_per.get(item.equipment, 0) + 1
            )
            self._inflight_global += 1
            task = asyncio.create_task(self._run(item), name=f"alarm-{item.event_id}")
            self._run_tasks.add(task)
            task.add_done_callback(self._run_tasks.discard)

    async def _run(self, item: QueueItem) -> None:
        try:
            await self._process(item.event_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 队列需兜底所有处理异常
            message = str(exc)
            finish_alarm(
                self._data_root,
                item.event_id,
                "failed",
                {
                    "status_reason": "process_crashed",
                    "error": {
                        "code": "process_crashed",
                        "message": message[:500],
                    },
                },
            )
            self._log(f"事件 {item.event_id} 处理异常：{message}")
        finally:
            remaining = max(0, self._inflight_per.get(item.equipment, 1) - 1)
            if remaining == 0:
                self._inflight_per.pop(item.equipment, None)
            else:
                self._inflight_per[item.equipment] = remaining
            self._inflight_global = max(0, self._inflight_global - 1)
            if not self._stopped:
                self._wake.set()
