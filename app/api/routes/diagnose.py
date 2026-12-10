"""设备 AI 诊断接口。"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends

from app.config import Settings, get_settings
from app.schemas.diagnose import (
    AiDiagnoseData,
    AiDiagnoseRequest,
    AiDiagnoseResponse,
)
from app.services.dify_client import DifyClient, DifyError, build_fault_query

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/equipment", tags=["设备 AI 诊断"])


@router.post(
    "/ai-diagnose",
    response_model=AiDiagnoseResponse,
    response_model_by_alias=True,
    summary="设备故障 AI 诊断",
    description=(
        "MES「AI诊断」按钮调用本接口。服务端将设备编号与故障描述拼成 query，"
        "转发至 Dify `POST /v1/chat-messages`（blocking），取出 `answer` 返回前端展示。"
        "API Key 仅保存在本服务环境变量中，前端不得直连 Dify。"
        "单次诊断不传 conversation_id，避免不同设备上下文串扰。"
    ),
)
async def ai_diagnose(
    body: AiDiagnoseRequest,
    settings: Settings = Depends(get_settings),
) -> AiDiagnoseResponse:
    query = build_fault_query(
        equipment_code=body.equipment_code,
        fault_desc=body.fault_desc,
        equipment_name=body.equipment_name,
    )
    user = (body.user or f"mes_repair_{body.repair_id or 'anon'}").strip()

    client = DifyClient(settings)
    try:
        result = await client.chat_messages(query=query, user=user)
    except DifyError as exc:
        logger.warning(
            "AI 诊断失败 repair_id=%s equipment=%s err=%s",
            body.repair_id,
            body.equipment_code,
            exc.message,
        )
        # 配置/连接类错误保留明细，便于联调；其余统一兜底
        if (
            exc.message.startswith("未配置")
            or "非法字符" in exc.message
            or "疑似服务端是 HTTP" in exc.message
            or exc.message.startswith("诊断服务超时")
        ):
            msg = exc.message
        else:
            msg = "诊断服务暂不可用"
        return AiDiagnoseResponse(code=1, message=msg, data=None)
    except Exception:
        logger.exception(
            "AI 诊断未知异常 repair_id=%s equipment=%s",
            body.repair_id,
            body.equipment_code,
        )
        return AiDiagnoseResponse(code=1, message="诊断服务暂不可用", data=None)

    answer = (result.get("answer") or "").strip()
    if not answer:
        return AiDiagnoseResponse(code=1, message="诊断服务暂不可用", data=None)

    return AiDiagnoseResponse(
        code=0,
        message="ok",
        data=AiDiagnoseData(
            diagnosis=answer,
            conversation_id=result.get("conversation_id"),
            message_id=result.get("message_id"),
            repair_id=body.repair_id,
        ),
    )


@router.get(
    "/health",
    summary="诊断服务健康检查",
    description="供 MES 或运维探活；不调用 Dify。",
)
async def health(settings: Settings = Depends(get_settings)) -> dict:
    key = settings.dify_api_key.strip()
    configured = bool(key) and key not in {
        "app-xxxxxxxxxxxxxxxxxxxxxxxx",
        "app-请替换为你的密钥",
    }
    return {
        "code": 0,
        "message": "ok",
        "data": {
            "difyConfigured": configured,
            "difyApiBase": settings.dify_api_base,
        },
    }
