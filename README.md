# LLM Observatory

**Open-source LLM observability platform.** Drop two lines into your code and get full visibility into every LLM call — costs, latency, prompts, responses, and errors.

Think [LangSmith](https://smith.langchain.com/), but open source, pip-installable, and yours.

---

## What You Get

| Feature | Description |
|---------|-------------|
| **`@observe` decorator** | Wrap any LLM call — zero code changes to your existing logic |
| **`trace()` context manager** | Group multi-step chains under one trace ID |
| **Cost tracking** | Per-call, per-model, per-session cost breakdown |
| **Latency analytics** | P50/P95/P99 percentiles, trend analysis |
| **Trace explorer** | Full prompt/response replay for every call |
| **Alerting** | Cost thresholds, error spikes, latency anomalies |
| **Multi-model** | OpenAI, Anthropic, Google, open-source models |

## Quick Start

### 1. Start the Platform

```bash
git clone https://github.com/yourname/llm-observatory.git
cd llm-observatory
docker compose up -d
```

This starts PostgreSQL, Redis, the backend API, and the dashboard.

### 2. Install the SDK

```bash
pip install llmobs
```

Or for local development:

```bash
cd sdk && pip install -e .
```

### 3. Add Two Lines to Your Code

```python
# Before: zero observability
response = client.chat.completions.create(
    model="gpt-4o",
    messages=[{"role": "user", "content": "Summarise this document..."}]
)

# After: full observability
from llmobs import observe

@observe(name="document-summariser", tags={"feature": "doc-upload"})
def summarise(text):
    return client.chat.completions.create(
        model="gpt-4o",
        messages=[{"role": "user", "content": f"Summarise: {text}"}]
    )
```

### 4. Open the Dashboard

Navigate to **http://localhost:3000** and see:

- 💰 Total spend for the day
- 🏎️ Which model is slowest
- 🔥 Which session cost the most
- 🔄 Full prompt and response replay for any call

---

## Multi-Step Traces

Group related LLM calls under one trace:

```python
from llmobs import observe, trace

@observe(name="intent-extractor")
def extract_intent(message):
    return client.chat.completions.create(...)

@observe(name="response-generator")
def generate_response(intent, products):
    return client.chat.completions.create(...)

# Both calls appear together in the trace explorer
with trace(session_id="user-42", name="product-search-flow"):
    intent   = extract_intent("I need running shoes under $100")
    response = generate_response(intent, ["Nike Pegasus", "Adidas Ride"])
```

---

## Capture Calls Automatically

`@observe` sees your function's arguments and return value. Wrap the client to record what is actually sent to the model, system prompt included, with streaming:

```python
from llmobs import wrap

client = wrap(openai.OpenAI())        # also AsyncOpenAI, Anthropic, AsyncAnthropic
```

Wrapped calls made inside `@observe` functions appear as their children on the trace timeline. Model cost is counted once, on the call itself.

## Scores and Feedback

```python
from llmobs import score, trace

with trace() as t:
    answer(question)
    score("groundedness", 0.9)

score("user-feedback", 1, comment="solved it", trace_id=t.trace_id)   # later
```

The dashboard also has 👍 / 👎 buttons on each trace, and the API accepts `POST /api/traces/{trace_id}/scores`.

## OpenTelemetry

The backend is an OTLP/HTTP receiver (protobuf or JSON) and reads the GenAI `gen_ai.*` attributes, so apps in any language can send traces:

```bash
export OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:8000
export OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf
export OTEL_EXPORTER_OTLP_HEADERS=X-API-Key=your-key    # only if a key is set
```

## Alerts in Slack

Set `LLMOBS_SLACK_WEBHOOK_URL` to an Incoming Webhook URL. Alerts about calls older than an hour (imported history) are not posted.

## Security

Out of the box every port is bound to `127.0.0.1`. Traces contain full prompts and replies, so before serving other machines set all of these in `.env`:

| Setting | Protects |
|---------|----------|
| `LLMOBS_API_KEY` | The API and OTLP receiver. The dashboard asks for it and keeps it in the browser. |
| `REDIS_PASSWORD` | Ingestion. SDK users set `LLMOBS_REDIS_PASSWORD` to the same value. |
| `POSTGRES_PASSWORD` | The database. Applied only when its volume is first created. |
| `LLMOBS_BIND` | Set to `0.0.0.0` to accept other machines. |
| `LLMOBS_CORS_ORIGINS`, `NEXT_PUBLIC_API_URL` | The addresses browsers use for the dashboard and API. Rebuild after changing the latter. |

Traffic is plain HTTP and plain Redis, so put it behind TLS or a private network.

`LLMOBS_RETENTION_DAYS` deletes spans and scores older than that many days. The default, `0`, keeps everything.

## Upgrading

`docker compose up -d --build` updates an existing database in place. The backend image is now built from the repository root.

---

## Architecture

```
┌─────────────────┐     ┌──────────────┐     ┌──────────────┐     ┌──────────────┐
│ Your App        │     │              │     │              │     │              │
│ @observe / wrap │────▸│ Redis Stream │────▸│   Backend    │────▸│  PostgreSQL  │
└─────────────────┘     └──────────────┘     │              │     └──────────────┘
┌─────────────────┐            ▲             │              │
│ OpenTelemetry   │────────────┼────────────▸│  /v1/traces  │
└─────────────────┘            └─────────────│              │
                                             └──────────────┘
                                                    ▲
                                             ┌──────────────┐
                                             │  Dashboard   │
                                             │  (Next.js)   │
                                             └──────────────┘
```

**SDK** → queues trace events and writes them to a **Redis Stream** from a background thread
**Backend** → consumes the stream, stores in **PostgreSQL**, exposes the REST API and OTLP receiver
**Dashboard** → queries the API and renders charts, tables and the trace timeline

---

## Project Structure

```
llm-observatory/
├── sdk/                          ← The pip-installable package
│   ├── llmobs/
│   │   ├── __init__.py           ← exports @observe, trace()
│   │   ├── decorator.py          ← @observe implementation
│   │   ├── context.py            ← trace context management
│   │   ├── queue.py              ← async Redis Streams writer
│   │   ├── cost.py               ← token → cost calculator
│   │   └── schema.py             ← Pydantic models for trace events
│   └── pyproject.toml
│
├── backend/
│   ├── app/
│   │   ├── main.py               ← FastAPI app
│   │   ├── consumer.py           ← Redis Streams consumer loop
│   │   ├── alerting.py           ← cost/error/latency alert engine
│   │   ├── routers/
│   │   │   ├── traces.py         ← GET /traces, GET /traces/{id}
│   │   │   ├── cost.py           ← GET /cost/summary, /cost/timeseries
│   │   │   ├── latency.py        ← GET /latency/percentiles
│   │   │   └── alerts.py         ← GET /alerts, POST /alerts/resolve
│   │   └── db/
│   │       ├── models.py         ← SQLAlchemy ORM models
│   │       └── session.py        ← async session factory
│   └── Dockerfile
│
├── dashboard/                    ← Next.js dashboard
│   ├── src/
│   │   ├── app/                  ← App Router pages
│   │   ├── components/           ← Reusable UI components
│   │   └── lib/                  ← API client
│   └── Dockerfile
│
├── docker-compose.yml            ← Full stack orchestration
├── scripts/
│   └── seed_data.py              ← Generate synthetic demo data
└── examples/
    ├── basic_usage.py
    ├── langchain_example.py
    └── multi_agent_example.py
```

---

## Demo Data

Populate the dashboard with realistic synthetic data:

```bash
# Install redis client
pip install redis

# Generate 2000 traces (≈5000 spans)
python scripts/seed_data.py

# Or generate more
python scripts/seed_data.py --count 10000
```

---

## API Endpoints

| Endpoint | Description |
|----------|-------------|
| `GET /api/stats/overview` | Dashboard overview metrics |
| `GET /api/traces` | Paginated trace list with filters |
| `GET /api/traces/{trace_id}` | All spans for a trace |
| `GET /api/traces/sessions` | Unique sessions with stats |
| `GET /api/traces/models` | Models that have been called |
| `GET`, `POST /api/traces/{trace_id}/scores` | Read or add scores and feedback |
| `GET /api/cost/summary` | Per-model cost breakdown |
| `GET /api/cost/timeseries` | Hourly/daily cost trends |
| `GET /api/latency/percentiles` | P50/P95/P99 per model |
| `GET /api/latency/overall` | P50/P95/P99 across all models |
| `GET /api/latency/timeseries` | Latency trends over time |
| `GET /api/alerts` | Active and resolved alerts |
| `POST /api/alerts/{id}/resolve` | Resolve an alert |
| `POST /v1/traces` | OTLP/HTTP trace receiver |

---

## Supported Models

[`sdk/llmobs/cost.py`](sdk/llmobs/cost.py) holds list prices for current Claude, GPT and Gemini models, read from the providers' pricing pages on 2026-12-25, including cached-input and long-prompt rates. Older models and the open-weight estimates keep their earlier, unverified values. A model that isn't listed is recorded at $0 with a warning. Add or override one:

```python
from llmobs import register_price

register_price("my-model", input_per_million=1.0, output_per_million=4.0)
```

---

## Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `LLMOBS_REDIS_HOST` | `localhost` | Redis host for the SDK |
| `LLMOBS_REDIS_PORT` | `6389` | Redis port (matches `docker-compose.yml`; set `6379` for a standard Redis) |
| `DATABASE_URL` | `postgresql+asyncpg://...` | PostgreSQL connection string |
| `NEXT_PUBLIC_API_URL` | unset | Backend URL, built into the dashboard. Unset (as on a preview deploy), it tries localhost and shows labelled demo data if nothing answers; Docker sets it, so real failures show as failures. |
See [.env.example](.env.example) for the security, retention and alert settings.

---

## License

MIT
