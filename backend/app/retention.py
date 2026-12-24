"""Delete old data.

Off unless ``LLMOBS_RETENTION_DAYS`` is a positive number, so that upgrading
never removes anything by surprise.
"""

import asyncio
import logging
import os
from datetime import timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import CostAlert, Score, TraceSpan
from app.timeutil import utcnow

logger = logging.getLogger(__name__)

INTERVAL_S = 3600
BATCH_SIZE = 5000  # keeps each transaction short


def retention_days() -> int:
    """A value that isn't a number stops startup instead of keeping data forever."""
    return max(int(os.getenv("LLMOBS_RETENTION_DAYS") or 0), 0)


async def delete_older_than(session_factory: async_sessionmaker, days: int) -> int:
    """Delete spans, scores and resolved alerts older than *days*.

    Returns the number of spans deleted.
    """
    cutoff = utcnow() - timedelta(days=days)
    deleted = 0
    while True:
        async with session_factory() as db:
            old = select(TraceSpan.id).where(TraceSpan.created_at < cutoff).limit(BATCH_SIZE)
            result = await db.execute(delete(TraceSpan).where(TraceSpan.id.in_(old)))
            await db.commit()
        deleted += result.rowcount
        if result.rowcount < BATCH_SIZE:
            break

    async with session_factory() as db:
        await db.execute(delete(Score).where(Score.created_at < cutoff))
        await db.execute(
            delete(CostAlert).where(
                CostAlert.resolved.is_(True), CostAlert.fired_at < cutoff
            )
        )
        await db.commit()
    return deleted


async def enforce_forever(session_factory: async_sessionmaker, days: int) -> None:
    while True:
        try:
            deleted = await delete_older_than(session_factory, days)
            if deleted:
                logger.info("Retention: deleted %d spans older than %d days", deleted, days)
        except Exception:
            logger.exception("Retention run failed")
        await asyncio.sleep(INTERVAL_S)
