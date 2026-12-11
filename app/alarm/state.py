"""推送降噪状态（单进程内存态 + 原子落盘）：

- 每设备+故障码：是否处于活跃故障、上次推送时间、最后严重度、抑制计数
- 每设备：最近一小时推送时间
崩溃后从磁盘恢复，不依赖外部存储。
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from app.alarm.types import AlarmEvent

HOUR_SEC = 3600


@dataclass
class KeyState:
    active_since: Optional[int] = None
    last_notified_at: int = 0
    last_severity: Optional[str] = None
    last_event_at: int = 0
    suppressed: int = 0


@dataclass
class RuntimeState:
    keys: dict[str, KeyState] = field(default_factory=dict)
    pushes: dict[str, list[int]] = field(default_factory=dict)


@dataclass
class DigestEntry:
    key: str
    equipment: str
    fault: str
    count: int
    last_event_at: int


def empty_state() -> RuntimeState:
    return RuntimeState()


def state_key(event: AlarmEvent) -> str:
    return f"{event.equipment_code}::{event.fault_code}"


def state_path(data_root: Path) -> Path:
    return data_root / "runtime-state.json"


def load_state(data_root: Path) -> RuntimeState:
    path = state_path(data_root)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty_state()
    if not isinstance(raw, dict):
        return empty_state()

    keys: dict[str, KeyState] = {}
    raw_keys = raw.get("keys")
    if isinstance(raw_keys, dict):
        for key, value in raw_keys.items():
            if not isinstance(value, dict):
                continue
            severity = value.get("last_severity")
            keys[str(key)] = KeyState(
                active_since=(
                    int(value["active_since"])
                    if isinstance(value.get("active_since"), (int, float))
                    else None
                ),
                last_notified_at=_int(value.get("last_notified_at")),
                last_severity=severity if severity in {"critical", "high", "medium", "low"} else None,
                last_event_at=_int(value.get("last_event_at")),
                suppressed=max(0, _int(value.get("suppressed"))),
            )

    pushes: dict[str, list[int]] = {}
    raw_pushes = raw.get("pushes")
    if isinstance(raw_pushes, dict):
        for key, value in raw_pushes.items():
            if not isinstance(value, list):
                continue
            pushes[str(key)] = [
                int(item)
                for item in value
                if isinstance(item, (int, float)) and math.isfinite(item)
            ]
    return RuntimeState(keys=keys, pushes=pushes)


def _int(value: object) -> int:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0


def save_state(data_root: Path, state: RuntimeState) -> None:
    data_root.mkdir(parents=True, exist_ok=True)
    path = state_path(data_root)
    payload = {
        "keys": {
            key: {
                "active_since": value.active_since,
                "last_notified_at": value.last_notified_at,
                "last_severity": value.last_severity,
                "last_event_at": value.last_event_at,
                "suppressed": value.suppressed,
            }
            for key, value in state.keys.items()
        },
        "pushes": state.pushes,
    }
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    os.replace(tmp, path)


def ensure_key(state: RuntimeState, key: str) -> KeyState:
    key_state = state.keys.get(key)
    if key_state is None:
        key_state = KeyState()
        state.keys[key] = key_state
    return key_state


def note_seen(state: RuntimeState, event: AlarmEvent, now: int, active_reset_sec: int) -> None:
    """每个事件到达时刷新最后事件时间；超过活跃有效期视为上一轮已结束。"""
    key_state = ensure_key(state, state_key(event))
    if (
        key_state.active_since is not None
        and active_reset_sec > 0
        and now - key_state.last_event_at > active_reset_sec
    ):
        key_state.active_since = None
        key_state.last_severity = None
    key_state.last_event_at = now


def note_suppressed(state: RuntimeState, event: AlarmEvent, now: int) -> None:
    key_state = ensure_key(state, state_key(event))
    key_state.suppressed += 1
    key_state.last_event_at = now


def _record_push(state: RuntimeState, equipment: str, now: int) -> None:
    rows = [t for t in state.pushes.get(equipment, []) if now - t < HOUR_SEC]
    rows.append(now)
    state.pushes[equipment] = rows


def note_notified(state: RuntimeState, event: AlarmEvent, now: int) -> None:
    """推送成功后调用：进入活跃态并记一次推送。"""
    key_state = ensure_key(state, state_key(event))
    if key_state.active_since is None:
        key_state.active_since = now
    key_state.last_notified_at = now
    key_state.last_severity = event.severity
    key_state.last_event_at = now
    key_state.suppressed = 0
    _record_push(state, event.equipment_code, now)


def note_recovery(state: RuntimeState, event: AlarmEvent, now: int) -> None:
    """恢复通知推送成功后调用：结束活跃态。"""
    key_state = ensure_key(state, state_key(event))
    key_state.active_since = None
    key_state.last_severity = None
    key_state.last_notified_at = now
    key_state.last_event_at = now
    key_state.suppressed = 0
    _record_push(state, event.equipment_code, now)


def pushes_in_last_hour(state: RuntimeState, equipment: str, now: int) -> int:
    return sum(1 for t in state.pushes.get(equipment, []) if now - t < HOUR_SEC)


def collect_digest(state: RuntimeState, min_count: int) -> list[DigestEntry]:
    """取本轮窗口内抑制次数达到阈值的条目。"""
    entries: list[DigestEntry] = []
    for key, key_state in state.keys.items():
        if key_state.suppressed < min_count:
            continue
        sep = key.find("::")
        entries.append(
            DigestEntry(
                key=key,
                equipment=key[:sep] if sep >= 0 else key,
                fault=key[sep + 2 :] if sep >= 0 else "",
                count=key_state.suppressed,
                last_event_at=key_state.last_event_at,
            )
        )
    entries.sort(key=lambda entry: entry.count, reverse=True)
    return entries


def reset_suppressed(state: RuntimeState) -> None:
    """摘要窗口结束后清零；未成摘要的零星抑制也一并清零。"""
    for key_state in state.keys.values():
        key_state.suppressed = 0
