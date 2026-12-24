"""Attach quality scores and user feedback to traces."""

from __future__ import annotations

import logging
import math
import uuid
from typing import Optional

from llmobs.context import active_trace_id
from llmobs.queue import enqueue_trace
from llmobs.schema import ScoreEvent

logger = logging.getLogger("llmobs.scores")


def score(
    name: str,
    value: float,
    *,
    comment: Optional[str] = None,
    trace_id: Optional[str] = None,
    span_id: Optional[str] = None,
) -> bool:
    """Record a score, e.g. ``score("helpful", 1, comment="user clicked 👍")``.

    Args:
        name: What is being scored.
        value: The score; ``True`` / ``False`` become 1 / 0.
        comment: Optional free text.
        trace_id: The trace to score.  Defaults to the current one, so this
            works inside ``with trace():`` or an observed function.
        span_id: Narrow the score to one span.

    Returns:
        ``False`` if there was nothing to attach it to, or the value was invalid.
    """
    try:
        target = trace_id or active_trace_id()
        number = float(value)
        if not target or not math.isfinite(number):
            logger.warning("Score %r ignored: needs a trace and a finite value", name)
            return False
        enqueue_trace(ScoreEvent(
            score_id=uuid.uuid4().hex, trace_id=target, span_id=span_id,
            name=name, value=number, comment=comment,
        ))
        return True
    except Exception:  # noqa: BLE001
        logger.warning("Failed to record score %r", name, exc_info=True)
        return False
