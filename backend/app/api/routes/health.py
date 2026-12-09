"""Health check endpoint verifying PostgreSQL and Redis connectivity."""

from typing import Literal

from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.db.session import check_postgres_health
from app.services.redis_client import check_redis_health

router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    """Response schema for `GET /health`."""

    status: Literal["ok", "degraded"]
    postgres: Literal["ok", "error"]
    redis: Literal["ok", "error"]


@router.get("/health", response_model=HealthResponse)
async def health_check(request: Request) -> JSONResponse:
    """Verify PostgreSQL and Redis connectivity and return 200 or 503."""
    pg_ok = await check_postgres_health(request.app.state.db_engine)
    redis_ok = await check_redis_health(request.app.state.redis_client)

    all_ok = pg_ok and redis_ok
    payload = HealthResponse(
        status="ok" if all_ok else "degraded",
        postgres="ok" if pg_ok else "error",
        redis="ok" if redis_ok else "error",
    )
    return JSONResponse(
        status_code=status.HTTP_200_OK if all_ok else status.HTTP_503_SERVICE_UNAVAILABLE,
        content=payload.model_dump(),
    )
