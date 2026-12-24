"""Turn OpenTelemetry spans (OTLP) into the events the consumer stores.

Follows the GenAI semantic conventions (``gen_ai.*``), including the older
attribute names many instrumentations still send.
"""

import json
from datetime import datetime, timezone
from typing import Any, Optional

from llmobs.cost import calculate_cost

# Operations that wrap model calls; billing them too would count tokens twice.
_GROUPING_OPERATIONS = {
    "invoke_agent", "create_agent", "execute_tool", "invoke_workflow", "retrieval",
}
_STATUS_ERROR = 2


# ---------------------------------------------------------------------------
# Wire formats -> one plain span dict
# ---------------------------------------------------------------------------


def _proto_value(value: Any) -> Any:
    which = value.WhichOneof("value")
    if which is None:
        return None
    if which == "array_value":
        return [_proto_value(item) for item in value.array_value.values]
    if which == "kvlist_value":
        return _proto_attributes(value.kvlist_value.values)
    if which == "bytes_value":
        return value.bytes_value.hex()
    return getattr(value, which)


def _proto_attributes(pairs: Any) -> dict:
    return {pair.key: _proto_value(pair.value) for pair in pairs}


def parse_protobuf(body: bytes) -> list[dict]:
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
        ExportTraceServiceRequest,
    )

    request = ExportTraceServiceRequest.FromString(body)
    spans = []
    for resource_spans in request.resource_spans:
        resource = _proto_attributes(resource_spans.resource.attributes)
        for scope_spans in resource_spans.scope_spans:
            for span in scope_spans.spans:
                spans.append({
                    "trace_id": span.trace_id.hex(),
                    "span_id": span.span_id.hex(),
                    "parent_id": span.parent_span_id.hex() or None,
                    "name": span.name,
                    "start": span.start_time_unix_nano,
                    "end": span.end_time_unix_nano,
                    "attributes": {**resource, **_proto_attributes(span.attributes)},
                    "events": [
                        {"name": e.name, "attributes": _proto_attributes(e.attributes)}
                        for e in span.events
                    ],
                    "status_code": span.status.code,
                    "status_message": span.status.message,
                })
    return spans


def _json_value(value: dict) -> Any:
    if "arrayValue" in value:
        return [_json_value(v) for v in value["arrayValue"].get("values", [])]
    if "kvlistValue" in value:
        return _json_attributes(value["kvlistValue"].get("values", []))
    if "intValue" in value:  # 64-bit integers arrive as strings
        return int(value["intValue"])
    for key in ("stringValue", "boolValue", "doubleValue", "bytesValue"):
        if key in value:
            return value[key]
    return None


def _json_attributes(pairs: list) -> dict:
    return {pair["key"]: _json_value(pair.get("value", {})) for pair in pairs}


def parse_json(body: bytes) -> list[dict]:
    """OTLP/JSON: like protobuf's JSON mapping, except that ids are hex."""
    spans = []
    for resource_spans in json.loads(body).get("resourceSpans", []):
        resource = _json_attributes(
            resource_spans.get("resource", {}).get("attributes", [])
        )
        for scope_spans in resource_spans.get("scopeSpans", []):
            for span in scope_spans.get("spans", []):
                status = span.get("status", {})
                code = status.get("code", 0)
                spans.append({
                    "trace_id": str(span["traceId"]).lower(),
                    "span_id": str(span["spanId"]).lower(),
                    "parent_id": str(span.get("parentSpanId") or "").lower() or None,
                    "name": span.get("name", "unknown"),
                    "start": int(span.get("startTimeUnixNano", 0)),
                    "end": int(span.get("endTimeUnixNano", 0)),
                    "attributes": {
                        **resource, **_json_attributes(span.get("attributes", [])),
                    },
                    "events": [
                        {
                            "name": e.get("name", ""),
                            "attributes": _json_attributes(e.get("attributes", [])),
                        }
                        for e in span.get("events", [])
                    ],
                    "status_code": _STATUS_ERROR
                    if code in (_STATUS_ERROR, "STATUS_CODE_ERROR") else 0,
                    "status_message": status.get("message", ""),
                })
    return spans


# ---------------------------------------------------------------------------
# Span dict -> event
# ---------------------------------------------------------------------------


def _decoded(value: Any) -> Any:
    """Structured attributes are often sent as JSON strings."""
    if isinstance(value, str) and value[:1] in ("[", "{"):
        try:
            return json.loads(value)
        except ValueError:
            pass
    return value


def _text(value: Any) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else json.dumps(value, default=str)


def _indexed(attributes: dict, prefix: str) -> list[dict]:
    """Rebuild ``gen_ai.prompt.0.role``-style flattened messages."""
    messages: dict[int, dict] = {}
    for key, value in attributes.items():
        if key.startswith(prefix):
            index, _, field = key[len(prefix):].partition(".")
            if index.isdigit() and field:
                messages.setdefault(int(index), {})[field] = value
    return [messages[index] for index in sorted(messages)]


def _event_messages(events: list, names: tuple) -> list:
    return [
        {"event": e["name"], **e["attributes"]}
        for e in events if e["name"] in names
    ]


def _prompt(attributes: dict, events: list) -> str:
    messages = _decoded(attributes.get("gen_ai.input.messages"))
    system = _decoded(attributes.get("gen_ai.system_instructions"))
    if messages or system:
        if system:
            first = {"role": "system", "parts": system}
            messages = [first, *(messages if isinstance(messages, list) else [])]
        return _text(messages)
    return _text(
        attributes.get("gen_ai.prompt")
        or _indexed(attributes, "gen_ai.prompt.")
        or _event_messages(events, (
            "gen_ai.system.message", "gen_ai.user.message",
            "gen_ai.assistant.message", "gen_ai.content.prompt",
        ))
        or None
    )


def _response(attributes: dict, events: list) -> str:
    return _text(
        _decoded(attributes.get("gen_ai.output.messages"))
        or attributes.get("gen_ai.completion")
        or _indexed(attributes, "gen_ai.completion.")
        or _event_messages(events, ("gen_ai.choice", "gen_ai.content.completion"))
        or None
    )


def _count(attributes: dict, *names: str) -> int:
    for name in names:
        value = attributes.get(name)
        if value is not None:
            try:
                return max(int(value), 0)
            except (TypeError, ValueError):
                pass
    return 0


def _error(span: dict) -> Optional[str]:
    if span["status_code"] != _STATUS_ERROR:
        return None
    for event in span["events"]:
        if event["name"] == "exception":
            attributes = event["attributes"]
            return (f"{attributes.get('exception.type', 'Error')}: "
                    f"{attributes.get('exception.message', '')}")
    return (span["status_message"]
            or str(span["attributes"].get("error.type") or "Error"))


def to_event(span: dict) -> dict:
    """Map one OTLP span onto the event format the SDK sends."""
    attributes = span["attributes"]
    model = str(
        attributes.get("gen_ai.response.model")
        or attributes.get("gen_ai.request.model") or ""
    )
    tokens_in = _count(
        attributes, "gen_ai.usage.input_tokens", "gen_ai.usage.prompt_tokens"
    )
    tokens_out = _count(
        attributes, "gen_ai.usage.output_tokens", "gen_ai.usage.completion_tokens"
    )
    cached = _count(attributes, "gen_ai.usage.cache_read.input_tokens")
    written = _count(attributes, "gen_ai.usage.cache_creation.input_tokens")

    is_llm = (
        attributes.get("gen_ai.operation.name") not in _GROUPING_OPERATIONS
        and bool(model or tokens_in or tokens_out)
    )
    ended = (
        datetime.fromtimestamp(span["end"] / 1e9, tz=timezone.utc)
        if span["end"] else None
    )
    session = (attributes.get("session.id")
               or attributes.get("gen_ai.conversation.id"))

    return {
        "trace_id": span["trace_id"],
        "span_id": span["span_id"],
        "parent_span_id": span["parent_id"],
        "kind": "llm" if is_llm else "span",
        "name": span["name"],
        "session_id": str(session) if session else None,
        "model": model if is_llm else "",
        "prompt": _prompt(attributes, span["events"]),
        "response": _response(attributes, span["events"]),
        "tokens_in": tokens_in if is_llm else 0,
        "tokens_out": tokens_out if is_llm else 0,
        "cost_usd": calculate_cost(
            model, tokens_in, tokens_out, cached, written,
            on=ended.date() if ended else None,
        ) if is_llm else 0.0,
        "latency_ms": max(span["end"] - span["start"], 0) // 1_000_000,
        "error": _error(span),
        "tags": {
            "source": "otel",
            "service": str(attributes.get("service.name") or ""),
        },
        "timestamp": ended.isoformat() if ended else None,
    }
