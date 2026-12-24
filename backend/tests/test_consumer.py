"""Turning stream entries into rows, and deciding what is worth retrying."""

import json
from datetime import datetime

import pytest
from sqlalchemy import exc

from app.consumer import _build_span, _is_bad_data


def entry(**data):
    return {b"data": json.dumps({"latency_ms": 1, **data}).encode()}


@pytest.mark.parametrize(
    "sent",
    ["2026-12-01T10:00:00Z", "2026-12-01T10:00:00+00:00", "2026-12-01T15:30:00+05:30"],
)
def test_created_at_is_the_event_time_in_utc(sent):
    assert _build_span(entry(timestamp=sent)).created_at == datetime(2026, 12, 1, 10)


@pytest.mark.parametrize("sent", [None, "yesterday", 5])
def test_unusable_timestamp_is_left_to_the_database(sent):
    assert _build_span(entry(timestamp=sent)).created_at is None


def test_values_postgres_would_reject_are_trimmed():
    span = _build_span(entry(name="x" * 300, session_id="s" * 300, prompt="a\x00b"))

    assert (len(span.name), len(span.session_id), span.prompt) == (200, 100, "ab")


def test_unparseable_payload_is_bad_data():
    with pytest.raises(ValueError) as raised:
        _build_span({b"data": b"not json"})

    assert _is_bad_data(raised.value)


def database_error(sqlstate):
    original = Exception("boom")
    original.sqlstate = sqlstate
    return exc.DBAPIError("INSERT", {}, original)


def test_only_data_errors_are_given_up_on():
    assert _is_bad_data(database_error("22003"))  # number out of range
    assert not _is_bad_data(database_error("08006"))  # connection failure
    assert not _is_bad_data(database_error("53100"))  # disk full
    assert not _is_bad_data(OSError("connection refused"))
    assert not _is_bad_data(TimeoutError())
