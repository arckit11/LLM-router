"""Trace context management for the LLM observability SDK.

Provides lightweight context propagation so that multiple observed calls
within the same logical operation share a single ``trace_id`` and know which
call they were made from.

Usage::

    from llmobs.context import trace

    with trace(name="my-pipeline", session_id="user-123"):
        # All @observe calls inside this block share the same trace_id
        result = my_llm_call(...)
"""

from __future__ import annotations

import uuid
from contextlib import contextmanager
from contextvars import ContextVar, Token
from typing import Iterator, Optional, Set, Tuple


# ---------------------------------------------------------------------------
# Context variables
# ---------------------------------------------------------------------------

_current_trace_id: ContextVar[Optional[str]] = ContextVar(
    "llmobs_trace_id", default=None
)
_current_session_id: ContextVar[Optional[str]] = ContextVar(
    "llmobs_session_id", default=None
)
_current_span: ContextVar[Optional["Span"]] = ContextVar(
    "llmobs_span", default=None
)


class Span:
    """One call in progress: its identity and what happened beneath it."""

    def __init__(
        self,
        trace_id: str,
        session_id: Optional[str],
        parent: Optional["Span"],
    ) -> None:
        self.span_id = new_span_id()
        self.trace_id = trace_id
        self.session_id = session_id
        self.parent = parent
        self.has_children = False
        # (model, tokens_in, tokens_out) already billed by calls inside this one
        self.child_usage: Set[Tuple[str, int, int]] = set()

    @property
    def parent_id(self) -> Optional[str]:
        return self.parent.span_id if self.parent else None

    @contextmanager
    def activate(self) -> Iterator["Span"]:
        """Make this the current span, so calls made inside become children."""
        tokens = (
            (_current_trace_id, _current_trace_id.set(self.trace_id)),
            (_current_session_id, _current_session_id.set(self.session_id)),
            (_current_span, _current_span.set(self)),
        )
        try:
            yield self
        finally:
            for variable, token in reversed(tokens):
                variable.reset(token)


def start_span(session_id: Optional[str] = None) -> Span:
    """Create a child of the current span (or a root), without activating it."""
    parent = _current_span.get()
    if parent is not None:
        parent.has_children = True
    return Span(
        trace_id=get_current_trace_id(),
        session_id=session_id or _current_session_id.get(),
        parent=parent,
    )


# ---------------------------------------------------------------------------
# Public helpers
# ---------------------------------------------------------------------------


def new_span_id() -> str:
    """Generate a unique span identifier (16 hex chars, as OpenTelemetry uses)."""
    return uuid.uuid4().hex[:16]


def get_current_trace_id() -> str:
    """Return the current trace ID.

    Outside a :class:`trace` block or an observed call there is no current
    trace, and each use gets a fresh ID, so unrelated calls are never grouped.
    """
    return _current_trace_id.get() or uuid.uuid4().hex


def get_current_session_id() -> Optional[str]:
    """Return the current session ID, or ``None`` if unset."""
    return _current_session_id.get()


def active_trace_id() -> Optional[str]:
    """Return the trace ID in effect, or ``None`` outside any trace."""
    return _current_trace_id.get()


# ---------------------------------------------------------------------------
# Context manager
# ---------------------------------------------------------------------------


class trace:
    """Context manager that establishes a shared trace scope.

    All ``@observe``-decorated calls executed inside a ``trace`` block will
    inherit the same ``trace_id``, making it easy to correlate related spans.

    Args:
        name: A human-readable label for the trace (informational only).
        session_id: Optional session identifier propagated to child spans.
        trace_id: Explicit trace ID.  If ``None`` a new UUID is generated.

    Example::

        with trace(name="rag-pipeline", session_id="sess_abc"):
            embedding = embed(query)
            answer    = generate(embedding)
    """

    def __init__(
        self,
        *,
        name: str = "trace",
        session_id: Optional[str] = None,
        trace_id: Optional[str] = None,
    ) -> None:
        self.name = name
        self.trace_id = trace_id or uuid.uuid4().hex
        self.session_id = session_id
        self._tokens: list[Tuple[ContextVar, Token]] = []

    # Sync context manager ------------------------------------------------

    def __enter__(self) -> "trace":
        self._tokens = [
            (_current_trace_id, _current_trace_id.set(self.trace_id)),
            # Spans in a new trace are roots, even inside an observed call.
            (_current_span, _current_span.set(None)),
        ]
        if self.session_id is not None:
            self._tokens.append(
                (_current_session_id, _current_session_id.set(self.session_id))
            )
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:  # noqa: ANN001
        for variable, token in reversed(self._tokens):
            variable.reset(token)
        self._tokens = []

    # Async context manager ------------------------------------------------

    async def __aenter__(self) -> "trace":
        return self.__enter__()

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:  # noqa: ANN001
        self.__exit__(exc_type, exc_val, exc_tb)
