from typing import Optional

from pydantic import BaseModel, Field


class AiDiagnoseRequest(BaseModel):
    """AI 诊断请求体。"""

    repair_id: Optional[int] = Field(
        default=None,
        alias="repairId",
        description="维修列表当前行 ID，可选；用于日志与后续落库关联",
    )
    equipment_code: str = Field(
        ...,
        alias="equipmentCode",
        min_length=1,
        description="设备编号，如 DR-A3",
    )
    fault_desc: str = Field(
        ...,
        alias="faultDesc",
        min_length=1,
        description="故障现象描述",
    )
    user: Optional[str] = Field(
        default=None,
        description="MES 当前操作员唯一标识；未传时使用默认值",
    )
    equipment_name: Optional[str] = Field(
        default=None,
        alias="equipmentName",
        description="设备名称（可选），拼入 query 便于助手理解",
    )

    model_config = {
        "populate_by_name": True,
        "json_schema_extra": {
            "examples": [
                {
                    "repairId": 12345,
                    "equipmentCode": "DR-A3",
                    "equipmentName": "钻孔机A3",
                    "faultDesc": "主轴异常夹刀，手动清洗夹头无果",
                    "user": "mes_user_001",
                }
            ]
        },
    }


class AiDiagnoseData(BaseModel):
    """诊断结果数据。"""

    diagnosis: str = Field(..., description="故障分析与解决方案文本（来自 Dify answer）")
    conversation_id: Optional[str] = Field(
        default=None,
        alias="conversationId",
        description="Dify 会话 ID（单次诊断通常可忽略）",
    )
    message_id: Optional[str] = Field(
        default=None,
        alias="messageId",
        description="Dify 消息 ID",
    )
    repair_id: Optional[int] = Field(
        default=None,
        alias="repairId",
        description="回传的维修记录 ID",
    )

    model_config = {"populate_by_name": True}


class AiDiagnoseResponse(BaseModel):
    """统一响应包装。"""

    code: int = Field(..., description="业务码，0 表示成功")
    message: str = Field(default="ok", description="提示信息")
    data: Optional[AiDiagnoseData] = Field(default=None, description="诊断结果")
