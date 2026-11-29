import logging
import os
from contextlib import asynccontextmanager

from ddtrace import config, tracer

config.fastapi["service_name"] = "nestswipe-backend"
import ddtrace.auto  # noqa: E402, F401

from app.services.share_privacy import SharePrivacyMiddleware, ShareTokenTraceFilter

tracer.configure(trace_processors=[ShareTokenTraceFilter()])

if os.getenv("DD_LLMOBS_ENABLED", "").lower() == "true":
    from ddtrace.llmobs import LLMObs

    LLMObs.enable(
        agent_service=os.getenv("DD_LLMOBS_ML_APP", "nestswipe"),
        integrations_enabled=True,
    )

from fastapi import FastAPI

logging.basicConfig(level=logging.INFO)
from fastapi.middleware.cors import CORSMiddleware

from app.api import (
    archives,
    auth,
    favorites,
    household,
    listings,
    notifications,
    photos,
    sharing,
    settings as settings_router,
    stats as stats_router,
)
from app.config import settings


@asynccontextmanager
async def lifespan(app: FastAPI):
    from app.scheduler import start_scheduler, stop_scheduler

    if settings.scheduler_enabled:
        await start_scheduler()
    yield
    if settings.scheduler_enabled:
        stop_scheduler()


app = FastAPI(title="Nestswipe", lifespan=lifespan)

app.add_middleware(SharePrivacyMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in settings.allowed_origins.split(",")],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(archives.router, prefix="/api/v1/archives", tags=["archives"])
app.include_router(auth.router, prefix="/api/v1/auth", tags=["auth"])
app.include_router(listings.router, prefix="/api/v1/listings", tags=["listings"])
app.include_router(favorites.router, prefix="/api/v1/favorites", tags=["favorites"])
app.include_router(
    sharing.management_router, prefix="/api/v1/favorites", tags=["sharing"]
)
app.include_router(
    sharing.public_router, prefix="/api/v1/public/listings", tags=["sharing"]
)
app.include_router(household.router, prefix="/api/v1/household", tags=["household"])
app.include_router(
    notifications.router, prefix="/api/v1/notifications", tags=["notifications"]
)
app.include_router(settings_router.router, prefix="/api/v1/settings", tags=["settings"])
app.include_router(photos.router, prefix="/api/v1/photos", tags=["photos"])
app.include_router(stats_router.router, prefix="/api/v1/stats", tags=["stats"])


@app.get("/api/v1/health")
async def health():
    return {"status": "ok"}
