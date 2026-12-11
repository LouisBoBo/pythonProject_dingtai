"""MES 设备 AI 诊断中转服务入口。"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.alarm.service import INGEST_PATH, AlarmManager
from app.alarm.settings import load_alarm_settings
from app.api.routes import api_router
from app.api.routes.alarm_admin import router as alarm_admin_router
from app.api.routes.alarm_hooks import router as alarm_hooks_router
from app.config import get_settings

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s - %(message)s",
)

settings = get_settings()

_root_path = (settings.root_path or "").rstrip("/")


@asynccontextmanager
async def lifespan(app: FastAPI):
    manager = AlarmManager(load_alarm_settings())
    app.state.alarm = manager
    await manager.start()
    try:
        yield
    finally:
        await manager.stop()


app = FastAPI(
    title="鼎泰 MES · 设备 AI 诊断服务",
    description=(
        "对外提供 MES「AI诊断」中转接口：接收维修故障信息，"
        "后端调用 Dify chat-messages，返回故障分析与解决方案。"
        "同时承载设备故障采集告警：入站、排队、降噪、AI 诊断、企业微信推送。"
        "Dify API Key 仅存放于服务端环境变量。"
    ),
    version="1.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
    # 子路径反代时 Swagger 才能正确请求 /dingtai-api/openapi.json
    root_path=_root_path,
    lifespan=lifespan,
)

# 开发联调允许跨域；生产建议由网关同源反代 MES，再收紧 allow_origins
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api_router)
app.include_router(alarm_admin_router)
app.include_router(alarm_hooks_router)


@app.get("/", summary="服务根路径", tags=["系统"])
async def root() -> dict:
    return {
        "service": "dingtai-ai-diagnose",
        "docs": "/docs",
        "diagnose": "POST /api/equipment/ai-diagnose",
        "alarm_ingest": f"POST {INGEST_PATH}",
    }


def run() -> None:
    import uvicorn

    uvicorn.run(
        "app.main:app",
        host=settings.app_host,
        port=settings.app_port,
        reload=True,
    )


if __name__ == "__main__":
    run()
