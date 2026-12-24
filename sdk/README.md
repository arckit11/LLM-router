# llmobs — LLM Observability SDK

Lightweight, zero-config observability for LLM applications. Add one decorator and get traces, token counts, cost estimates, and latency metrics streamed to Redis — without ever blocking your app.

## Features

- **`@observe` decorator** — wraps any LLM call (sync or async) and captures traces automatically
- **`trace` context manager** — groups related spans under a single trace ID
- **Auto-detection** — extracts tokens, model, and response from OpenAI & Anthropic response objects
- **Token-to-cost calculator** — covers GPT-4o, Claude 3.5, Gemini 2.0, Llama 3, Mixtral, and more
- **Non-blocking writes** — a background thread delivers to Redis Streams, and queued traces are flushed when the process exits
- **Silent failures** — observability never crashes your application

## Installation

```bash
pip install llmobs
```

Or install from source:

```bash
git clone https://github.com/your-org/llmobs.git
cd llmobs/sdk
pip install -e ".[dev]"
```

### Requirements

- Python ≥ 3.9
- Redis server (for trace delivery)
- `pydantic ≥ 2.0`
- `redis ≥ 5.0`

## Quick Start

### 1. Observe a single function

```python
from llmobs import observe
import openai

client = openai.OpenAI()

@observe(tags={"team": "search"})
def ask(question: str):
    return client.chat.completions.create(
        model="gpt-4o",
        messages=[{"role": "user", "content": question}],
    )

answer = ask("What is LLM observability?")
```

Every call to `ask()` automatically records a `TraceEvent` containing model name, prompt, response text, token counts, estimated cost, latency, and any errors.

### 2. Group spans with `trace`

```python
from llmobs import observe, trace

@observe()
def embed(text: str):
    return openai.embeddings.create(model="text-embedding-3-small", input=text)

@observe()
def generate(context: str, question: str):
    return openai.chat.completions.create(
        model="gpt-4o-mini",
        messages=[
            {"role": "system", "content": f"Context: {context}"},
            {"role": "user", "content": question},
        ],
    )

with trace(name="rag-pipeline", session_id="user-42"):
    emb = embed("some document text")
    answer = generate("retrieved context", "Summarise this")
```

Both spans share the same `trace_id` and `session_id`.

### 3. Async support

```python
import asyncio
from llmobs import observe

@observe(name="async-chat")
async def async_ask(question: str):
    return await async_client.chat.completions.create(
        model="gpt-4o",
        messages=[{"role": "user", "content": question}],
    )

asyncio.run(async_ask("Hello!"))
```

### 4. Configure Redis connection

By default the SDK connects to `localhost:6389`, the port published by the platform's `docker-compose.yml` (set `LLMOBS_REDIS_PORT=6379` for a standard Redis). Override via environment variables:

```bash
export LLMOBS_REDIS_HOST=redis.internal
export LLMOBS_REDIS_PORT=6380
export LLMOBS_REDIS_PASSWORD=secret
```

Or programmatically:

```python
from llmobs import ObsClient

client = ObsClient(redis_host="redis.internal", redis_port=6380)
```

### 5. Cost estimation

```python
from llmobs import calculate_cost

cost = calculate_cost("gpt-4o", tokens_in=500, tokens_out=150)
print(f"${cost:.6f}")  # $0.002750
```

## API Reference

### `@observe(name=None, *, session_id=None, tags=None, kind=None)`

Decorator factory that instruments a function.

| Parameter    | Type            | Description                                      |
|-------------|-----------------|--------------------------------------------------|
| `name`      | `str \| None`   | Span name (defaults to function `__name__`)      |
| `session_id`| `str \| None`   | Explicit session ID for this span                |
| `tags`      | `dict \| None`  | Arbitrary metadata attached to the trace event   |
| `kind`      | `str \| None`   | Force `llm` or `span`; worked out if omitted     |

### `trace(*, name="trace", session_id=None, trace_id=None)`

Context manager (sync & async) that groups child spans under one trace.

| Parameter    | Type            | Description                                      |
|-------------|-----------------|--------------------------------------------------|
| `name`      | `str`           | Human-readable trace label                       |
| `session_id`| `str \| None`   | Session ID propagated to child spans             |
| `trace_id`  | `str \| None`   | Explicit trace ID (auto-generated if omitted)    |

### `wrap(client, *, tags=None)`

Records `chat.completions.create`, `responses.create`, `embeddings.create`, `messages.create` and `messages.stream` on an OpenAI or Anthropic client, sync or async, streaming included. For streamed chat completions against api.openai.com the SDK asks for token usage itself; with other OpenAI-compatible servers pass `stream_options={"include_usage": True}` to get token counts. A client made with `with_options()` needs wrapping again.

### `score(name, value, *, comment=None, trace_id=None, span_id=None)`

Attaches a score or user feedback to a trace. `trace_id` defaults to the current one.

### `TraceEvent`

Pydantic v2 model representing a single observed span.

| Field        | Type              | Description                        |
|-------------|-------------------|------------------------------------|
| `span_id`   | `str`             | Unique span identifier             |
| `parent_span_id` | `str \| None` | The call this one was made from   |
| `kind`      | `str`             | `llm`, or `span` for a grouping step |
| `trace_id`  | `str`             | Shared trace identifier            |
| `session_id`| `str \| None`     | Optional session grouping          |
| `name`      | `str`             | Span label                         |
| `model`     | `str`             | LLM model identifier               |
| `prompt`    | `str`             | Input prompt / messages            |
| `response`  | `str`             | Model response text                |
| `tokens_in` | `int`             | Input token count                  |
| `tokens_out`| `int`             | Output token count                 |
| `cost_usd`  | `float`           | Estimated cost in USD              |
| `latency_ms`| `int`             | Call latency in milliseconds       |
| `error`     | `str \| None`     | Error message (if failed)          |
| `tags`      | `dict`            | Arbitrary metadata                 |
| `timestamp` | `datetime`        | UTC timestamp                      |

### `calculate_cost(model, tokens_in, tokens_out) -> float`

Estimate USD cost for an LLM call. Supports fuzzy model matching (e.g. `"gpt-4o-2024-08-06"` matches `"gpt-4o"`).

Pass `cached_tokens` and `cache_write_tokens` for prompt-cache pricing. See `llmobs/cost.py` for the price table and its sources, and `register_price()` to add a model.

### `ObsClient`

Configuration helper that sets Redis connection parameters.

```python
client = ObsClient(
    redis_host="redis.internal",
    redis_port=6380,
    redis_password="secret",
    default_tags={"env": "production"},
)
```

## Architecture

```
┌──────────────┐    ┌──────────────┐    ┌─────────────────┐
│  Your App    │───▶│  @observe    │───▶│  Redis Streams   │
│  (LLM calls) │    │  decorator   │    │  llmobs:traces   │
└──────────────┘    └──────┬───────┘    └────────┬────────┘
                           │                     │
                    ┌──────▼───────┐    ┌────────▼────────┐
                    │  TraceEvent  │    │  Ingest Worker   │
                    │  (Pydantic)  │    │  (downstream)    │
                    └──────────────┘    └─────────────────┘
```

Events flow through a background thread to Redis Streams, so your calls are never blocked by observability overhead. At exit the process waits up to 5 seconds (`LLMOBS_FLUSH_TIMEOUT`) for queued traces to be sent. Where a process is frozen or killed instead of exiting, such as a serverless handler, call `flush()` yourself:

```python
from llmobs import flush

flush()
```

## License

MIT
