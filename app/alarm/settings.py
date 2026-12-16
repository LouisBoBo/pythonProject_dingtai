"""告警运行时配置：全部来自环境变量 / 项目根 .env，不依赖 Node/DSH。"""

from __future__ import annotations

import logging
import math
import os
import re
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Optional

from dotenv import dotenv_values

from app.config import ENV_FILE
from app.alarm.types import normalize_severity

logger = logging.getLogger(__name__)

DEFAULT_DATA_HOME = "~/.zhongruan/equipment-failure"
DEFAULT_AI_USER = "equipment-failure"
HOUR_SEC = 3600


@dataclass(frozen=True)
class QuietHours:
    start_min: int
    end_min: int


@dataclass
class AlarmSettings:
    enabled: bool
    data_root: Path
    token: str
    token_path: Path
    min_severity_to_push: str
    cooldown_sec: int
    max_inflight_per_equipment: int
    max_inflight_global: int
    queue_ttl_sec: int
    queue_max_per_equipment: int
    digest_interval_min: int
    max_pushes_per_equipment_hour: int
    quiet_hours: Optional[QuietHours]
    quiet_hours_raw: str
    analysis_retry: int
    active_reset_sec: int
    wecom_enabled: bool
    wecom_dry_run: bool
    wecom_key: str
    # api=鼎泰消息中心 MessagePush；webhook=企微群机器人（旧通道保留）
    wecom_channel: str
    wecom_msg_api_url: str
    wecom_msg_api_title: str
    wecom_msg_api_token: str
    wecom_msg_api_timeout_sec: float
    ai_user: str
    ai_timeout_ms: int
    extra: dict[str, Any] = field(default_factory=dict)

    def wecom_is_configured(self) -> bool:
        """当前推送通道是否具备最小配置（不含 enabled 开关）。"""
        channel = (self.wecom_channel or "api").strip().lower()
        if channel == "webhook":
            return bool(self.wecom_key)
        return bool(self.wecom_msg_api_url)

    def describe(self) -> dict[str, Any]:
        """日志或状态接口用的可读配置，不含 token。"""
        return {
            "data_root": str(self.data_root),
            "min_severity_to_push": self.min_severity_to_push,
            "cooldown_sec": self.cooldown_sec,
            "max_inflight_per_equipment": self.max_inflight_per_equipment,
            "max_inflight_global": self.max_inflight_global,
            "queue_ttl_sec": self.queue_ttl_sec,
            "queue_max_per_equipment": self.queue_max_per_equipment,
            "digest_interval_min": self.digest_interval_min,
            "max_pushes_per_equipment_hour": self.max_pushes_per_equipment_hour,
            "quiet_hours": self.quiet_hours_raw or None,
            "analysis_retry": self.analysis_retry,
            "active_reset_sec": self.active_reset_sec,
        }


def _merged_env(environ: Optional[Mapping[str, str]] = None) -> dict[str, str]:
    values: dict[str, str] = {}
    if ENV_FILE.exists():
        for key, value in dotenv_values(str(ENV_FILE)).items():
            if value is not None:
                values[key] = value
    values.update({k: v for k, v in (environ or os.environ).items() if v is not None})
    return values


def _as_bool(value: Any, fallback: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"1", "true", "yes", "on"}:
            return True
        if text in {"0", "false", "no", "off"}:
            return False
    if isinstance(value, (int, float)):
        return value != 0
    return fallback


def _as_number(value: Any, fallback: float) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return fallback
    return number if math.isfinite(number) else fallback


def _clamp_int(value: Any, fallback: int, minimum: int, maximum: int) -> int:
    number = _as_number(value, float(fallback))
    return max(minimum, min(maximum, int(number)))


def _normalize_wecom_channel(value: Any) -> str:
    """api（消息中心）| webhook（企微机器人）。非法值回退 api。"""
    text = str(value or "").strip().lower()
    if text in {"webhook", "bot", "robot"}:
        return "webhook"
    return "api"


def parse_quiet_hours(raw: str) -> Optional[QuietHours]:
    """解析 "22:00-08:00"；空值/非法值表示关闭。"""
    text = (raw or "").strip()
    if not text:
        return None
    match = re.fullmatch(r"(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})", text)
    if not match:
        return None
    start = int(match.group(1)) * 60 + int(match.group(2))
    end = int(match.group(3)) * 60 + int(match.group(4))
    if not (0 <= start < 1440 and 0 <= end < 1440) or start == end:
        return None
    return QuietHours(start_min=start, end_min=end)


def default_data_root() -> Path:
    return Path(DEFAULT_DATA_HOME).expanduser()


def alarm_token_path(data_root: Path) -> Path:
    return data_root / "credentials" / "alarm_ingest.token"


def read_alarm_token(data_root: Path) -> str:
    path = alarm_token_path(data_root)
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def ensure_alarm_token(data_root: Path, create: bool) -> str:
    existing = read_alarm_token(data_root)
    if existing or not create:
        return existing
    path = alarm_token_path(data_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_hex(24)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(token + "\n")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    logger.info("已生成入站 token：%s（内容不打印）", path)
    return token


def load_alarm_settings(
    environ: Optional[Mapping[str, str]] = None,
    data_root_override: Optional[str] = None,
) -> AlarmSettings:
    env = _merged_env(environ)

    root_value = data_root_override or env.get("ALARM_DATA_HOME") or DEFAULT_DATA_HOME
    data_root = Path(str(root_value)).expanduser()
    data_root.mkdir(parents=True, exist_ok=True)

    enabled = _as_bool(env.get("ALARM_INGEST_ENABLED"), True)
    quiet_hours_raw = str(env.get("ALARM_QUIET_HOURS") or "").strip()
    token = ensure_alarm_token(data_root, create=enabled)

    return AlarmSettings(
        enabled=enabled,
        data_root=data_root,
        token=token,
        token_path=alarm_token_path(data_root),
        min_severity_to_push=normalize_severity(
            env.get("ALARM_MIN_SEVERITY_TO_PUSH") or "medium"
        ),
        cooldown_sec=_clamp_int(env.get("ALARM_COOLDOWN_SEC"), 300, 0, 86_400),
        max_inflight_per_equipment=_clamp_int(
            env.get("ALARM_MAX_INFLIGHT_PER_EQUIPMENT"), 1, 1, 5
        ),
        max_inflight_global=_clamp_int(env.get("ALARM_MAX_INFLIGHT_GLOBAL"), 2, 1, 16),
        queue_ttl_sec=_clamp_int(env.get("ALARM_QUEUE_TTL_SEC"), 900, 60, 86_400),
        queue_max_per_equipment=_clamp_int(
            env.get("ALARM_QUEUE_MAX_PER_EQUIPMENT"), 3, 1, 20
        ),
        digest_interval_min=_clamp_int(
            env.get("ALARM_DIGEST_INTERVAL_MIN"), 15, 1, 1440
        ),
        max_pushes_per_equipment_hour=_clamp_int(
            env.get("ALARM_MAX_PUSHES_PER_EQUIPMENT_HOUR"), 4, 1, 100
        ),
        quiet_hours=parse_quiet_hours(quiet_hours_raw),
        quiet_hours_raw=quiet_hours_raw,
        analysis_retry=_clamp_int(env.get("ALARM_ANALYSIS_RETRY"), 1, 0, 3),
        active_reset_sec=_clamp_int(env.get("ALARM_ACTIVE_RESET_SEC"), 1800, 60, 86_400),
        wecom_enabled=_as_bool(env.get("WECOM_PUSH_ENABLED"), False),
        wecom_dry_run=_as_bool(env.get("WECOM_PUSH_DRY_RUN"), False),
        wecom_key=str(env.get("WECOM_WEBHOOK_KEY") or "").strip(),
        wecom_channel=_normalize_wecom_channel(env.get("WECOM_PUSH_CHANNEL")),
        wecom_msg_api_url=str(env.get("WECOM_MSG_API_URL") or "").strip(),
        wecom_msg_api_title=str(
            env.get("WECOM_MSG_API_TITLE") or "设备故障告警"
        ).strip()
        or "设备故障告警",
        wecom_msg_api_token=str(env.get("WECOM_MSG_API_TOKEN") or "").strip(),
        wecom_msg_api_timeout_sec=float(
            _clamp_int(env.get("WECOM_MSG_API_TIMEOUT_SEC"), 10, 3, 120)
        ),
        ai_user=str(env.get("DEVICE_ALARM_AI_DIAGNOSE_USER") or DEFAULT_AI_USER).strip()
        or DEFAULT_AI_USER,
        ai_timeout_ms=_clamp_int(
            env.get("DEVICE_ALARM_AI_DIAGNOSE_TIMEOUT_MS"), 90_000, 5_000, 180_000
        ),
    )
