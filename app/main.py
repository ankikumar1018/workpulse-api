"""FastAPI application factory and configuration."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.exception_handlers import register_exception_handlers
from app.api.utils import make_success_response
from app.api.v1 import api_router
from app.schemas import SuccessEnvelope
from app.schemas.common import HealthStatus
from core.config import settings
from core.database import close_db, init_db
import ngrok_fastapi
import asyncio
from contextlib import asynccontextmanager, suppress

from app.workers.schedule_runner import run_scheduler

def create_app() -> FastAPI:
    """Create and configure the FastAPI application."""

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        settings.validate_security_settings()
        await init_db()

        scheduler_task = asyncio.create_task(run_scheduler())

        try:
            yield
        finally:
            scheduler_task.cancel()

            with suppress(asyncio.CancelledError):
                await scheduler_task

            await close_db()
    app = FastAPI(
        title=settings.APP_NAME,
        description="Workforce communication automation platform",
        version=settings.APP_VERSION,
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )

    # ngrok integration for local development
    ngrok_fastapi.attach(
        app,
        ngrok_fastapi.Config(port=8000),
    )

    # CORS middleware
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.CORS_ORIGINS,
        allow_credentials=settings.CORS_ALLOW_CREDENTIALS,
        allow_methods=settings.CORS_ALLOW_METHODS,
        allow_headers=settings.CORS_ALLOW_HEADERS,
    )

    @app.middleware("http")
    async def add_security_headers(request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        return response

    register_exception_handlers(app)

    # Health check endpoint
    @app.get("/health", response_model=SuccessEnvelope, tags=["Health"])
    async def health_check():
        """Health check endpoint."""
        return make_success_response(
            {
                "status": HealthStatus.HEALTHY,
                "version": settings.APP_VERSION,
            }
        )

    app.include_router(api_router)

    return app


app = create_app()
