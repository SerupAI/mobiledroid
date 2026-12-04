"""MobileDroid API main application."""

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
import structlog

from src.config import settings
from src.db import init_db
from src.routers import (
    profiles_router,
    devices_router,
    tasks_router,
    fingerprints_router,
    stream_router,
    snapshots_router,
    chat_router,
    debug_router,
    settings_router,
    proxies_router,
    connectors_router,
    admin_router,
    apps_router,
    scripts_router,
)

# Configure structured logging
import logging

# Set log level based on debug mode
log_level = logging.DEBUG if settings.debug else logging.INFO
logging.basicConfig(level=log_level)

structlog.configure(
    processors=[
        structlog.stdlib.filter_by_level,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.stdlib.PositionalArgumentsFormatter(),
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        structlog.processors.UnicodeDecoder(),
        structlog.processors.JSONRenderer() if not settings.debug else structlog.dev.ConsoleRenderer(),
    ],
    wrapper_class=structlog.stdlib.BoundLogger,
    context_class=dict,
    logger_factory=structlog.stdlib.LoggerFactory(),
    cache_logger_on_first_use=True,
)

logger = structlog.get_logger()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan events."""
    # Startup
    logger.info("Starting MobileDroid API", version=settings.app_version)

    # Initialize database
    await init_db()
    logger.info("Database initialized")

    # Initialize Redis and task queue
    try:
        from src.services.redis_service import init_redis, check_redis_health
        from src.services.task_queue_service import init_task_queue

        await init_redis()
        await init_task_queue()

        if await check_redis_health():
            logger.info("Redis and task queue initialized")
        else:
            logger.warning("Redis health check failed - task queue may not work")
    except Exception as e:
        logger.warning("Failed to initialize Redis/task queue", error=str(e))

    # Seed initial data (idempotent - skips if already seeded)
    try:
        from src.db.session import AsyncSessionLocal
        from src.services.seed_service import SeedService

        async with AsyncSessionLocal() as db:
            seed_service = SeedService(db)
            await seed_service.seed_initial_data(force=False)

        logger.info("Seed check completed")
    except Exception as e:
        # Log error but don't fail startup - seed can be retried via /admin/seed
        logger.error("Failed to seed initial data", error=str(e))

    # Initialize service connectors
    try:
        from src.db.session import AsyncSessionLocal
        from src.services.connector_service import ConnectorService

        async with AsyncSessionLocal() as db:
            connector_service = ConnectorService(db)
            await connector_service.initialize_connectors()

        logger.info("Service connectors initialized")
    except Exception as e:
        logger.warning("Failed to initialize connectors", error=str(e))

    yield

    # Shutdown
    logger.info("Shutting down MobileDroid API")

    # Close Redis connections
    try:
        from src.services.redis_service import close_redis
        from src.services.task_queue_service import close_task_queue

        await close_task_queue()
        await close_redis()
        logger.info("Redis connections closed")
    except Exception as e:
        logger.warning("Error closing Redis connections", error=str(e))


# Create FastAPI application
app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="Self-hosted AI-powered Android device automation platform",
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json",
    lifespan=lifespan,
)

# Configure CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # Configure properly in production
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# Exception handlers
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    """Global exception handler."""
    logger.error(
        "Unhandled exception",
        path=request.url.path,
        method=request.method,
        error=str(exc),
        exc_info=exc,
    )
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error"},
    )


# Include routers
app.include_router(profiles_router)
app.include_router(devices_router)
app.include_router(tasks_router)
app.include_router(fingerprints_router)
app.include_router(stream_router)
app.include_router(snapshots_router)
app.include_router(chat_router)
app.include_router(debug_router)
app.include_router(settings_router)
app.include_router(proxies_router)
app.include_router(connectors_router)
app.include_router(admin_router)
app.include_router(apps_router)
app.include_router(scripts_router)


# Health check endpoint
@app.get("/health", tags=["health"])
async def health_check():
    """Health check endpoint."""
    from src.services.redis_service import check_redis_health

    redis_healthy = False
    try:
        redis_healthy = await check_redis_health()
    except Exception:
        pass

    response = {
        "status": "healthy" if redis_healthy else "degraded",
        "version": settings.app_version,
        "services": {
            "database": "healthy",  # If we got here, DB is fine
            "redis": "healthy" if redis_healthy else "unhealthy",
        },
    }

    # Include commit SHA in debug mode
    if settings.debug:
        response["commit_sha"] = settings.commit_sha

    return response


# Root endpoint
@app.get("/", tags=["root"])
async def root():
    """Root endpoint with API info."""
    return {
        "name": settings.app_name,
        "version": settings.app_version,
        "docs": "/docs",
        "health": "/health",
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "main:app",
        host=settings.api_host,
        port=settings.api_port,
        reload=settings.debug,
    )
