"""故障事件模型、入站契约解析与企微卡片渲染。"""

from __future__ import annotations

import datetime as dt
from dataclasses import asdict, dataclass
from typing import Any, Optional, TypedDict

ALARM_TERMINAL_STATUSES = frozenset(
    {"pushed", "failed", "suppressed", "superseded", "expired"}
)
ALARM_SEVERITIES = ("critical", "high", "medium", "low")
_SEVERITY_SET = frozenset(ALARM_SEVERITIES)


class AppError(Exception):
    """带业务码的异常，对应 Node 版的 AppError。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class AlarmDiagnosis(TypedDict):
    provider: str
    markdown: str
    conversation_id: str
    message_id: str
    repair_id: Optional[int]


@dataclass
class AlarmEvent:
    event_id: str
    equipment_code: str
    equipment_name: str = ""
    fault_code: str = ""
    severity: str = "medium"
    occurred_at: str = ""
    # 故障描述；入站兼容 fault_description 与旧字段 message。
    message: str = ""
    line_code: str = ""
    station_code: str = ""
    cleared: bool = False
    raw: Any = None
    status: str = "queued"
    status_reason: str = ""
    error: Optional[dict[str, str]] = None
    delivery_status: str = ""
    delivery_error: str = ""
    diagnosis: Optional[AlarmDiagnosis] = None
    summary: str = ""
    received_at: int = 0
    updated_at: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AlarmEvent":
        if not isinstance(data, dict) or not data.get("event_id"):
            raise ValueError("invalid alarm event")
        diagnosis = data.get("diagnosis")
        error = data.get("error")
        raw = data.get("raw")
        return cls(
            event_id=str(data.get("event_id") or ""),
            equipment_code=str(data.get("equipment_code") or ""),
            equipment_name=str(data.get("equipment_name") or ""),
            fault_code=str(data.get("fault_code") or ""),
            severity=normalize_severity(data.get("severity")),
            occurred_at=str(data.get("occurred_at") or ""),
            message=str(data.get("message") or ""),
            line_code=str(data.get("line_code") or ""),
            station_code=str(data.get("station_code") or ""),
            cleared=bool(data.get("cleared")),
            raw=raw if raw is not None else {},
            status=str(data.get("status") or "queued"),
            status_reason=str(data.get("status_reason") or ""),
            error=error if isinstance(error, dict) else None,
            delivery_status=str(data.get("delivery_status") or ""),
            delivery_error=str(data.get("delivery_error") or ""),
            diagnosis=diagnosis if isinstance(diagnosis, dict) else None,
            summary=str(data.get("summary") or ""),
            received_at=_as_int(data.get("received_at")),
            updated_at=_as_int(data.get("updated_at")),
        )


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _str(value: Any, max_len: int = 512) -> str:
    return value.strip()[:max_len] if isinstance(value, str) else ""


def _as_record(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def normalize_severity(raw: Any) -> str:
    text = _str(raw, 16).lower()
    return text if text in _SEVERITY_SET else "medium"


def severity_rank(severity: str) -> int:
    return {"critical": 3, "high": 2, "medium": 1}.get(severity, 0)


def valid_iso_date(raw: str) -> bool:
    if not raw:
        return False
    text = raw.replace("Z", "+00:00").replace("z", "+00:00")
    try:
        dt.datetime.fromisoformat(text)
        return True
    except ValueError:
        return False


def parse_alarm_payload(body: Any, now_sec: int) -> AlarmEvent:
    """严格按入站契约校验；控制流只认这些字段，不从正文猜测。"""
    data = _as_record(body)
    event_id = _str(data.get("event_id"), 200)
    if not event_id:
        raise AppError("invalid_payload", "缺少必填字段 event_id")
    equipment_code = _str(data.get("equipment_code"), 120)
    if not equipment_code:
        raise AppError("invalid_payload", "缺少必填字段 equipment_code")
    fault_code = _str(data.get("fault_code"), 120)
    if not fault_code:
        raise AppError("invalid_payload", "缺少必填字段 fault_code")
    occurred_at = _str(data.get("occurred_at"), 64)
    if not occurred_at:
        raise AppError("invalid_payload", "缺少必填字段 occurred_at")
    if not valid_iso_date(occurred_at):
        raise AppError("invalid_payload", "occurred_at 须为 ISO-8601 时间")

    raw_field = data.get("raw")
    if "raw" in data and (
        raw_field is None or not isinstance(raw_field, (dict, list))
    ):
        raise AppError("invalid_payload", "raw 须为 JSON 对象")

    description = _str(data.get("fault_description"), 2000) or _str(
        data.get("message"), 2000
    )
    return AlarmEvent(
        event_id=event_id,
        equipment_code=equipment_code,
        equipment_name=_str(data.get("equipment_name"), 200),
        fault_code=fault_code,
        severity=normalize_severity(data.get("severity")),
        occurred_at=occurred_at,
        message=description,
        line_code=_str(data.get("line_code"), 120),
        station_code=_str(data.get("station_code"), 120),
        cleared=data.get("cleared") is True,
        raw=raw_field if isinstance(raw_field, (dict, list)) else {},
        status="queued",
        status_reason="",
        error=None,
        delivery_status="",
        delivery_error="",
        diagnosis=None,
        summary="",
        received_at=now_sec,
        updated_at=now_sec,
    )


def equipment_label(event: AlarmEvent) -> str:
    if event.equipment_name:
        return f"{event.equipment_name}（{event.equipment_code}）"
    return event.equipment_code


def _render_header(event: AlarmEvent) -> list[str]:
    lines = [
        "## 设备故障告警",
        f"- 设备：{equipment_label(event)}",
        f"- 故障码：{event.fault_code}",
        f"- 时间：{event.occurred_at}",
        f"- 严重度：{event.severity}",
    ]
    if event.line_code:
        lines.append(f"- 产线：{event.line_code}")
    if event.station_code:
        lines.append(f"- 工位：{event.station_code}")
    if event.message:
        lines.append(f"- 原始信息：{event.message}")
    return lines


def render_diagnosis_card(event: AlarmEvent, diagnosis: AlarmDiagnosis) -> str:
    """维修管理 AI 诊断结论直接以 Markdown 形式并入告警卡片。"""
    body = str(diagnosis.get("markdown") or "").strip()
    lines = [
        *_render_header(event),
        "",
        "### AI 诊断（维修管理）",
        (
            f"{body[:2600]}\n\n…（诊断内容过长已截断）"
            if len(body) > 2600
            else body
        ),
        "",
        f"- 事件ID：{event.event_id}",
    ]
    return "\n".join(lines)


def render_degraded_card(event: AlarmEvent) -> str:
    """AI 诊断不可用时的降级卡片：保证告警本身仍然送达。"""
    return "\n".join(
        [
            *_render_header(event),
            "",
            "### AI 诊断",
            "- AI 诊断服务暂不可用，请按设备手册与现场情况处置。",
            "",
            f"- 事件ID：{event.event_id}",
        ]
    )


def render_recovery_card(event: AlarmEvent) -> str:
    """设备恢复卡片，不调用 AI。"""
    lines = [
        "## 设备恢复",
        f"- 设备：{equipment_label(event)}",
        f"- 故障码：{event.fault_code}",
        f"- 恢复时间：{event.occurred_at}",
    ]
    if event.line_code:
        lines.append(f"- 产线：{event.line_code}")
    if event.station_code:
        lines.append(f"- 工位：{event.station_code}")
    if event.message:
        lines.append(f"- 原始信息：{event.message}")
    lines.extend(["", f"- 事件ID：{event.event_id}"])
    return "\n".join(lines)
