"""Record calls made with the OpenAI and Anthropic clients themselves.

``@observe`` sees only your function's arguments and return value.  Wrapping the
client records what is actually sent to the model, system prompt included, and
handles streaming::

    from llmobs import wrap

    client = wrap(openai.OpenAI())        # or anthropic.Anthropic(), Async...

Covered: ``chat.completions.create``, ``responses.create``,
``embeddings.create``, ``messages.create`` and ``messages.stream``.  A client
derived with ``with_options()`` is a new object and needs wrapping again.
"""

from __future__ import annotations

import functools
import inspect
import json
import logging
import time
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlparse

from llmobs.context import start_span
from llmobs.decorator import (
    _get,
    _int,
    _to_jsonable,
    anthropic_usage,
    describe_error,
    elapsed_ms,
    extract_response_info,
    record,
)

logger = logging.getLogger("llmobs.instrument")

Done = Callable[[Dict[str, Any], Optional[str]], None]


# ---------------------------------------------------------------------------
# Request and streamed-response parsing
# ---------------------------------------------------------------------------


def _given(value: Any) -> Any:
    """Treat the SDKs' "argument not passed" sentinels as ``None``."""
    return None if type(value).__name__ in ("NotGiven", "Omit") else value


def _prompt_from(kwargs: Dict[str, Any]) -> str:
    """The messages sent, with any separate system prompt put first."""
    for key in ("messages", "input"):
        value = kwargs.get(key)
        # A one-shot iterable must be read once, and still reach the client.
        if value is not None and not isinstance(value, (str, list, tuple, dict)):
            if hasattr(value, "__iter__"):
                kwargs[key] = list(value)

    messages = _given(kwargs.get("messages"))
    if messages is None:
        messages = _given(kwargs.get("input"))
    system = _given(kwargs.get("system")) or _given(kwargs.get("instructions"))
    if system:
        if isinstance(messages, str):
            messages = [{"role": "user", "content": messages}]
        messages = [{"role": "system", "content": system}, *(messages or [])]
    if messages is None:
        return ""
    if isinstance(messages, str):
        return messages
    return json.dumps(_to_jsonable(messages))


class _Accumulator:
    """Rebuilds model, usage and text from the events of a streamed reply."""

    def __init__(self) -> None:
        self.info: Dict[str, Any] = {}
        self.parts: List[str] = []

    def add(self, chunk: Any) -> None:
        try:
            event = _get(chunk, "type")
            if _get(chunk, "choices") is not None:
                self._add_openai_chat(chunk)
            elif event == "response.output_text.delta":
                self.parts.append(chunk.delta)
            elif event in ("response.completed", "response.incomplete",
                           "response.failed"):
                info = extract_response_info(chunk.response)
                info.pop("response", None)
                self.info.update(info)
            elif event == "message_start":
                self.info["model"] = chunk.message.model
                self.info.update(anthropic_usage(chunk.message.usage))
            elif event == "content_block_start":
                if _get(chunk, "content_block", "type") == "tool_use":
                    self.parts.append(f"[tool_use {chunk.content_block.name}] ")
            elif event == "content_block_delta":
                text = _get(chunk, "delta", "text") or _get(chunk, "delta", "partial_json")
                if text:
                    self.parts.append(text)
            elif event == "message_delta":
                self.info["tokens_out"] = _int(_get(chunk, "usage", "output_tokens"))
        except Exception:  # noqa: BLE001
            logger.debug("Unrecognised stream chunk", exc_info=True)

    def _add_openai_chat(self, chunk: Any) -> None:
        self.info["model"] = _get(chunk, "model") or self.info.get("model", "")
        if _get(chunk, "usage") is not None:
            info = extract_response_info(chunk)
            info.pop("response", None)
            self.info.update(info)
        for choice in chunk.choices:
            if _get(choice, "index") not in (0, None):
                continue
            content = _get(choice, "delta", "content")
            if content:
                self.parts.append(content)
            for call in _get(choice, "delta", "tool_calls") or []:
                name = _get(call, "function", "name")
                if name:
                    self.parts.append(f"[tool_call {name}] ")
                self.parts.append(_get(call, "function", "arguments") or "")

    def result(self) -> Dict[str, Any]:
        return {**self.info, "response": "".join(self.parts)}


# ---------------------------------------------------------------------------
# Stream proxies
# ---------------------------------------------------------------------------


class _Stream:
    """Passes a stream through while recording it; finishes exactly once."""

    _llmobs_stream = True

    def __init__(self, stream: Any, done: Done, hide_usage_chunk: bool) -> None:
        self._stream = stream
        self._done = done
        self._hide_usage_chunk = hide_usage_chunk
        self._accumulator = _Accumulator()
        self._finished = False

    def _finish(self, error: Optional[str] = None) -> None:
        if not self._finished:
            self._finished = True
            self._done(self._accumulator.result(), error)

    def _is_ours_only(self, chunk: Any) -> bool:
        """The extra usage chunk that exists only because we asked for it."""
        return (
            self._hide_usage_chunk
            and not _get(chunk, "choices")
            and _get(chunk, "usage") is not None
        )

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)


class _SyncStream(_Stream):
    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self._iterator = self._chunks()

    def _chunks(self) -> Any:
        try:
            for chunk in self._stream:
                self._accumulator.add(chunk)
                if not self._is_ours_only(chunk):
                    yield chunk
        except Exception as exc:
            self._finish(describe_error(exc))
            raise
        finally:
            self._finish()

    def __iter__(self) -> Any:
        return self._iterator

    def __next__(self) -> Any:
        return next(self._iterator)

    def __enter__(self) -> "_SyncStream":
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.close()

    def close(self) -> None:
        try:
            self._stream.close()
        finally:
            self._finish()


class _AsyncStream(_Stream):
    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self._iterator = self._chunks()

    async def _chunks(self) -> Any:
        try:
            async for chunk in self._stream:
                self._accumulator.add(chunk)
                if not self._is_ours_only(chunk):
                    yield chunk
        except Exception as exc:
            self._finish(describe_error(exc))
            raise
        finally:
            self._finish()

    def __aiter__(self) -> Any:
        return self._iterator

    async def __anext__(self) -> Any:
        return await self._iterator.__anext__()

    async def __aenter__(self) -> "_AsyncStream":
        return self

    async def __aexit__(self, *exc_info: Any) -> None:
        await self.close()

    async def close(self) -> None:
        try:
            await self._stream.close()
        finally:
            self._finish()


class _StreamManager:
    """Wraps Anthropic's ``messages.stream(...)`` context manager."""

    _llmobs_stream = True

    def __init__(self, manager: Any, done: Done) -> None:
        self._manager = manager
        self._done = done
        self._stream: Any = None

    def _finish(self, exc: Optional[BaseException]) -> None:
        try:
            info = extract_response_info(self._stream.current_message_snapshot)
        except Exception:  # noqa: BLE001 - nothing was received
            info = {}
        # An error raised by the caller's own code says nothing about the call.
        ours = exc is not None and type(exc).__module__.startswith(("anthropic", "httpx"))
        self._done(info, describe_error(exc) if ours else None)

    def __enter__(self) -> Any:
        try:
            self._stream = self._manager.__enter__()
        except Exception as exc:
            self._done({}, describe_error(exc))
            raise
        return self._stream

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> Any:
        self._finish(exc)
        return self._manager.__exit__(exc_type, exc, traceback)

    async def __aenter__(self) -> Any:
        try:
            self._stream = await self._manager.__aenter__()
        except Exception as exc:
            self._done({}, describe_error(exc))
            raise
        return self._stream

    async def __aexit__(self, exc_type: Any, exc: Any, traceback: Any) -> Any:
        self._finish(exc)
        return await self._manager.__aexit__(exc_type, exc, traceback)


# ---------------------------------------------------------------------------
# Patching
# ---------------------------------------------------------------------------


def _begin(name: str, tags: Dict[str, Any], kwargs: Dict[str, Any]) -> Done:
    """Open a span for one call and return the function that closes it."""
    span = start_span()
    try:
        prompt = _prompt_from(kwargs)
    except Exception:  # noqa: BLE001
        logger.debug("Failed to capture prompt", exc_info=True)
        prompt = ""
    requested = str(_given(kwargs.get("model")) or "")
    started = time.perf_counter()

    def done(info: Dict[str, Any], error: Optional[str]) -> None:
        record(
            span,
            name=name,
            tags=tags,
            prompt=prompt,
            info={**info, "model": info.get("model") or requested},
            latency_ms=elapsed_ms(started),
            error=error,
            kind="llm",
        )

    return done


def _response_info(result: Any) -> Dict[str, Any]:
    try:
        # ``with_raw_response`` (used by LangChain) returns a wrapper.
        if hasattr(result, "parse") and hasattr(result, "headers"):
            parsed = result.parse()
            if inspect.isawaitable(parsed):
                parsed.close()
                return {}
            result = parsed
        return extract_response_info(result)
    except Exception:  # noqa: BLE001
        logger.debug("Failed to read response", exc_info=True)
        return {}


def _is_openai_api(client: Any) -> bool:
    return urlparse(str(getattr(client, "base_url", ""))).hostname == "api.openai.com"


def _wrap_create(
    original: Callable, name: str, tags: Dict[str, Any], client: Any
) -> Callable:
    @functools.wraps(original)
    def create(*args: Any, **kwargs: Any) -> Any:
        streaming = _given(kwargs.get("stream")) is True
        hide_usage_chunk = False
        # Chat streams carry no token counts unless asked.  Only ask OpenAI
        # itself; compatible servers may reject the option.
        if (streaming and name == "openai.chat" and _is_openai_api(client)
                and _given(kwargs.get("stream_options")) is None):
            kwargs["stream_options"] = {"include_usage": True}
            hide_usage_chunk = True

        done = _begin(name, tags, kwargs)

        def complete(result: Any) -> Any:
            if streaming and hasattr(result, "__aiter__"):
                return _AsyncStream(result, done, hide_usage_chunk)
            if streaming and hasattr(result, "__iter__"):
                return _SyncStream(result, done, hide_usage_chunk)
            done(_response_info(result), None)
            return result

        try:
            result = original(*args, **kwargs)
        except Exception as exc:
            done({}, describe_error(exc))
            raise
        if not inspect.isawaitable(result):
            return complete(result)

        async def wait() -> Any:
            try:
                awaited = await result
            except Exception as exc:
                done({}, describe_error(exc))
                raise
            return complete(awaited)

        return wait()

    create.__llmobs_wrapped__ = True  # type: ignore[attr-defined]
    return create


def _wrap_stream(original: Callable, name: str, tags: Dict[str, Any]) -> Callable:
    @functools.wraps(original)
    def stream(*args: Any, **kwargs: Any) -> Any:
        done = _begin(name, tags, kwargs)
        try:
            manager = original(*args, **kwargs)
        except Exception as exc:
            done({}, describe_error(exc))
            raise
        return _StreamManager(manager, done)

    stream.__llmobs_wrapped__ = True  # type: ignore[attr-defined]
    return stream


_TARGETS = (
    ("chat.completions", "openai.chat"),
    ("responses", "openai.responses"),
    ("embeddings", "openai.embeddings"),
    ("messages", "anthropic.messages"),
)


def wrap(client: Any, *, tags: Optional[Dict[str, Any]] = None) -> Any:
    """Record every model call made through *client*.

    Args:
        client: An OpenAI or Anthropic client, sync or async.
        tags: Metadata attached to every call made through it.

    Returns:
        The same client, patched in place.  Wrapping twice has no effect.

    Raises:
        TypeError: If *client* has none of the supported methods.
    """
    found = False
    for path, name in _TARGETS:
        resource = client
        for attribute in path.split("."):
            resource = getattr(resource, attribute, None)
        create = getattr(resource, "create", None)
        if not callable(create):
            continue
        found = True
        if not getattr(create, "__llmobs_wrapped__", False):
            resource.create = _wrap_create(create, name, tags or {}, client)
        stream = getattr(resource, "stream", None)
        if name == "anthropic.messages" and callable(stream):
            if not getattr(stream, "__llmobs_wrapped__", False):
                resource.stream = _wrap_stream(stream, name, tags or {})
    if not found:
        raise TypeError("wrap() expects an OpenAI or Anthropic client")
    return client
