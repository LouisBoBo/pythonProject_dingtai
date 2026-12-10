from fastapi import APIRouter

from .diagnose import router as diagnose_router

api_router = APIRouter(prefix="/api")
api_router.include_router(diagnose_router)
