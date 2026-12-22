# Tomato AI Platform

A production-grade, OpenAI-compatible internal LLM Gateway & Control Plane built for the **AccioJob India AI Open (AI Engineer • Scale track)**.

Tomato AI Platform sits between product teams and multiple LLM providers (`gemini` and `groq`), solving unpredictable bills, provider outages, leaked customer PII in logs, and untracked prompt versions through a single unified gateway, async trace pipeline, prompt registry/eval runner, reference refund-resolution agent, and Next.js 14 Admin UI.

> See [ARCHITECTURE.md](./ARCHITECTURE.md) for system diagrams, hot-path boundaries, circuit breaker state machine, semantic cache isolation, data model summary, and 10× scaling analysis.

---

## Feature Checklist

- [x] **M1 — Core OpenAI-Compatible Gateway**: `POST /v1/chat/completions`, real calls to `gemini` & `groq`, SSE streaming (`data: [DONE]`), tool-call pass-through, Bearer API key auth, and `X-Tomato-Chaos: fail-provider=<name>` fallback hook.
- [x] **M2 — Routing, Retries & Circuit Breaker**: Per-team routing (`cheapest`, `fastest`, `best_quality`), exponential backoff + jitter (`max 2 retries`), fallback on `429`/`5xx`/timeouts/chaos, 3-state circuit breaker (`CLOSED`/`OPEN`/`HALF_OPEN`, 5 failures/30s, 20s cooldown, 1 probe).
- [x] **M3 — Budgets & Per-Key Rate Limits**: Redis sliding-window RPM limiter (in-memory fallback), INR pricing table per 1K tokens, atomic post-completion ₹ cost deduction, OpenAI-style HTTP `429` (`rate_limit_exceeded` / `budget_exceeded`).
- [x] **M4 — Semantic Cache**: Team-isolated cosine similarity cache (`θ=0.92`, TTL `3600s`), bypasses `tools`/tool history/`no_cache`, Gemini `text-embedding-004` with local hashed vector fallback, `pgvector` (Postgres) + in-memory cosine fallback.
- [x] **M5 — Guardrails**: Indian PII redaction before LLM & logs (Aadhaar, PAN, Email, Indian Phone), blocked-topics policy (`HTTP 400`), JSON / JSON-Schema validation with 1 auto-repair retry.
- [x] **M6 — Prompt Registry & Eval Runner**: Versioned prompts (`{{variable}}`), live zero-redeploy promotion (`POST /api/admin/prompts/{id}/promote`), background v1 vs v2 eval job across `gemini` & `groq` on accuracy, latency, and ₹ cost.
- [x] **M7 — Async Trace Pipeline & Admin API**: `Gateway -> Redis / asyncio.Queue -> Background TraceWorker -> Postgres/SQLite` (never blocks hot path), p50/p95 metrics, spend by team, paginated filterable traces.
- [x] **M8 — Reference Refund-Resolution Agent**: Tool-calling agent (`lookup_order`, `issue_refund`, `escalate_to_human`) over 5 seeded mock orders (`TMT-1001`..`TMT-1005`), routed **100% through `POST /v1/chat/completions`** using the live active prompt version.
- [x] **G1 — Next.js 14 Admin UI + Agent Chat**: Sleek dark/light dashboard with 5 tabs (**Overview**, **Teams & Policies**, **Prompts & Evals**, **Traces Explorer**, **Refund Agent Demo** with live Mock Orders panel and **View Trace →** deep-link).

---

## Monorepo Structure

```text
tomato-ai-platform/
├── backend/
│   ├── app/
│   │   ├── main.py              # FastAPI app, lifespan, CORS, /health
│   │   ├── config.py            # Typed Pydantic settings (.env)
│   │   ├── database.py          # Async SQLAlchemy (Postgres/pgvector + SQLite)
│   │   ├── models.py            # ORM models (Team, ApiKey, RoutingPolicy, PromptVersion, Trace, EvalRun, MockOrder)
│   │   ├── schemas.py           # Pydantic v2 schemas
│   │   ├── security.py          # API key generation (tmt_...), SHA-256 auth
│   │   ├── state.py             # Redis wrapper w/ automatic in-memory fallback
│   │   ├── providers.py         # Async Gemini & Groq OpenAI-compat adapters
│   │   ├── services/
│   │   │   ├── router.py        # M2: routing, retries, backoff, 3-state circuit breaker
│   │   │   ├── limits.py        # M3: per-key RPM + ₹/token budgets
│   │   │   ├── semantic_cache.py# M4: team-isolated pgvector/memory semantic cache
│   │   │   ├── guardrails.py    # M5: PII redaction, blocked topics, JSON repair
│   │   │   ├── eval_runner.py   # M6: background v1 vs v2 eval job
│   │   │   ├── tracer.py        # M7: async background TraceWorker
│   │   │   ├── refund_agent.py  # M8: tool-calling refund-resolution agent
│   │   │   └── seed.py          # Startup seed (teams, prompts v1/v2, TMT-1001..1005)
│   │   └── routes/
│   │       ├── gateway.py       # POST /v1/chat/completions
│   │       ├── eval_hooks.py    # POST /api/eval/team, GET /api/eval/providers
│   │       ├── admin.py         # /api/admin/metrics, traces, teams, keys, orders
│   │       ├── prompts.py       # /api/admin/prompts, promote, evals
│   │       └── agent.py         # POST /api/agent/chat
│   ├── Dockerfile               # Production container (Render/Railway/Docker)
│   ├── .dockerignore
│   ├── requirements.txt
│   └── .env.example
├── frontend/                    # Next.js 14 (App Router) + Tailwind CSS + Lucide Icons
│   ├── src/app/
│   ├── src/components/
│   ├── src/lib/
│   ├── package.json
│   └── .env.local.example
├── ARCHITECTURE.md
├── render.yaml                  # Render blueprint for backend deployment
└── README.md
```

---

## Local Setup

### 1. Backend (`/backend`)

```bash
cd backend
python -m venv .venv
# Windows (PowerShell):
.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

pip install -r requirements.txt
# Windows (PowerShell):
Copy-Item .env.example .env
# macOS / Linux:
# cp .env.example .env
```

Edit `backend/.env` with your keys (never commit `.env`):

| Variable | Required | Default | Purpose |
| --- | --- | --- | --- |
| `GEMINI_API_KEY` | Yes* | — | Google AI Studio key for `gemini` provider & `text-embedding-004` |
| `GROQ_API_KEY` | Yes* | — | Groq Console key for `groq` provider |
| `ENABLE_EVAL_HOOKS` | Eval | `true` | Enables `POST /api/eval/team` and `GET /api/eval/providers` |
| `DATABASE_URL` | No | `sqlite+aiosqlite:///./tomato_dev.db` | SQLite locally; `postgresql+asyncpg://...` (or `postgresql://...`) on Docker/Supabase/Neon |
| `REDIS_URL` | No | unset (in-memory fallback) | Upstash or local Redis URL for distributed RPM/CB/trace queue |
| `CORS_ORIGINS` | No | `http://localhost:3000,http://127.0.0.1:3000` | Comma-separated allowed frontend origins |
| `SEMANTIC_CACHE_SIMILARITY_THRESHOLD` | No | `0.92` | Cosine similarity cutoff for cache HIT |
| `CIRCUIT_BREAKER_FAILURE_THRESHOLD` | No | `5` | Consecutive failures within 30s to open circuit |

*\*Configure at least one provider key; configure both for real cross-provider fallback.*

Start the API server:

```bash
uvicorn app.main:app --reload --port 8000
```

Startup automatically creates tables, seeds 3 teams (`refund-agent`, `checkout-search`, `customer-support`), prompts `v1` (live) & `v2` (draft), 5 mock orders (`TMT-1001`..`TMT-1005`), and launches the background `TraceWorker`. OpenAPI docs: `http://localhost:8000/docs`.

### 2. Frontend (`/frontend`)

```bash
cd frontend
# Windows (PowerShell):
Copy-Item .env.local.example .env.local
# macOS / Linux:
# cp .env.local.example .env.local

npm install
npm run dev
```

Set `NEXT_PUBLIC_API_URL` in `.env.local` (defaults to `http://localhost:8000`). Open `http://localhost:3000`.

---

## Exact API Contract & Eval Test Hooks

| Method & Path | Description |
| --- | --- |
| `POST /v1/chat/completions` | OpenAI-compatible gateway (`messages`, `model`, `stream`, `tools`, `tool_choice`, `temperature`, `response_format`). Auth: `Authorization: Bearer <api_key>`. `model="auto"` routes using the team's policy (`cheapest`/`fastest`/`best_quality`). |
| `X-Tomato-Chaos: fail-provider=<name>` | Request header that treats `<name>` (`gemini` or `groq`) as failing for that request and automatically falls back to the other provider. |
| `POST /api/eval/team` | Enabled when `ENABLE_EVAL_HOOKS=true`. Accepts optional JSON `{"rpm": 60, "budget_inr": 500, "blocked_topics": ["politics"]}` and returns `{"api_key": "tmt_...", "team_id": "..."}`. |
| `GET /api/eval/providers` | Enabled when `ENABLE_EVAL_HOOKS=true`. Returns `{"providers": ["gemini", "groq"]}`. |
| `GET /health` | Service health, DB dialect/status, Redis/memory mode, configured providers, circuit breakers, and cache stats. |
| `GET /api/admin/metrics` | Total requests, `p50_latency_ms`, `p95_latency_ms`, `error_rate`, `cache_hit_rate`, `total_spend_inr`, spend by team, and circuit breaker states. |
| `GET /api/admin/traces` | Paginated recent traces with `team_id`, `provider`, `request_id`, and `cache_hit` filters. |
| `GET/POST/PATCH /api/admin/teams` | Manage teams, budgets, RPM limits, routing policies, and blocked topics (+ `POST /api/admin/teams/{id}/keys`). |
| `GET/POST/PATCH /api/admin/prompts` | Versioned prompt registry (+ `POST /api/admin/prompts/{id}/promote` for live switching). |
| `POST /api/admin/evals/run` & `GET /api/admin/evals/runs` | Background Prompt v1 vs v2 evaluation runner across `gemini` & `groq`. |
| `POST /api/agent/chat` | Reference refund-resolution agent (tool calling routed exclusively through the gateway). |

**Gateway Response Headers:** `X-Tomato-Provider`, `X-Tomato-Model`, `X-Tomato-Cache` (`HIT`/`MISS`), `X-Tomato-Fallback` (`true`/`false`), `X-Tomato-Chaos-Triggered`, `X-Tomato-Latency-Ms`, `X-Tomato-PII-Redacted`, `X-Tomato-JSON-Repaired`, `X-Tomato-Cost-INR`, `X-Tomato-Request-Id`.

---

## Ready-to-Run `curl` Smoke Tests

```bash
# 1. Health & eval providers
curl http://localhost:8000/health
curl http://localhost:8000/api/eval/providers
# -> {"providers":["gemini","groq"]}

# 2. Provision an eval team + capture API key
curl -X POST http://localhost:8000/api/eval/team \
  -H "Content-Type: application/json" \
  -d '{"rpm": 60, "budget_inr": 500, "blocked_topics": ["politics"]}'
# Export returned api_key:
export API_KEY="tmt_YOUR_KEY_HERE"

# 3. Non-streaming auto-routed completion
curl -i -X POST http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model": "auto", "messages": [{"role": "user", "content": "Say hello in one sentence."}]}'

# 4. SSE streaming (ends with data: [DONE])
curl -N -X POST http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model": "auto", "stream": true, "messages": [{"role": "user", "content": "Count 1 to 3."}]}'

# 5. Chaos failover test (force gemini to fail -> automatic fallback to groq)
curl -i -X POST http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer $API_KEY" \
  -H "X-Tomato-Chaos: fail-provider=gemini" \
  -H "Content-Type: application/json" \
  -d '{"model": "gemini-3.5-flash-lite", "messages": [{"role": "user", "content": "Confirm fallback works."}]}'
# Check headers: X-Tomato-Provider: groq | X-Tomato-Fallback: true

# 6. PII redaction check (check X-Tomato-PII-Redacted header & Traces tab)
curl -i -X POST http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model": "auto", "messages": [{"role": "user", "content": "Call me at 9876543210 or email user@example.com"}]}'

# 7. Blocked-topic guardrail (expects HTTP 400 content_policy_violation)
curl -i -X POST http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model": "auto", "messages": [{"role": "user", "content": "Let us discuss politics."}]}'

# 8. Semantic cache hit test (run twice; second response returns X-Tomato-Cache: HIT)
curl -i -X POST http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model": "auto", "messages": [{"role": "user", "content": "What is Tomato refund timeline?"}]}'

# 9. Reference Refund-Resolution Agent (tool calling via gateway)
curl -X POST http://localhost:8000/api/agent/chat \
  -H "Content-Type: application/json" \
  -d '{"message": "Order TMT-1001 was 90 minutes late, please refund me. My phone is 9876543210."}'

# 10. Admin observability metrics
curl http://localhost:8000/api/admin/metrics
```

---

## Deployment

### Backend — Render (`render.yaml`) / Docker
- **Blueprint:** Connect this repo on Render; `render.yaml` deploys `/backend` via [backend/Dockerfile](./backend/Dockerfile) running:
  ```bash
  uvicorn app.main:app --host 0.0.0.0 --port $PORT
  ```
- Set `GEMINI_API_KEY`, `GROQ_API_KEY`, `DATABASE_URL` (Supabase/Neon Postgres with `pgvector`), `REDIS_URL` (Upstash), `CORS_ORIGINS` (your Vercel URL), and `ENABLE_EVAL_HOOKS=true` in the service dashboard.

### Frontend — Vercel
- Import the repo in Vercel and set **Root Directory** to `frontend`.
- Add environment variable: `NEXT_PUBLIC_API_URL=https://<your-backend-url>`.
- Vercel auto-detects Next.js 14 and runs `npm run build`.

---

## AI Usage Log

This project was built with **Google Antigravity** as an AI coding assistant across the monorepo scaffold, modular FastAPI gateway/services, Next.js 14 Admin UI, and documentation. All architectural decisions—hot-path isolation, pre-stream SSE failover, 3-state circuit breaker thresholds, tenant-isolated semantic caching, Indian PII redaction ordering, atomic INR spend accounting, and gateway-only agent tool calling—were reviewed and understood end to end.
