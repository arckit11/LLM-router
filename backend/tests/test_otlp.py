"""OpenTelemetry spans to stored events."""

import json

import pytest

from app.otlp import parse_json, to_event


def attribute(key, value):
    kinds = {str: "stringValue", int: "intValue", bool: "boolValue"}
    return {"key": key, "value": {kinds[type(value)]: str(value) if type(value) is int else value}}


def event_for(attributes, **span):
    payload = {"resourceSpans": [{
        "resource": {"attributes": [attribute("service.name", "bot")]},
        "scopeSpans": [{"spans": [{
            "traceId": "AB" * 16, "spanId": "cd" * 8, "name": "chat",
            "startTimeUnixNano": "1796119200000000000",
            "endTimeUnixNano": "1796119201500000000",
            "attributes": [attribute(k, v) for k, v in attributes.items()],
            **span,
        }]}],
    }]}
    (parsed,) = parse_json(json.dumps(payload).encode())
    return to_event(parsed)


def test_model_call():
    event = event_for({
        "gen_ai.operation.name": "chat",
        "gen_ai.request.model": "claude-sonnet-5-6",
        "gen_ai.usage.input_tokens": 1000,
        "gen_ai.usage.output_tokens": 100,
        "gen_ai.usage.cache_read.input_tokens": 400,
        "gen_ai.conversation.id": "chat-1",
        "gen_ai.system_instructions": '[{"type":"text","content":"be brief"}]',
        "gen_ai.input.messages": '[{"role":"user","parts":[{"type":"text","content":"hi"}]}]',
        "gen_ai.output.messages": '[{"role":"assistant","parts":[]}]',
    })

    assert (event["trace_id"], event["span_id"], event["parent_span_id"]) == ("ab" * 16, "cd" * 8, None)
    assert event["kind"] == "llm" and event["session_id"] == "chat-1"
    assert event["cost_usd"] == pytest.approx((600 * 2 + 400 * 0.1 + 100 * 10) / 1e6)
    assert event["latency_ms"] == 1500
    assert [m["role"] for m in json.loads(event["prompt"])] == ["system", "user"]
    assert event["tags"] == {"source": "otel", "service": "bot"}
    assert event["timestamp"].endswith("+00:00")


def test_older_attribute_names():
    event = event_for({
        "gen_ai.request.model": "gpt-4o",
        "gen_ai.usage.prompt_tokens": 10,
        "gen_ai.usage.completion_tokens": 5,
        "gen_ai.prompt.0.role": "user",
        "gen_ai.prompt.0.content": "hi",
        "gen_ai.completion": "hello",
    })

    assert (event["tokens_in"], event["tokens_out"], event["response"]) == (10, 5, "hello")
    assert json.loads(event["prompt"]) == [{"role": "user", "content": "hi"}]


@pytest.mark.parametrize("attributes", [
    {},
    {"gen_ai.operation.name": "invoke_agent", "gen_ai.request.model": "gpt-4o",
     "gen_ai.usage.input_tokens": 10},
])
def test_steps_that_group_calls_are_not_billed(attributes):
    event = event_for(attributes)

    assert (event["kind"], event["cost_usd"], event["tokens_in"]) == ("span", 0.0, 0)


def test_failure():
    event = event_for({}, status={"code": 2, "message": "boom"}, parentSpanId="ef" * 8)

    assert (event["error"], event["parent_span_id"]) == ("boom", "ef" * 8)
