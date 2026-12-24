"""FastAPI application entry point for the LLM Observability Platform."""

import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import timedelta

from fastapi import Depends, FastAPI, Query
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import allowed_origins, api_key, require_api_key
from app.consumer import consume_forever
from app.db.migrate import migrate
from app.db.models import Base, TraceSpan
from app.db.session import async_session, engine, get_db
from app.retention import enforce_forever, retention_days
from app.routers import alerts, cost, latency, otlp, traces
from app.timeutil import iso, utcnow

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
)
logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Lifespan: create tables + start Redis consumer
# ---------------------------------------------------------------------------
@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan handler.

    On startup:
      1. Create database tables if they don't exist.
      2. Launch the Redis Streams consumer as a background task.

    On shutdown:
      1. Cancel the consumer task.
      2. Dispose of the SQLAlchemy engine.
    """
    # Create tables
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await migrate(conn)
    logger.info("Database tables created / verified.")

    # Start consumer
    tasks = [asyncio.create_task(consume_forever(engine))]
    logger.info("Redis consumer background task started.")

    days = retention_days()
    if days:
        tasks.append(asyncio.create_task(enforce_forever(async_session, days)))
        logger.info("Retention: keeping %d days of data.", days)

    if not api_key():
        logger.warning(
            "LLMOBS_API_KEY is not set: anyone who can reach this server can "
            "read every prompt. Keep it on localhost or set a key."
        )

    yield

    # Shutdown
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    await engine.dispose()
    logger.info("Shutdown complete.")


# ---------------------------------------------------------------------------
# App setup
# ---------------------------------------------------------------------------
app = FastAPI(
    title="LLM Observability Platform",
    description="Backend API for monitoring LLM usage, costs, latency, and alerts.",
    version="1.0.0",
    lifespan=lifespan,
)

# CORS — only the dashboard's origins (LLMOBS_CORS_ORIGINS)
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins(),
    allow_methods=["GET", "POST"],
    allow_headers=["Authorization", "Content-Type", "X-API-Key"],
)

# Include routers under /api prefix
protected = [Depends(require_api_key)]
app.include_router(traces.router, prefix="/api", dependencies=protected)
app.include_router(cost.router, prefix="/api", dependencies=protected)
app.include_router(latency.router, prefix="/api", dependencies=protected)
app.include_router(alerts.router, prefix="/api", dependencies=protected)
# OpenTelemetry exporters expect the standard path, without /api.
app.include_router(otlp.router, dependencies=protected)


# ---------------------------------------------------------------------------
# Health check
# ---------------------------------------------------------------------------
@app.get("/health", tags=["health"])
async def health_check():
    """Simple health check endpoint."""
    return {"status": "healthy", "service": "llm-observability-backend"}


# ---------------------------------------------------------------------------
# Stats overview
# ---------------------------------------------------------------------------
@app.get("/api/stats/overview", tags=["stats"], dependencies=protected)
async def stats_overview(
    db: AsyncSession = Depends(get_db),
    hours: int = Query(24, ge=1, le=720),
):
    """Dashboard overview stats.

    Returns aggregate metrics including total spans, cost, active sessions,
    error rate, average latency, spans today, and top models.
    """
    # Total spans
    total_spans_result = await db.execute(select(func.count(TraceSpan.id)))
    total_spans = total_spans_result.scalar_one()

    # Total cost
    total_cost_result = await db.execute(
        select(func.coalesce(func.sum(TraceSpan.cost_usd), 0.0))
    )
    total_cost = float(total_cost_result.scalar_one())

    # Active sessions (distinct session_ids)
    active_sessions_result = await db.execute(
        select(func.count(func.distinct(TraceSpan.session_id))).where(
            TraceSpan.session_id.isnot(None)
        )
    )
    active_sessions = active_sessions_result.scalar_one()

    # Rates and latency are about model calls, not the steps that group them.
    is_llm = TraceSpan.kind == "llm"
    calls_result = await db.execute(
        select(func.count(TraceSpan.id), func.count(TraceSpan.error)).where(is_llm)
    )
    llm_calls, error_count = calls_result.one()
    error_rate = error_count / llm_calls if llm_calls else 0.0

    # Average latency
    avg_latency_result = await db.execute(
        select(func.coalesce(func.avg(TraceSpan.latency_ms), 0.0)).where(is_llm)
    )
    avg_latency = float(avg_latency_result.scalar_one())

    # Spans today (last 24h from now)
    cutoff = utcnow() - timedelta(hours=hours)
    spans_today_result = await db.execute(
        select(func.count(TraceSpan.id)).where(TraceSpan.created_at >= cutoff)
    )
    spans_today = spans_today_result.scalar_one()

    # Top models by call count
    top_models_result = await db.execute(
        select(
            TraceSpan.model,
            func.count(TraceSpan.id).label("call_count"),
            func.coalesce(func.sum(TraceSpan.cost_usd), 0.0).label("total_cost"),
        )
        .where(is_llm)
        .group_by(TraceSpan.model)
        .order_by(func.count(TraceSpan.id).desc())
        .limit(10)
    )
    top_models = [
        {
            "model": row.model,
            "call_count": row.call_count,
            "total_cost": float(row.total_cost),
        }
        for row in top_models_result.all()
    ]

    # Recent traces (last 10 spans)
    recent_stmt = (
        select(TraceSpan)
        .order_by(TraceSpan.created_at.desc())
        .limit(10)
    )
    recent_result = await db.execute(recent_stmt)
    recent_spans = recent_result.scalars().all()
    recent_traces = [
        {
            "trace_id": s.trace_id,
            "span_id": s.span_id,
            "kind": s.kind,
            "name": s.name,
            "model": s.model,
            "latency_ms": s.latency_ms,
            "cost_usd": s.cost_usd,
            "error": s.error,
            "created_at": iso(s.created_at),
        }
        for s in recent_spans
    ]

    # Cost trend (hourly for last 24h)
    trend_cutoff = utcnow() - timedelta(hours=24)
    trend_stmt = (
        select(
            func.date_trunc("hour", TraceSpan.created_at).label("hour"),
            func.coalesce(func.sum(TraceSpan.cost_usd), 0.0).label("cost_usd"),
        )
        .where(TraceSpan.created_at >= trend_cutoff)
        .group_by(text("1"))
        .order_by(text("1"))
    )
    trend_result = await db.execute(trend_stmt)
    cost_trend = [
        {
            "hour": iso(row.hour),
            "cost_usd": float(row.cost_usd),
        }
        for row in trend_result.all()
    ]

    return {
        "total_spans": total_spans,
        "llm_calls": llm_calls,
        "total_cost": total_cost,
        "active_sessions": active_sessions,
        "error_rate": round(error_rate, 4),
        "avg_latency": round(avg_latency, 2),
        "spans_today": spans_today,
        "top_models": top_models,
        "recent_traces": recent_traces,
        "cost_trend": cost_trend,
    }
