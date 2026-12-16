"""告警子系统生命周期与状态视图。"""

from __future__ import annotations

import json
import logging
from typing import Optional

from app.alarm import ai_diagnose
from app.alarm.digest import DigestRunner
from app.alarm.pipeline import DeliverFn, DiagnoseFn, ProcessorOptions, create_processor
from app.alarm.queue import AlarmQueue, QueueSnapshot, queue_limits_of
from app.alarm.settings import AlarmSettings
from app.alarm.state import RuntimeState, empty_state, load_state, save_state
from app.alarm.store import alarm_stats
from app.alarm.types import AlarmEvent

logger = logging.getLogger(__name__)

SERVICE_NAME = "equipment-failure-service"
SERVICE_VERSION = "1.0.0"
INGEST_PATH = "/hooks/mes/alarms"


class AlarmManager:
    def __init__(
        self,
        settings: AlarmSettings,
        diagnose: Optional[DiagnoseFn] = None,
        deliver: Optional[DeliverFn] = None,
    ) -> None:
        self.settings = settings
        self.state: RuntimeState = empty_state()
        self.queue: Optional[AlarmQueue] = None
        self.digest: Optional[DigestRunner] = None
        self.running = False
        self._diagnose = diagnose
        self._deliver = deliver
        self._state_loaded = False

    async def start(self) -> None:
        if self.running:
            return
        if not self.settings.enabled:
            logger.info("告警入站未启用（ALARM_INGEST_ENABLED=0），跳过启动")
            return

        self.state = load_state(self.settings.data_root)
        self._state_loaded = True
        self._save_state_safely()

        processor = create_processor(
            ProcessorOptions(
                settings=self.settings,
                state=self.state,
                save=self._save_state_safely,
                deliver=self._deliver,
                diagnose=self._diagnose,
            )
        )
        self.queue = AlarmQueue(
            data_root=self.settings.data_root,
            limits=queue_limits_of(self.settings),
            process=processor,
        )
        recovered = self.queue.recover()
        self.queue.start()

        self.digest = DigestRunner(
            settings=self.settings,
            state=self.state,
            save=self._save_state_safely,
            deliver=self._deliver,
        )
        self.digest.start()
        self.running = True
        logger.info(
            "告警子系统已启动（恢复 %s 条）：%s",
            recovered,
            json.dumps(self.settings.describe(), ensure_ascii=False),
        )

    async def stop(self) -> None:
        if self.digest is not None:
            await self.digest.stop()
            self.digest = None
        if self.queue is not None:
            await self.queue.stop()
            self.queue = None
        self._save_state_safely()
        self.running = False

    def enqueue(self, event: AlarmEvent) -> None:
        if self.queue is not None and self.running:
            self.queue.enqueue(event)

    def _save_state_safely(self) -> None:
        if not self._state_loaded:
            return
        try:
            save_state(self.settings.data_root, self.state)
        except OSError:
            logger.warning("状态落盘失败", exc_info=True)

    def queue_snapshot(self) -> QueueSnapshot:
        if self.queue is None:
            return QueueSnapshot(0, 0, 0, {})
        return self.queue.snapshot()

    def status_view(self, base_url: str) -> dict:
        """运维 / 设置页共用的只读状态视图（不含 token 明文）。"""
        base = base_url.rstrip("/")
        settings = self.settings
        queue = self.queue_snapshot()
        return {
            "ok": True,
            "running": self.running,
            "addr": base,
            "ingest_path": INGEST_PATH,
            "ingest_url": f"{base}{INGEST_PATH}",
            "enabled": settings.enabled,
            "settings": settings.describe(),
            "token_configured": bool(settings.token),
            "token_path": str(settings.token_path),
            "ai_diagnose_configured": ai_diagnose.ai_diagnose_configured(),
            "ai_diagnose_url": f"{base}/api/equipment/ai-diagnose",
            "wecom_configured": settings.wecom_is_configured(),
            "wecom_enabled": settings.wecom_enabled,
            "wecom_dry_run": settings.wecom_dry_run,
            "wecom_channel": settings.wecom_channel,
            "wecom_msg_api_url": settings.wecom_msg_api_url or "",
            "stats": alarm_stats(settings.data_root),
            "queue": queue.to_dict(),
            "version": SERVICE_VERSION,
        }
