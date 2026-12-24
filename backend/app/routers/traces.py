"""Trace-related API endpoints."""

import uuid
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Score, TraceSpan
from app.db.session import get_db
from app.timeutil import iso, to_naive_utc

router = APIRouter(prefix="/traces", tags=["traces"])


def _span_to_dict(span: TraceSpan) -> dict:
    """Convert a TraceSpan ORM object to a JSON-serializable dict."""
    return {
        "id": span.id,
        "span_id": span.span_id,
        "parent_span_id": span.parent_span_id,
        "kind": span.kind,
        "trace_id": span.trace_id,
        "session_id": span.session_id,
        "name": span.name,
        "model": span.model,
        "prompt": span.prompt,
        "response": span.response,
        "tokens_in": span.tokens_in,
        "tokens_out": span.tokens_out,
        "cost_usd": span.cost_usd,
        "latency_ms": span.latency_ms,
        "error": span.error,
        "tags": span.tags,
        "created_at": iso(span.created_at),
    }


# --------------------------------------------------------------------------
# GET /traces/sessions  (MUST be before /traces/{trace_id})
# --------------------------------------------------------------------------
@router.get("/sessions")
async def list_sessions(
    db: AsyncSession = Depends(get_db),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    """Return distinct session IDs with span count and total cost."""
    stmt = (
        select(
            TraceSpan.session_id,
            func.count(TraceSpan.id).label("span_count"),
            func.coalesce(func.sum(TraceSpan.cost_usd), 0.0).label("total_cost"),
            func.min(TraceSpan.created_at).label("first_seen"),
            func.max(TraceSpan.created_at).label("last_seen"),
        )
        .where(TraceSpan.session_id.isnot(None))
        .group_by(TraceSpan.session_id)
        .order_by(func.max(TraceSpan.created_at).desc())
        .limit(limit)
        .offset(offset)
    )
    result = await db.execute(stmt)
    rows = result.all()

    return [
        {
            "session_id": row.session_id,
            "span_count": row.span_count,
            "total_cost": float(row.total_cost),
            "first_seen": iso(row.first_seen),
            "last_seen": iso(row.last_seen),
        }
        for row in rows
    ]


# --------------------------------------------------------------------------
# GET /traces/models  (also before /traces/{trace_id})
# --------------------------------------------------------------------------
@router.get("/models")
async def list_models(db: AsyncSession = Depends(get_db)):
    """Return the models that have been called, for filter menus."""
    result = await db.execute(
        select(TraceSpan.model)
        .where(TraceSpan.kind == "llm", TraceSpan.model != "")
        .distinct()
        .order_by(TraceSpan.model)
    )
    return [row.model for row in result.all()]


# --------------------------------------------------------------------------
# GET /traces/{trace_id}
# --------------------------------------------------------------------------
@router.get("/{trace_id}")
async def get_trace(trace_id: str, db: AsyncSession = Depends(get_db)):
    """Return all spans for a given trace, ordered by created_at."""
    stmt = (
        select(TraceSpan)
        .where(TraceSpan.trace_id == trace_id)
        .order_by(TraceSpan.created_at)
    )
    result = await db.execute(stmt)
    spans = result.scalars().all()

    if not spans:
        raise HTTPException(status_code=404, detail="Trace not found")

    return [_span_to_dict(s) for s in spans]


# --------------------------------------------------------------------------
# Scores and feedback
# --------------------------------------------------------------------------
class ScoreIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    value: float = Field(..., allow_inf_nan=False)
    comment: Optional[str] = Field(None, max_length=2000)
    span_id: Optional[str] = Field(None, max_length=32)


def _score_to_dict(score: Score) -> dict:
    return {
        "id": score.id,
        "trace_id": score.trace_id,
        "span_id": score.span_id,
        "name": score.name,
        "value": score.value,
        "comment": score.comment,
        "created_at": iso(score.created_at),
    }


@router.get("/{trace_id}/scores")
async def list_scores(trace_id: str, db: AsyncSession = Depends(get_db)):
    """Return the scores on a trace, oldest first."""
    result = await db.execute(
        select(Score).where(Score.trace_id == trace_id).order_by(Score.created_at, Score.id)
    )
    return [_score_to_dict(s) for s in result.scalars().all()]


@router.post("/{trace_id}/scores")
async def add_score(
    trace_id: str, body: ScoreIn, db: AsyncSession = Depends(get_db)
):
    """Score a trace, e.g. from a feedback button."""
    exists = await db.execute(
        select(TraceSpan.id).where(TraceSpan.trace_id == trace_id).limit(1)
    )
    if exists.first() is None:
        raise HTTPException(status_code=404, detail="Trace not found")

    score = Score(score_id=uuid.uuid4().hex, trace_id=trace_id, **body.model_dump())
    db.add(score)
    await db.commit()
    await db.refresh(score)
    return _score_to_dict(score)


# --------------------------------------------------------------------------
# GET /traces
# --------------------------------------------------------------------------
@router.get("")
async def list_traces(
    db: AsyncSession = Depends(get_db),
    session_id: Optional[str] = Query(None),
    model: Optional[str] = Query(None),
    from_dt: Optional[datetime] = Query(None),
    to_dt: Optional[datetime] = Query(None),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    """Paginated list of spans with optional filters."""
    stmt = select(TraceSpan)

    if session_id:
        stmt = stmt.where(TraceSpan.session_id == session_id)
    if model:
        stmt = stmt.where(TraceSpan.model == model)
    if from_dt:
        stmt = stmt.where(TraceSpan.created_at >= to_naive_utc(from_dt))
    if to_dt:
        stmt = stmt.where(TraceSpan.created_at <= to_naive_utc(to_dt))

    # Get total count for pagination metadata
    count_stmt = select(func.count()).select_from(stmt.subquery())
    total_result = await db.execute(count_stmt)
    total = total_result.scalar_one()

    stmt = stmt.order_by(TraceSpan.created_at.desc()).limit(limit).offset(offset)
    result = await db.execute(stmt)
    spans = result.scalars().all()

    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "data": [_span_to_dict(s) for s in spans],
    }
