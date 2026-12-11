"""时间与小工具函数。"""

from __future__ import annotations

import datetime as dt


def now_sec() -> int:
    return int(dt.datetime.now().timestamp())


def local_hour_minute(sec: int) -> int:
    local = dt.datetime.fromtimestamp(sec)
    return local.hour * 60 + local.minute


def format_local_hm(sec: int) -> str:
    local = dt.datetime.fromtimestamp(sec)
    return f"{local.hour:02d}:{local.minute:02d}"
