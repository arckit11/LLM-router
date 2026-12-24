"""Bring tables created by an earlier version up to date.

``create_all`` adds missing tables but never alters existing ones.  Every step
here is safe to run again on each start.
"""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

_STATEMENTS = (
    "ALTER TABLE trace_spans ADD COLUMN IF NOT EXISTS parent_span_id VARCHAR(32)",
    "ALTER TABLE trace_spans ADD COLUMN IF NOT EXISTS "
    "kind VARCHAR(16) NOT NULL DEFAULT 'llm'",
    "CREATE INDEX IF NOT EXISTS ix_trace_spans_model_created "
    "ON trace_spans (model, created_at)",
    "CREATE INDEX IF NOT EXISTS ix_trace_spans_trace_span "
    "ON trace_spans (trace_id, span_id)",
)


async def migrate(connection: AsyncConnection) -> None:
    for statement in _STATEMENTS:
        await connection.execute(text(statement))

    # Span ids grew from 8 to 16 hex characters.  Widening takes a table lock,
    # so only do it if still needed.
    width = await connection.scalar(text(
        "SELECT character_maximum_length FROM information_schema.columns "
        "WHERE table_schema = current_schema() "
        "AND table_name = 'trace_spans' AND column_name = 'span_id'"
    ))
    if width is not None and width < 32:
        await connection.execute(
            text("ALTER TABLE trace_spans ALTER COLUMN span_id TYPE VARCHAR(32)")
        )
