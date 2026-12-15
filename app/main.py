"""API readiness includes a real PostgreSQL query."""
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.api.errors import validation_error_response
from app.api.routes import (
    announcements,
    auth,
    commitments,
    distributions,
    moderation,
    notifications,
    opportunities,
    promoting_entity,
    wallet,
    webhooks,
)
from app.database import engine


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    engine.dispose()


app = FastAPI(title="Fintech API", version="0.1.0", lifespan=lifespan, docs_url="/api/docs", openapi_url="/api/openapi.json")
app.add_exception_handler(RequestValidationError, validation_error_response)
app.include_router(announcements.router)
app.include_router(auth.router)
app.include_router(commitments.router)
app.include_router(commitments.me_router)
app.include_router(distributions.router)
app.include_router(distributions.me_router)
app.include_router(moderation.router)
app.include_router(notifications.router)
app.include_router(opportunities.router)
app.include_router(opportunities.me_router)
app.include_router(promoting_entity.router)
app.include_router(wallet.router)
app.include_router(webhooks.router)


@app.get("/api/health", tags=["health"])
def health() -> dict[str, str]:
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except SQLAlchemyError:
        raise HTTPException(status_code=503, detail="Database unavailable") from None
    return {"status": "ok", "service": "backend", "database": "ok"}
