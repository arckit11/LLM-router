"""The ``@observe`` decorator for automatic LLM call instrumentation.

Wrap any function that calls an LLM API to automatically capture:
  * Latency (via ``time.perf_counter``)
  * Token usage & estimated cost
  * Model name, prompt, and response text
  * Errors (recorded and then re-raised)

The decorator transparently handles both **sync** and **async** functions.

Usage::

    from llmobs import observe

    @observe(name="chat", tags={"team": "search"})
    def ask(question: str):
        return openai.chat.completions.create(
            model="gpt-4o",
            messages=[{"role": "user", "content": question}],
        )
"""

from __future__ import annotations

import dataclasses
import functools
import inspect
import json
import logging
import re
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from llmobs.context import Span, start_span
from llmobs.cost import calculate_cost
from llmobs.queue import enqueue_trace
from llmobs.schema import TraceEvent

logger = logging.getLogger("llmobs.decorator")

# Merged into every event; set through ``ObsClient(default_tags=...)``.
DEFAULT_TAGS: Dict[str, Any] = {}


# ---------------------------------------------------------------------------
# Response extraction helpers
# ---------------------------------------------------------------------------


def _int(value: Any) -> int:
    try:
        return max(int(value or 0), 0)
    except (TypeError, ValueError):
        return 0


def _get(obj: Any, *path: str) -> Any:
    """Follow attributes (or dict keys), returning ``None`` if any is missing."""
    for name in path:
        if obj is None:
            return None
        obj = obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)
    return obj


def _extract_openai(result: Any) -> Dict[str, Any]:
    """Extract fields from an OpenAI chat-completion response."""
    info: Dict[str, Any] = {
        "model": _get(result, "model") or "",
        "tokens_in": _int(_get(result, "usage", "prompt_tokens")),
        "tokens_out": _int(_get(result, "usage", "completion_tokens")),
        "cached_tokens": _int(
            _get(result, "usage", "prompt_tokens_details", "cached_tokens")
        ),
    }
    try:
        message = result.choices[0].message
        if message.content:
            info["response"] = message.content
        elif getattr(message, "tool_calls", None):
            info["response"] = json.dumps(_to_jsonable(message.tool_calls))
    except Exception:  # noqa: BLE001
        pass
    return info


def _extract_openai_responses(result: Any) -> Dict[str, Any]:
    """Extract fields from an OpenAI Responses API object."""
    return {
        "model": _get(result, "model") or "",
        "tokens_in": _int(_get(result, "usage", "input_tokens")),
        "tokens_out": _int(_get(result, "usage", "output_tokens")),
        "cached_tokens": _int(
            _get(result, "usage", "input_tokens_details", "cached_tokens")
        ),
        "response": _get(result, "output_text") or "",
    }


def anthropic_usage(usage: Any) -> Dict[str, int]:
    """Anthropic reports cached input separately; ``tokens_in`` includes it."""
    cached = _int(_get(usage, "cache_read_input_tokens"))
    written = _int(_get(usage, "cache_creation_input_tokens"))
    return {
        "tokens_in": _int(_get(usage, "input_tokens")) + cached + written,
        "tokens_out": _int(_get(usage, "output_tokens")),
        "cached_tokens": cached,
        "cache_write_tokens": written,
    }


def _extract_anthropic(result: Any) -> Dict[str, Any]:
    """Extract fields from an Anthropic message."""
    info: Dict[str, Any] = {
        "model": _get(result, "model") or "",
        **anthropic_usage(_get(result, "usage")),
    }
    # The first block may be thinking or a tool call, so look at all of them.
    texts, tools = [], []
    for block in result.content:
        text = _get(block, "text")
        if isinstance(text, str):
            texts.append(text)
        elif _get(block, "type") == "tool_use":
            tools.append({"tool": _get(block, "name"), "input": _get(block, "input")})
    info["response"] = "".join(texts) or (
        json.dumps(_to_jsonable(tools)) if tools else ""
    )
    return info


def extract_response_info(result: Any) -> Dict[str, Any]:
    """Auto-detect the provider format and extract response metadata."""
    if result is None or getattr(result, "_llmobs_stream", False) is True:
        return {}  # streams are recorded by their own span once consumed
    if hasattr(result, "choices"):
        return _extract_openai(result)
    if isinstance(getattr(result, "content", None), list):
        return _extract_anthropic(result)
    if hasattr(result, "output_text"):
        return _extract_openai_responses(result)
    usage = getattr(result, "usage", None)
    if hasattr(result, "data") and hasattr(usage, "prompt_tokens"):  # embeddings
        return {
            "model": _get(result, "model") or "",
            "tokens_in": _int(usage.prompt_tokens),
        }
    return {"response": str(result)}


# Argument names that conventionally carry the prompt, in priority order.
_PROMPT_KEYS = ("messages", "prompt", "input", "contents")

# Argument / dict key names whose values must never be recorded.
_SECRET_KEY = re.compile(
    r"api_?key|secret|passw(or)?d|authorization|credential|(^|_)token$", re.IGNORECASE
)


def _to_jsonable(value: Any, depth: int = 0) -> Any:
    """Reduce *value* to JSON-safe data, redacting secrets.

    Objects of unknown types (API clients, DB handles, ...) are replaced by
    their class name, because their ``repr`` is noise and may leak config.
    """
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if depth < 10:
        if isinstance(value, dict):
            return {
                str(k): "[redacted]" if _SECRET_KEY.search(str(k))
                else _to_jsonable(v, depth + 1)
                for k, v in value.items()
            }
        if isinstance(value, (list, tuple)):
            return [_to_jsonable(v, depth + 1) for v in value]
        if callable(getattr(value, "model_dump", None)) and not isinstance(value, type):
            return _to_jsonable(value.model_dump(), depth + 1)
        if dataclasses.is_dataclass(value) and not isinstance(value, type):
            return _to_jsonable(dataclasses.asdict(value), depth + 1)
    return f"<{type(value).__name__}>"


def _bind_arguments(
    signature: Optional[inspect.Signature], args: tuple, kwargs: Dict[str, Any]
) -> Dict[str, Any]:
    """Map a call's positional and keyword arguments to their parameter names."""
    if signature is None:
        return dict(kwargs)
    try:
        bound = signature.bind(*args, **kwargs)
    except TypeError:  # the call itself is about to fail with the same error
        return dict(kwargs)

    named: Dict[str, Any] = {}
    for key, value in bound.arguments.items():
        kind = signature.parameters[key].kind
        if kind is inspect.Parameter.VAR_KEYWORD:
            named.update(value)
        elif key not in ("self", "cls"):
            named[key] = value
    return named


def _extract_prompt(
    signature: Optional[inspect.Signature], args: tuple, kwargs: Dict[str, Any]
) -> str:
    """Serialise the prompt of an observed call into a string.

    A ``messages`` / ``prompt`` / ``input`` / ``contents`` argument is used if
    there is one.  Otherwise all of the function's arguments are recorded, so
    wrappers such as ``summarise(text)`` still show what they were given.
    Note that this is the wrapper's input, not any message list it builds
    internally.
    """
    try:
        named = _bind_arguments(signature, args, kwargs)
        if not named:
            return ""

        for key in _PROMPT_KEYS:
            if named.get(key) is not None:
                prompt = _to_jsonable(named[key])
                break
        else:
            prompt = _to_jsonable(named)
            # A lone string argument reads better without the JSON wrapper.
            if len(prompt) == 1:
                (only,) = prompt.values()
                if isinstance(only, str):
                    prompt = only

        return prompt if isinstance(prompt, str) else json.dumps(prompt)
    except Exception:  # noqa: BLE001
        logger.debug("Failed to capture prompt", exc_info=True)
        return ""


# ---------------------------------------------------------------------------
# Core emit helper
# ---------------------------------------------------------------------------


def record(
    span: Span,
    *,
    name: str,
    tags: Dict[str, Any],
    prompt: str,
    info: Dict[str, Any],
    latency_ms: int,
    error: Optional[str],
    kind: Optional[str] = None,
) -> None:
    """Build a :class:`TraceEvent` for a finished span and enqueue it."""
    try:
        model = str(info.get("model") or "")
        tokens_in = _int(info.get("tokens_in"))
        tokens_out = _int(info.get("tokens_out"))
        cached = _int(info.get("cached_tokens"))
        written = _int(info.get("cache_write_tokens"))
        usage = (model, tokens_in, tokens_out)
        own_usage = bool(tokens_in or tokens_out)

        # A function that only groups other calls, or hands back one of their
        # responses, must not bill those tokens a second time.
        if kind is None:
            grouping = span.has_children and (
                not own_usage or usage in span.child_usage
            )
            kind = "span" if grouping else "llm"
        if kind == "span":
            model, tokens_in, tokens_out, cached, written = "", 0, 0, 0, 0

        billed = set(span.child_usage)
        if kind == "llm" and own_usage:
            billed.add(usage)
        ancestor = span.parent
        while ancestor is not None:
            ancestor.child_usage |= billed
            ancestor = ancestor.parent

        event = TraceEvent(
            span_id=span.span_id,
            parent_span_id=span.parent_id,
            kind=kind,
            trace_id=span.trace_id,
            session_id=span.session_id,
            name=name,
            model=model,
            prompt=prompt,
            response=str(info.get("response") or ""),
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            cached_tokens=cached,
            cost_usd=calculate_cost(model, tokens_in, tokens_out, cached, written)
            if kind == "llm" else 0.0,
            latency_ms=latency_ms,
            error=error,
            tags={**DEFAULT_TAGS, **tags},
        )
        enqueue_trace(event)
    except Exception:  # noqa: BLE001
        logger.debug("Failed to emit trace event", exc_info=True)


def describe_error(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


def elapsed_ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


def _join_chunks(chunks: List[Any]) -> Dict[str, Any]:
    if chunks and all(isinstance(chunk, str) for chunk in chunks):
        return {"response": "".join(chunks)}
    return {}


# ---------------------------------------------------------------------------
# Public decorator
# ---------------------------------------------------------------------------


def observe(
    name: Optional[str] = None,
    *,
    session_id: Optional[str] = None,
    tags: Optional[Dict[str, Any]] = None,
    kind: Optional[str] = None,
) -> Callable:
    """Decorator factory that instruments an LLM-calling function.

    Args:
        name: Override the span name (defaults to the function's ``__name__``).
        session_id: Attach an explicit session ID to every event emitted by
            this function and the calls inside it.  If ``None``, the session ID
            is inherited from the enclosing :class:`~llmobs.context.trace`.
        tags: Arbitrary key-value metadata merged into every emitted event.
        kind: ``"llm"`` for a model call or ``"span"`` for any other step
            (retrieval, a tool, a pipeline).  By default it is worked out from
            what the function returns and what it calls.

    Returns:
        A decorator for sync and async functions and generators.  Observed
        calls made inside an observed function become its child spans.

    Example::

        @observe(tags={"env": "prod"})
        def summarise(text: str):
            return openai.chat.completions.create(
                model="gpt-4o-mini",
                messages=[{"role": "user", "content": f"Summarise: {text}"}],
            )

        @observe()
        async def aask(question: str):
            return await openai_async.chat.completions.create(...)
    """
    if kind not in (None, "llm", "span"):
        raise ValueError("kind must be 'llm' or 'span'")
    resolved_tags: Dict[str, Any] = tags or {}

    def decorator(fn: Callable) -> Callable:
        func_name = name or fn.__name__
        try:
            signature: Optional[inspect.Signature] = inspect.signature(fn)
        except (TypeError, ValueError):
            signature = None

        def begin(args: tuple, kwargs: Dict[str, Any]) -> Tuple[Span, str]:
            # The prompt is read before the call, so a function that appends
            # the reply to its history can't leak it into the prompt.
            return start_span(session_id), _extract_prompt(signature, args, kwargs)

        def finish(
            span: Span,
            prompt: str,
            started: float,
            info: Dict[str, Any],
            error: Optional[str],
        ) -> None:
            record(
                span,
                name=func_name,
                tags=resolved_tags,
                prompt=prompt,
                info=info,
                latency_ms=elapsed_ms(started),
                error=error,
                kind=kind,
            )

        def safe_info(result: Any) -> Dict[str, Any]:
            try:
                return extract_response_info(result)
            except Exception:  # noqa: BLE001
                logger.debug("Failed to read response", exc_info=True)
                return {}

        async def finish_coroutine(
            coroutine: Any, span: Span, prompt: str, started: float
        ) -> Any:
            result: Any = None
            error: Optional[str] = None
            try:
                with span.activate():
                    result = await coroutine
                return result
            except Exception as exc:
                error = describe_error(exc)
                raise
            finally:
                finish(span, prompt, started, safe_info(result), error)

        if inspect.isasyncgenfunction(fn):
            @functools.wraps(fn)
            def async_gen_wrapper(*args: Any, **kwargs: Any) -> Any:
                span, prompt = begin(args, kwargs)

                async def run() -> Any:
                    chunks: List[Any] = []
                    error: Optional[str] = None
                    started = time.perf_counter()
                    iterator = fn(*args, **kwargs)
                    try:
                        while True:
                            with span.activate():
                                try:
                                    item = await iterator.__anext__()
                                except StopAsyncIteration:
                                    break
                            chunks.append(item)
                            yield item
                    except Exception as exc:
                        error = describe_error(exc)
                        raise
                    finally:
                        await iterator.aclose()
                        finish(span, prompt, started, _join_chunks(chunks), error)

                return run()

            return async_gen_wrapper

        if inspect.isgeneratorfunction(fn):
            @functools.wraps(fn)
            def gen_wrapper(*args: Any, **kwargs: Any) -> Any:
                span, prompt = begin(args, kwargs)

                def run() -> Any:
                    chunks: List[Any] = []
                    error: Optional[str] = None
                    started = time.perf_counter()
                    iterator = fn(*args, **kwargs)
                    try:
                        while True:
                            with span.activate():
                                try:
                                    item = next(iterator)
                                except StopIteration as stop:
                                    return stop.value
                            chunks.append(item)
                            yield item
                    except Exception as exc:
                        error = describe_error(exc)
                        raise
                    finally:
                        iterator.close()
                        finish(span, prompt, started, _join_chunks(chunks), error)

                return run()

            return gen_wrapper

        if inspect.iscoroutinefunction(fn):
            @functools.wraps(fn)
            async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                span, prompt = begin(args, kwargs)
                return await finish_coroutine(
                    fn(*args, **kwargs), span, prompt, time.perf_counter()
                )

            return async_wrapper

        @functools.wraps(fn)
        def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
            span, prompt = begin(args, kwargs)
            result: Any = None
            error: Optional[str] = None
            started = time.perf_counter()
            deferred = False
            try:
                with span.activate():
                    result = fn(*args, **kwargs)
                if inspect.iscoroutine(result):  # e.g. returns an async call
                    deferred = True
                    return finish_coroutine(result, span, prompt, started)
                return result
            except Exception as exc:
                error = describe_error(exc)
                raise
            finally:
                if not deferred:
                    finish(span, prompt, started, safe_info(result), error)

        return sync_wrapper

    return decorator
