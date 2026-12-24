import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llmobs import decorator, scores


@pytest.fixture
def events(monkeypatch):
    """Capture events instead of sending them to Redis."""
    captured = []
    monkeypatch.setattr(decorator, "enqueue_trace", captured.append)
    monkeypatch.setattr(scores, "enqueue_trace", captured.append)
    return captured
