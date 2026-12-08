"""FastAPI entrypoint."""

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api import (
    approvals,
    billing,
    conversations,
    intel,
    meet,
    missions,
    profiles,
    transcribe,
)
from app.core.auth import router as auth_router
from app.core.deps import get_container
from app.core.errors import AppError
from app.realtime import meet_stream, websocket_manager
from app.realtime.session_manager import manager

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    get_container()
    yield
    await manager.shutdown()


app = FastAPI(title="Sakhi voice agents", version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in get_container().settings.cors_origins.split(",")],
    allow_methods=["*"], allow_headers=["*"],
)


@app.exception_handler(AppError)
async def app_error_handler(_req: Request, exc: AppError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"error": exc.to_dict()})


@app.get("/api/health")
async def health() -> dict:
    c = get_container()
    return {
        "ok": True,
        "demo_mode": c.demo,
        "llm": {"provider": c.llm.name, "configured": c.settings.llm_configured,
                "model": c.settings.openrouter_model},
        "speech": {"provider": "sarvam", "configured": c.voice_available,
                   "tts_model": c.settings.sarvam_tts_model,
                   "stt_model": c.settings.sarvam_stt_model},
        "database": {"provider": c.repo.name, "configured": c.settings.db_configured},
        "meet": {"configured": c.settings.meet_configured and c.meet is not None
                 and c.voice_available},
    }


app.include_router(auth_router)
app.include_router(profiles.router)
app.include_router(missions.router)
app.include_router(conversations.router)
app.include_router(approvals.router)
app.include_router(billing.router)
app.include_router(transcribe.router)
app.include_router(meet.router)
app.include_router(intel.router)
app.include_router(websocket_manager.router)
app.include_router(meet_stream.router)
