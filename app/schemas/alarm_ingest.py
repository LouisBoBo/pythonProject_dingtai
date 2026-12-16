"""MES 故障事件入站 Webhook 的请求 / 响应模型（供 OpenAPI 与入站解析）。"""

from __future__ import annotations

from typing import Any, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field

# Swagger / 对接文档用的完整示例（与 model 字段保持一致）
ALARM_INGEST_EXAMPLE_FAULT: dict[str, Any] = {
    "event_id": "evt-20260310-001",
    "equipment_code": "DR-A3",
    "equipment_name": "钻孔机A3",
    "fault_code": "E1024",
    "severity": "high",
    "occurred_at": "2026-03-10T08:15:30+08:00",
    "fault_description": "主轴异常夹刀，手动清洗夹头无效",
    "line_code": "L1",
    "station_code": "ST-03",
    "cleared": False,
    "raw": {"source": "mes"},
}

ALARM_INGEST_EXAMPLE_RECOVERY: dict[str, Any] = {
    "event_id": "evt-20260310-001-clear",
    "equipment_code": "DR-A3",
    "equipment_name": "钻孔机A3",
    "fault_code": "E1024",
    "severity": "high",
    "occurred_at": "2026-03-10T09:00:00+08:00",
    "fault_description": "故障已恢复",
    "cleared": True,
}


class AlarmIngestRequest(BaseModel):
    """MES 推送的故障 / 恢复事件体。"""

    model_config = ConfigDict(
        json_schema_extra={
            "example": ALARM_INGEST_EXAMPLE_FAULT,
            "examples": [
                ALARM_INGEST_EXAMPLE_FAULT,
                ALARM_INGEST_EXAMPLE_RECOVERY,
            ],
        }
    )

    event_id: str = Field(
        ...,
        min_length=1,
        max_length=200,
        description="事件唯一 ID（幂等键）；重复投递同一 event_id 不会重复分析/推送",
        examples=["evt-20260310-001"],
    )
    equipment_code: str = Field(
        ...,
        min_length=1,
        max_length=120,
        description="设备编号",
        examples=["DR-A3"],
    )
    fault_code: str = Field(
        ...,
        min_length=1,
        max_length=120,
        description="故障码",
        examples=["E1024"],
    )
    occurred_at: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description="发生时间，ISO-8601（如 2026-03-10T08:15:30+08:00 或带 Z）",
        examples=["2026-03-10T08:15:30+08:00"],
    )
    equipment_name: Optional[str] = Field(
        default=None,
        max_length=200,
        description="设备名称（可选）",
        examples=["钻孔机A3"],
    )
    severity: Optional[Literal["critical", "high", "medium", "low"]] = Field(
        default=None,
        description="严重级别；未传或非法值按 medium 处理",
        examples=["high"],
    )
    fault_description: Optional[str] = Field(
        default=None,
        max_length=2000,
        description="故障现象描述（优先于 message）",
        examples=["主轴异常夹刀，手动清洗夹头无效"],
    )
    message: Optional[str] = Field(
        default=None,
        max_length=2000,
        description="故障描述旧字段；未传 fault_description 时回退使用",
    )
    line_code: Optional[str] = Field(
        default=None,
        max_length=120,
        description="产线编码（可选）",
    )
    station_code: Optional[str] = Field(
        default=None,
        max_length=120,
        description="工位编码（可选）",
    )
    cleared: bool = Field(
        default=False,
        description="是否为恢复/消警事件；true 时走恢复卡片逻辑",
    )
    raw: Optional[Union[dict[str, Any], list[Any]]] = Field(
        default=None,
        description="原始附加 JSON（对象或数组）；省略即可，勿传 null",
    )


class AlarmIngestResponse(BaseModel):
    """入站 ACK 响应。"""

    ok: bool = Field(..., description="是否处理成功（鉴权与落账层面）")
    accepted: Optional[bool] = Field(
        default=None,
        description="是否为首次受理；重复投递时为 false",
    )
    duplicate: Optional[bool] = Field(
        default=None,
        description="是否命中幂等（同 event_id 已存在）",
    )
    event_id: Optional[str] = Field(default=None, description="事件 ID")
    status: Optional[str] = Field(
        default=None,
        description="事件当前状态，如 queued / analyzing / pushed",
    )
    code: Optional[str] = Field(
        default=None,
        description="失败业务码，如 unauthorized / invalid_payload / ingest_not_ready",
    )
    detail: Optional[str] = Field(default=None, description="失败说明")
