"""Redis Streams consumer for ingesting trace spans.

Reads serialized span data from the ``llmobs:traces`` Redis stream, inserts
it into PostgreSQL and runs the alert engine on each new span.

A message is acknowledged only once its span is stored:

* A span that PostgreSQL rejects as bad data is moved to the dead-letter
  stream ``llmobs:traces:dead``; the rest of its batch is stored as usual.
* If storing fails for any other reason (database down, lost connection),
  the message stays pending and is claimed again later, also after a restart.
"""

import asyncio
import json
import logging
import math
import os
import time
import uuid
from datetime import datetime, timedelta, timezone

import redis.asyncio as aioredis
from sqlalchemy import exc, select
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, AsyncSession

from app.alerting import check_alerts
from app.db.models import Score, TraceSpan
from app.notify import notify

logger = logging.getLogger(__name__)

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6389/0")
REDIS_PASSWORD = os.getenv("REDIS_PASSWORD") or None
STREAM_KEY = os.getenv("REDIS_STREAM_KEY", "llmobs:traces")
DEAD_LETTER_KEY = f"{STREAM_KEY}:dead"
DEAD_LETTER_MAXLEN = 10_000
GROUP_NAME = "backend-workers"
CONSUMER_NAME = os.getenv("HOSTNAME", "consumer-1")
BATCH_SIZE = 100
BLOCK_MS = 1000  # 1-second block
RECLAIM_INTERVAL_S = 10  # how often to look for unstored messages
RECLAIM_IDLE_MS = 30_000  # how long a message must be pending before a retry
MAX_RETRY_FAILURES = 10  # consecutive; then assume the database is down

# SQLSTATE classes meaning "this row can never be stored": data exception,
# integrity violation, program limit exceeded.
_BAD_DATA_SQLSTATES = ("22", "23", "54")


def _parse_span_data(raw: dict[bytes | str, bytes | str]) -> dict:
    """Extract and deserialise the span payload from a stream entry.

    The producer is expected to place a JSON blob under the ``data`` key.
    If ``data`` is missing, the raw dict values are decoded and used directly.
    """
    decoded = {
        (k.decode() if isinstance(k, bytes) else k): (
            v.decode() if isinstance(v, bytes) else v
        )
        for k, v in raw.items()
    }

    if "data" in decoded:
        return json.loads(decoded["data"])
    return decoded


def _parse_timestamp(value: object) -> datetime | None:
    """Convert the event's ISO timestamp to naive UTC, as ``created_at`` is."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def _fit(column: str, value: object, model: type = TraceSpan) -> str | None:
    """Make *value* storable in the named text column of *model*.

    PostgreSQL rejects NUL characters and over-long ``VARCHAR`` values, and a
    trimmed span is more useful than a missing one.
    """
    if value is None:
        return None
    text = str(value).replace("\x00", "")
    limit = getattr(model.__table__.columns[column].type, "length", None)
    if limit is not None and len(text) > limit:
        logger.warning("Truncating %s from %d to %d characters", column, len(text), limit)
        text = text[:limit]
    return text


def _build_row(fields: dict[bytes | str, bytes | str]) -> TraceSpan | Score:
    """Turn one stream entry into an unsaved row."""
    data = _parse_span_data(fields)
    if data.get("type") == "score":
        return _build_score(data)
    return _span_from(data)


def _build_score(data: dict) -> Score:
    value = float(data["value"])
    if not math.isfinite(value):
        raise ValueError("score value must be finite")
    score = Score(
        score_id=_fit("score_id", data.get("score_id") or uuid.uuid4().hex, Score),
        trace_id=_fit("trace_id", data["trace_id"], Score),
        span_id=_fit("span_id", data.get("span_id"), Score),
        name=_fit("name", data["name"], Score),
        value=value,
        comment=_fit("comment", data.get("comment"), Score),
    )
    created_at = _parse_timestamp(data.get("timestamp"))
    if created_at is not None:
        score.created_at = created_at
    return score


def _build_span(fields: dict[bytes | str, bytes | str]) -> TraceSpan:
    """Turn one stream entry into an unsaved ``TraceSpan``."""
    return _span_from(_parse_span_data(fields))


def _span_from(data: dict) -> TraceSpan:
    span = TraceSpan(
        span_id=_fit("span_id", data.get("span_id", "")),
        parent_span_id=_fit("parent_span_id", data.get("parent_span_id")),
        kind="span" if data.get("kind") == "span" else "llm",
        trace_id=_fit("trace_id", data.get("trace_id", "")),
        session_id=_fit("session_id", data.get("session_id")),
        name=_fit("name", data.get("name", "unknown")),
        model=_fit("model", data.get("model", "unknown")),
        prompt=_fit("prompt", data.get("prompt", "")),
        response=_fit("response", data.get("response", "")),
        tokens_in=int(data.get("tokens_in", 0)),
        tokens_out=int(data.get("tokens_out", 0)),
        cost_usd=float(data.get("cost_usd", 0.0)),
        latency_ms=int(data.get("latency_ms", 0)),
        error=_fit("error", data.get("error")),
        tags=data.get("tags", {}),
    )
    # When the call happened, not when it reached the database.  Left unset
    # (server default) if the producer sent no usable timestamp.
    created_at = _parse_timestamp(data.get("timestamp"))
    if created_at is not None:
        span.created_at = created_at
    return span


def _is_bad_data(error: Exception) -> bool:
    """Whether retrying this message is pointless."""
    if isinstance(error, exc.DBAPIError):
        if isinstance(error, (exc.DataError, exc.IntegrityError)):
            return True
        sqlstate = getattr(error.orig, "sqlstate", None) or ""
        return sqlstate.startswith(_BAD_DATA_SQLSTATES)
    # Raised while parsing the payload or binding its values.
    return isinstance(
        error,
        (ValueError, TypeError, AttributeError, OverflowError, exc.StatementError),
    )


async def _dead_letter(
    r: aioredis.Redis, msg_id: bytes, fields: dict, error: Exception
) -> None:
    """Park an unstorable message where it can still be inspected."""
    logger.error("Moving message %s to %s: %s", msg_id, DEAD_LETTER_KEY, error)
    await r.xadd(
        DEAD_LETTER_KEY,
        {**fields, "source_id": msg_id, "reason": str(error)[:500]},
        maxlen=DEAD_LETTER_MAXLEN,
        approximate=True,
    )


def redis_client() -> aioredis.Redis:
    """A client for the stream's Redis, configured from the environment."""
    # Passed separately so a password needn't be URL-encoded into REDIS_URL.
    options = {"password": REDIS_PASSWORD} if REDIS_PASSWORD else {}
    return aioredis.from_url(REDIS_URL, decode_responses=False, **options)


async def _store(
    r: aioredis.Redis,
    session_factory: async_sessionmaker,
    entries: list,
    *,
    redelivered: bool = False,
) -> None:
    """Insert *entries* in one transaction, then acknowledge them.

    Each span has its own savepoint, so a rejected one does not undo the rest.
    """
    done: list[bytes] = []
    stored: list[TraceSpan] = []

    async with session_factory() as db:
        for msg_id, fields in entries:
            if not fields:  # trimmed from the stream while still pending
                done.append(msg_id)
                continue
            try:
                row = _build_row(fields)
                # A crash between commit and ACK redelivers a stored row.
                if redelivered and await _already_stored(db, row):
                    done.append(msg_id)
                    continue
                async with db.begin_nested():
                    db.add(row)
            except Exception as error:
                if not _is_bad_data(error):
                    raise  # nothing is acknowledged; retried later
                await _dead_letter(r, msg_id, fields, error)
            else:
                if isinstance(row, TraceSpan):
                    stored.append(row)
            done.append(msg_id)

        await db.commit()

    if done:
        await r.xack(STREAM_KEY, GROUP_NAME, *done)
        logger.debug("ACKed %d messages", len(done))

    # Alerts run after the spans are safe, so a failing rule can't lose them.
    messages: list[str] = []
    for span in stored:
        try:
            async with session_factory() as db:
                alerts = await check_alerts(db, span)
        except Exception:
            logger.exception("Alert check failed for span %s", span.span_id)
            continue
        if _is_recent(span):  # don't page anyone about imported history
            messages.extend(alert.message for alert in alerts)
    notify(messages)


def _is_recent(span: TraceSpan) -> bool:
    created_at = span.__dict__.get("created_at")  # unset means "just now"
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    return created_at is None or now - created_at < timedelta(hours=1)


async def _already_stored(db: AsyncSession, row: TraceSpan | Score) -> bool:
    if isinstance(row, Score):
        query = select(Score.id).where(Score.score_id == row.score_id)
    else:
        query = select(TraceSpan.id).where(
            TraceSpan.span_id == row.span_id, TraceSpan.trace_id == row.trace_id
        )
    result = await db.execute(query.limit(1))
    return result.first() is not None


async def _retry_pending(r: aioredis.Redis, session_factory: async_sessionmaker) -> None:
    """Claim messages that were delivered but never stored, and store them.

    They may belong to an earlier run of this service under another consumer
    name.  Each gets its own transaction so none can hold back the others.
    """
    cursor = "0-0"
    failures = 0
    while True:
        reply = await r.xautoclaim(
            STREAM_KEY,
            GROUP_NAME,
            CONSUMER_NAME,
            min_idle_time=RECLAIM_IDLE_MS,
            start_id=cursor,
            count=BATCH_SIZE,
        )
        cursor, entries = reply[0], reply[1]
        for entry in entries:
            try:
                await _store(r, session_factory, [entry], redelivered=True)
            except Exception:
                logger.exception("Still cannot store message %s", entry[0])
                failures += 1
                if failures >= MAX_RETRY_FAILURES:
                    return
            else:
                failures = 0
        if cursor in (b"0-0", "0-0"):
            return


async def _ensure_consumer_group(r: aioredis.Redis) -> None:
    """Create the consumer group if it doesn't already exist."""
    try:
        await r.xgroup_create(STREAM_KEY, GROUP_NAME, id="0", mkstream=True)
        logger.info("Created consumer group '%s' on stream '%s'", GROUP_NAME, STREAM_KEY)
    except aioredis.ResponseError as exc:
        if "BUSYGROUP" in str(exc):
            logger.debug("Consumer group '%s' already exists.", GROUP_NAME)
        else:
            raise


async def consume_forever(engine: AsyncEngine) -> None:
    """Run the main consumer loop.

    Connects to Redis, ensures the consumer group exists, and continuously
    reads batches of messages, retrying unstored ones every few seconds.
    """
    session_factory = async_sessionmaker(
        engine, class_=AsyncSession, expire_on_commit=False
    )

    r = redis_client()
    group_ready = False
    next_reclaim = 0.0

    logger.info(
        "Consumer '%s' started — reading from '%s' (group '%s')",
        CONSUMER_NAME,
        STREAM_KEY,
        GROUP_NAME,
    )

    while True:
        try:
            # Inside the loop: Redis may not be up yet, or may lose its data.
            if not group_ready:
                await _ensure_consumer_group(r)
                group_ready = True

            if time.monotonic() >= next_reclaim:
                next_reclaim = time.monotonic() + RECLAIM_INTERVAL_S
                await _retry_pending(r, session_factory)

            messages = await r.xreadgroup(
                GROUP_NAME,
                CONSUMER_NAME,
                {STREAM_KEY: ">"},
                count=BATCH_SIZE,
                block=BLOCK_MS,
            )

            for _stream, entries in messages or []:
                await _store(r, session_factory, entries)

        except asyncio.CancelledError:
            logger.info("Consumer shutting down.")
            break
        except Exception:
            logger.exception("Consumer error — retrying in 5s")
            group_ready = False
            await asyncio.sleep(5)

    await r.aclose()
