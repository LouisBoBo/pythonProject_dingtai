"""故障事件本机权威账本：

    <dataRoot>/alarms/events/<sha256(event_id)>.json

幂等只认 event_id；文件以 O_EXCL 创建，天然去重。
终态（pushed/failed/suppressed/superseded/expired）后禁止再改写业务结论字段。
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import replace
from pathlib import Path
from typing import Optional

from app.alarm.types import ALARM_TERMINAL_STATUSES, AlarmEvent
from app.alarm.util import now_sec


def events_dir(data_root: Path) -> Path:
    path = data_root / "alarms" / "events"
    path.mkdir(parents=True, exist_ok=True)
    return path


def alarm_event_key(event_id: str) -> str:
    return hashlib.sha256(str(event_id).encode("utf-8")).hexdigest()[:40]


def event_path(data_root: Path, event_id: str) -> Path:
    return events_dir(data_root) / f"{alarm_event_key(event_id)}.json"


def _read_event_file(path: Path) -> Optional[AlarmEvent]:
    try:
        raw = path.read_text(encoding="utf-8")
        if not raw.strip():
            return None
        data = json.loads(raw)
        if not isinstance(data, dict):
            return None
        return AlarmEvent.from_dict(data)
    except (OSError, ValueError, TypeError):
        return None


def _write_event_file(path: Path, event: AlarmEvent) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps(event.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, path)


def reserve_alarm(data_root: Path, event: AlarmEvent) -> tuple[bool, AlarmEvent]:
    """抢占式写入：首次成功返回 (True, 新事件)；重复 event_id 返回 (False, 已有记录)。"""
    path = event_path(data_root, event.event_id)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        existing = _read_event_file(path)
        if existing:
            return False, existing
        raise
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(event.to_dict(), ensure_ascii=False, indent=2) + "\n")
    return True, event


def get_alarm(data_root: Path, event_id: str) -> Optional[AlarmEvent]:
    path = event_path(data_root, event_id)
    if not path.exists():
        return None
    return _read_event_file(path)


def is_terminal_status(status: str) -> bool:
    return status in ALARM_TERMINAL_STATUSES


def update_alarm(
    data_root: Path, event_id: str, patch: dict
) -> Optional[AlarmEvent]:
    """允许中间态推进；终态记录保持业务字段不变（返回当前记录）。"""
    current = get_alarm(data_root, event_id)
    if not current:
        return None
    if is_terminal_status(current.status):
        return current
    changes = {k: v for k, v in patch.items() if k not in {"event_id", "received_at", "updated_at"}}
    changes["updated_at"] = now_sec()
    nxt = replace(current, **changes)
    _write_event_file(event_path(data_root, event_id), nxt)
    return nxt


def finish_alarm(
    data_root: Path,
    event_id: str,
    status: str,
    patch: Optional[dict] = None,
) -> Optional[AlarmEvent]:
    """写入终态；已终态则不再改写（重复投递只读）。"""
    current = get_alarm(data_root, event_id)
    if not current:
        return None
    if is_terminal_status(current.status):
        return current
    changes = {
        k: v
        for k, v in (patch or {}).items()
        if k not in {"event_id", "received_at", "updated_at", "status"}
    }
    changes["updated_at"] = now_sec()
    changes["status"] = status
    nxt = replace(current, **changes)
    _write_event_file(event_path(data_root, event_id), nxt)
    return nxt


def list_alarms(data_root: Path, limit: int = 100) -> list[AlarmEvent]:
    directory = events_dir(data_root)
    try:
        names = [n for n in os.listdir(directory) if n.endswith(".json")]
    except OSError:
        return []
    rows: list[tuple[float, Path]] = []
    for name in names:
        path = directory / name
        try:
            rows.append((path.stat().st_mtime, path))
        except OSError:
            continue
    rows.sort(key=lambda row: row[0], reverse=True)
    capped = max(1, min(int(limit), 500))
    out: list[AlarmEvent] = []
    for _, path in rows[:capped]:
        event = _read_event_file(path)
        if event:
            out.append(event)
    return out


def scan_non_terminal(data_root: Path) -> list[AlarmEvent]:
    """启动恢复用：只返回未终态事件，不设上限。"""
    directory = events_dir(data_root)
    try:
        names = [n for n in os.listdir(directory) if n.endswith(".json")]
    except OSError:
        return []
    out: list[AlarmEvent] = []
    for name in names:
        event = _read_event_file(directory / name)
        if event and not is_terminal_status(event.status):
            out.append(event)
    out.sort(key=lambda event: event.received_at)
    return out


def alarm_stats(data_root: Path) -> dict[str, int]:
    items = list_alarms(data_root, 500)
    stats = {
        "total": len(items),
        "queued": 0,
        "analyzing": 0,
        "pushed": 0,
        "failed": 0,
        "suppressed": 0,
        "superseded": 0,
        "expired": 0,
        "last_event_at": 0,
    }
    for event in items:
        status = event.status
        if status in ("queued", "analyzed"):
            stats["queued"] += 1
        elif status in ("analyzing", "pushing"):
            stats["analyzing"] += 1
        elif status == "pushed":
            stats["pushed"] += 1
        elif status == "failed":
            stats["failed"] += 1
        elif status == "suppressed":
            stats["suppressed"] += 1
        elif status == "superseded":
            stats["superseded"] += 1
        elif status == "expired":
            stats["expired"] += 1
        stats["last_event_at"] = max(stats["last_event_at"], event.received_at)
    return stats
