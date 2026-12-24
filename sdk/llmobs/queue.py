"""Non-blocking Redis Streams writer for trace events.

Design principles:
  * **Non-blocking** — events go onto an in-memory queue that one background
    thread drains, so the caller's hot path never waits on Redis.
  * **Flushed on exit** — the process waits (for a bounded time) for queued
    events to be written before it exits, so short scripts keep their traces.
  * **Silent failure** — all Redis and serialisation errors are swallowed so
    that observability tooling can never crash the user's application.  The
    first lost event is logged as a warning.
  * **Lazy connection** — the Redis connection is created on first use
    and reused as a module-level singleton.

Configuration is read from environment variables:

* ``LLMOBS_REDIS_HOST`` (default ``localhost``)
* ``LLMOBS_REDIS_PORT`` (default ``6389``, as published by docker-compose)
* ``LLMOBS_REDIS_DB``   (default ``0``)
* ``LLMOBS_REDIS_PASSWORD`` (default ``None``)
* ``LLMOBS_FLUSH_TIMEOUT`` (default ``5`` seconds, the longest exit is delayed)

The target Redis stream is ``llmobs:traces`` with a capped length of 50 000
entries to prevent unbounded memory growth.
"""

from __future__ import annotations

import atexit
import logging
import os
import queue
import threading
import time
from multiprocessing import util as mp_util
from typing import TYPE_CHECKING, Optional

# Imported here, not on first use: the first write may happen while the
# interpreter is shutting down, when ``redis`` can no longer be imported.
import redis

if TYPE_CHECKING:
    from llmobs.schema import TraceEvent

logger = logging.getLogger("llmobs.queue")

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

STREAM_KEY: str = "llmobs:traces"
STREAM_MAXLEN: int = 50_000
QUEUE_MAXSIZE: int = 10_000

# ---------------------------------------------------------------------------
# Lazy singleton Redis connection
# ---------------------------------------------------------------------------

_redis_client: Optional["redis.Redis"] = None
_client_lock = threading.Lock()


def _get_redis_client() -> "redis.Redis":
    """Return (and lazily create) the module-level Redis client."""
    global _redis_client  # noqa: PLW0603

    if _redis_client is not None:
        return _redis_client

    with _client_lock:
        # Double-checked locking
        if _redis_client is not None:
            return _redis_client

        _redis_client = redis.Redis(
            host=os.getenv("LLMOBS_REDIS_HOST", "localhost"),
            port=int(os.getenv("LLMOBS_REDIS_PORT", "6389")),
            db=int(os.getenv("LLMOBS_REDIS_DB", "0")),
            password=os.getenv("LLMOBS_REDIS_PASSWORD") or None,
            decode_responses=True,
            socket_connect_timeout=5,
            socket_timeout=5,
        )
        return _redis_client


# ---------------------------------------------------------------------------
# Background writer
# ---------------------------------------------------------------------------

_events: "queue.Queue[TraceEvent]" = queue.Queue(maxsize=QUEUE_MAXSIZE)
_worker: Optional[threading.Thread] = None
_worker_pid: Optional[int] = None
_worker_lock = threading.Lock()
_warned = False


def _warn_once(message: str, **kwargs: object) -> None:
    """Log the first delivery problem loudly and later ones quietly."""
    global _warned  # noqa: PLW0603
    level = logging.DEBUG if _warned else logging.WARNING
    _warned = True
    logger.log(level, message, **kwargs)


def _write_event(event: "TraceEvent") -> None:
    """Serialise and XADD the event — called on the background thread."""
    try:
        client = _get_redis_client()
        payload = {"data": event.model_dump_json()}
        client.xadd(STREAM_KEY, payload, maxlen=STREAM_MAXLEN, approximate=True)
    except Exception:  # noqa: BLE001
        _warn_once("Failed to write trace event to Redis", exc_info=True)


def _drain(events: "queue.Queue[TraceEvent]") -> None:
    while True:
        event = events.get()
        try:
            _write_event(event)
        finally:
            events.task_done()


def _ensure_worker() -> None:
    """Start the writer thread, again if needed in a forked child."""
    global _events, _worker, _worker_pid  # noqa: PLW0603

    pid = os.getpid()
    if _worker_pid == pid and _worker is not None and _worker.is_alive():
        return

    with _worker_lock:
        if _worker_pid == pid and _worker is not None and _worker.is_alive():
            return
        if _worker_pid != pid:
            if _worker_pid is not None:
                # Forked: the parent still owns whatever it had queued.
                _events = queue.Queue(maxsize=QUEUE_MAXSIZE)
            # multiprocessing children exit without running atexit handlers.
            mp_util.Finalize(None, flush, exitpriority=0)
        _worker = threading.Thread(
            target=_drain, args=(_events,), name="llmobs-writer", daemon=True
        )
        _worker.start()
        _worker_pid = pid


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def enqueue_trace(event: "TraceEvent") -> None:
    """Enqueue a :class:`~llmobs.schema.TraceEvent` for async delivery.

    The event is written to the ``llmobs:traces`` Redis stream by a background
    thread so that the caller is never blocked.

    Args:
        event: The trace event to enqueue.

    Note:
        All exceptions (connection errors, serialisation errors, etc.) are
        caught and logged, never raised.
    """
    try:
        _ensure_worker()
        _events.put_nowait(event)
    except queue.Full:
        _warn_once("Trace queue is full; dropping events")
    except Exception:  # noqa: BLE001
        _warn_once("Failed to queue trace event", exc_info=True)


def flush(timeout: Optional[float] = None) -> bool:
    """Wait until queued events have been written (or have failed).

    This runs automatically when the process exits.  Call it yourself where
    the process may be frozen or killed instead, e.g. at the end of a
    serverless handler.

    Args:
        timeout: Longest time to wait in seconds.  Defaults to
            ``LLMOBS_FLUSH_TIMEOUT`` or 5.

    Returns:
        ``False`` if events were still pending when the time ran out.
    """
    if _worker_pid != os.getpid():
        return True  # nothing was queued in this process

    if timeout is None:
        try:
            timeout = float(os.getenv("LLMOBS_FLUSH_TIMEOUT", "5"))
        except ValueError:
            timeout = 5.0

    events = _events
    deadline = time.monotonic() + timeout
    with events.all_tasks_done:
        while events.unfinished_tasks:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                logger.warning(
                    "Gave up after %.1fs with %d trace event(s) unsent",
                    timeout,
                    events.unfinished_tasks,
                )
                return False
            events.all_tasks_done.wait(remaining)
    return True


atexit.register(flush)
