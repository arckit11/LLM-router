"""Latency analytics API endpoints."""

from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select, text, literal_column
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import TraceSpan
from app.db.session import get_db
from app.timeutil import iso, to_naive_utc, utcnow

router = APIRouter(prefix="/latency", tags=["latency"])


@router.get("/percentiles")
async def latency_percentiles(
    db: AsyncSession = Depends(get_db),
    model: Optional[str] = Query(None),
    hours: int = Query(24, ge=1, le=720),
):
    """P50, P95, P99 latency percentiles per model.

    Uses PostgreSQL's ``percentile_cont`` ordered-set aggregate via raw SQL
    because SQLAlchemy's ORM doesn't natively support ordered-set aggregates.
    """
    model_filter = ""
    params: dict = {"since": utcnow() - timedelta(hours=hours)}

    if model:
        model_filter = "AND model = :model"
        params["model"] = model

    query = text(f"""
        SELECT
            model,
            percentile_cont(0.50) WITHIN GROUP (ORDER BY latency_ms) AS p50,
            percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) AS p95,
            percentile_cont(0.99) WITHIN GROUP (ORDER BY latency_ms) AS p99,
            avg(latency_ms) AS avg_latency,
            count(*) AS sample_count
        FROM trace_spans
        WHERE kind = 'llm' AND created_at >= :since
            {model_filter}
        GROUP BY model
        ORDER BY model
    """)

    result = await db.execute(query, params)
    rows = result.all()

    return [
        {
            "model": row.model,
            "p50": float(row.p50) if row.p50 is not None else None,
            "p95": float(row.p95) if row.p95 is not None else None,
            "p99": float(row.p99) if row.p99 is not None else None,
            "avg_latency": float(row.avg_latency) if row.avg_latency is not None else None,
            "sample_count": row.sample_count,
        }
        for row in rows
    ]


@router.get("/overall")
async def latency_overall(
    db: AsyncSession = Depends(get_db),
    hours: int = Query(24, ge=1, le=720),
):
    """Percentiles over all calls together.

    These can't be derived from the per-model figures: an average of
    percentiles is not the percentile of anything.
    """
    query = text("""
        SELECT
            percentile_cont(0.50) WITHIN GROUP (ORDER BY latency_ms) AS p50,
            percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) AS p95,
            percentile_cont(0.99) WITHIN GROUP (ORDER BY latency_ms) AS p99,
            count(*) AS sample_count
        FROM trace_spans
        WHERE kind = 'llm' AND created_at >= :since
    """)
    result = await db.execute(query, {"since": utcnow() - timedelta(hours=hours)})
    row = result.one()
    return {
        "p50": float(row.p50 or 0),
        "p95": float(row.p95 or 0),
        "p99": float(row.p99 or 0),
        "sample_count": row.sample_count,
    }


@router.get("/timeseries")
async def latency_timeseries(
    db: AsyncSession = Depends(get_db),
    from_dt: Optional[datetime] = Query(None),
    to_dt: Optional[datetime] = Query(None),
    interval: str = Query("hour", pattern="^(hour|day)$"),
    model: Optional[str] = Query(None),
):
    """Hourly or daily latency trends: avg latency and P95 over time."""
    trunc_expr = func.date_trunc(interval, TraceSpan.created_at)

    # Use raw SQL expression for percentile_cont within the ORM-built query.
    # `text()` objects do not support `.label()`, so include the alias
    # directly in the SQL expression.
    # Use `literal_column` so SQLAlchemy can label and return the column
    p95_expr = literal_column(
        "percentile_cont(0.95) WITHIN GROUP (ORDER BY trace_spans.latency_ms)"
    ).label("p95_latency")

    stmt = select(
        trunc_expr.label("bucket"),
        func.avg(TraceSpan.latency_ms).label("avg_latency"),
        p95_expr,
        func.count(TraceSpan.id).label("sample_count"),
    )

    stmt = stmt.where(TraceSpan.kind == "llm")
    if model:
        stmt = stmt.where(TraceSpan.model == model)
    if from_dt:
        stmt = stmt.where(TraceSpan.created_at >= to_naive_utc(from_dt))
    if to_dt:
        stmt = stmt.where(TraceSpan.created_at <= to_naive_utc(to_dt))

    stmt = stmt.group_by(text("1")).order_by(text("1"))

    result = await db.execute(stmt)
    rows = result.all()

    return [
        {
            "hour": iso(row.bucket),
            "latency_ms": float(row.avg_latency) if row.avg_latency is not None else None,
            "p95_latency": float(row.p95_latency) if row.p95_latency is not None else None,
            "sample_count": row.sample_count,
        }
        for row in rows
    ]
