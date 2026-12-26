# Tomato AI Platform

A production-grade, OpenAI-compatible internal LLM Gateway & Control Plane built for the **AccioJob India AI Open (AI Engineer • Scale track)**.

Tomato AI Platform sits between 40+ product teams and multiple LLM providers (`gemini` and `groq`), solving unpredictable bills, provider outages, leaked customer PII in logs, and untracked prompt versions through a single unified gateway, async trace pipeline, prompt registry/eval runner, Shadow Mode A/B testing, reference refund-resolution agent, and Next.js 14 Admin UI.

> See [ARCHITECTURE.md](./ARCHITECTURE.md) for Mermaid + ASCII system diagrams, hot-path boundaries, circuit breaker state machine, semantic cache isolation, data model summary, and 10× scaling analysis.

---

## Key Features

### Mandatory Milestones (`M1`–`M8`, `G1`)
- [x] **M1 — Core OpenAI-Compatible Gateway**: `POST /v1/chat/completions`, real async calls to `gemini` (`gemini-3.5-flash-lite`) & `groq` (`llama-3.3-70b-versatile`), pre-stream validated SSE streaming (`data: [DONE]`), tool-call pass-through, Bearer API key auth (`tmt_...`, SHA-256 hashed), and `X-Tomato-Chaos: fail-provider=<name>` fallback hook.
- [x] **M2 — Routing, Retries & 3-State Circuit Breaker**: Per-team routing (`cheapest`, `fastest`, `best_quality`), exponential backoff + jitter (`max 2 retries`), automatic fallback on `429`/`5xx`/timeouts/chaos, 3-state circuit breaker (`CLOSED`/`OPEN`/`HALF_OPEN`: 5 failures in 30s → OPEN for 20s → 1 probe). Includes `DEPRECATED_MODEL_ALIASES` redirecting legacy names (`llama-3.1-8b-instant`, `gemini-2.5-flash`) to active models.
- [x] **M3 — Budgets & Per-Key Rate Limits**: Redis sliding-window RPM limiter (in-memory deque fallback), INR pricing table per 1K tokens, atomic post-completion ₹ cost deduction (`spent_inr = spent_inr + cost`), and OpenAI-style HTTP `429` (`rate_limit_exceeded` / `budget_exceeded`).
- [x] **M4 — Team-Isolated Semantic Cache**: Cosine similarity cache (`θ=0.92`, TTL `3600s`) isolated by `(team_id, embedding_backend, format_signature)`. Never caches `tools`, tool history, `tool_calls`, or `no_cache` prompts. Uses Gemini `text-embedding-004` with local hashed 256-dim fallback, storing in PostgreSQL `pgvector` or in-memory cosine store.
- [x] **M5 — Guardrails**: Indian PII redaction before LLM calls, cache, and logs (**Aadhaar → PAN → Email → Indian Phone**), blocked-topics policy (`HTTP 400`, checks **only the latest `user` message** to prevent conversation poisoning), and JSON / JSON-Schema validation with 1 auto-repair retry.
- [x] **M6 — Prompt Registry & Tool-Aware Eval Runner**: Versioned prompts (`{{variable}}`), live zero-redeploy promotion (`POST /api/admin/prompts/{id}/promote`), and background v1 vs v2 eval job across `gemini` & `groq` on accuracy, latency, and ₹ cost with a **2-turn mock `lookup_order` tool loop** so tool-first prompts (like v2) are evaluated fairly.
- [x] **M7 — Async Trace Pipeline & Admin API**: `Gateway -> Redis List / asyncio.Queue -> Background TraceWorker (batch ≤ 25) -> Postgres/SQLite` (never blocks hot path), p50/p95 latency metrics, spend by team, and paginated filterable traces.
- [x] **M8 — Reference Refund-Resolution Agent**: Tool-calling agent (`lookup_order`, `issue_refund`, `escalate_to_human`) over 5 seeded mock orders (`TMT-1001`..`TMT-1005`), routed **100% through `POST /v1/chat/completions`** using the live active prompt version.
- [x] **G1 — Next.js 14 Admin UI + Agent Chat**: Sleek dark/light dashboard with 5 tabs (**Overview**, **Teams & Policies**, **Prompts & Evals**, **Traces Explorer**, **Refund Agent Demo** with live Mock Orders DB panel and **View Trace →** deep-link).

### Extra Production Features
- [x] **Simulate Outage / Restore Provider Toggle**: Per-provider chaos control (`POST /admin/providers/{provider}/outage`) on the Overview tab that locks a provider's circuit breaker `OPEN` (`simulated_outage=true`) so traffic automatically fails over to the healthy provider until restored.
- [x] **Total Money Saved (₹) Savings Calculator**: Real savings breakdown in `GET /api/admin/metrics` comparing actual gateway spend against a baseline premium model (`gemini-2.5-pro`) with no caching — exposing `savings_from_cache_inr`, `savings_from_routing_inr`, `total_saved_inr`, and `savings_percent`.
- [x] **Shadow Mode / Live A/B Traffic Comparison**: `POST/GET /admin/shadow-mode` asynchronously mirrors live PII-redacted requests (`asyncio.create_task`, zero extra user latency) to a shadow provider (`groq` or `gemini`) and tracks latency, ₹ cost, and winner (`Primary Faster` / `Shadow Faster`).
- [x] **Dashboard Polish**: Crisp visibility-aware **5s live auto-refresh**, synchronized **Refresh** button with spin feedback, **Export CSV** in Traces Explorer, and **Clear Chat** in Refund Agent Demo.

---

## Tech Stack

| Layer | Technology |
| --- | --- |
| **Backend (`/backend`)** | Python 3.11, FastAPI (async), SQLAlchemy 2.0 (`asyncpg` / `aiosqlite`), Pydantic v2, `httpx`, `jsonschema` |
| **Database** | PostgreSQL with `pgvector` (Docker / Supabase / Neon) + automatic zero-dep SQLite dev fallback |
| **Cache / Queue / Limits** | Redis (Upstash-compatible) + automatic in-memory fallback (`asyncio.Queue`, sliding window deques, KV dict) |
| **LLM Providers** | Google Gemini (`gemini-3.5-flash-lite` + `text-embedding-004`) & Groq (`llama-3.3-70b-versatile`) via OpenAI-compatible REST |
| **Frontend (`/frontend`)** | Next.js 14 (App Router), TypeScript, Tailwind CSS, Lucide Icons |
| **Deployment** | Render (`render.yaml` / `backend/Dockerfile`) + Vercel (`frontend/`) |

---

## Monorepo Structure

```text
tomato-ai-platform/
├── backend/
│   ├── app/
│   │   ├── main.py               # FastAPI app, lifespan, CORS, /health, /admin/providers/*/outage, /admin/shadow-mode
│   │   ├── config.py             # Typed Pydantic settings (.env)
│   │   ├── database.py           # Async SQLAlchemy (Postgres/pgvector + SQLite)
│   │   ├── models.py             # ORM models (Team, ApiKey, RoutingPolicy, PromptVersion, Trace, EvalRun, MockOrder)
│   │   ├── schemas.py            # Pydantic v2 schemas
│   │   ├── security.py           # API key generation (tmt_...), SHA-256 auth
│   │   ├── state.py              # Redis wrapper w/ automatic in-memory fallback
│   │   ├── providers.py          # Async Gemini & Groq adapters, DEPRECATED_MODEL_ALIASES
│   │   ├── services/
│   │   │   ├── router.py         # M2: routing, retries, backoff, 3-state circuit breaker, force_outage()
│   │   │   ├── limits.py         # M3: per-key RPM + ₹/token budgets
│   │   │   ├── semantic_cache.py # M4: team-isolated pgvector/memory semantic cache
│   │   │   ├── guardrails.py     # M5: PII redaction, latest-msg blocked topics, JSON repair
│   │   │   ├── eval_runner.py    # M6: background v1 vs v2 eval job w/ mock lookup_order tool loop
│   │   │   ├── tracer.py         # M7: async background TraceWorker (batch ≤ 25)
│   │   │   ├── refund_agent.py   # M8: tool-calling refund-resolution agent
│   │   │   ├── shadow_mode.py    # Live A/B Shadow Mode comparison service
│   │   │   └── seed.py           # Startup seed (teams, prompts v1/v2, TMT-1001..1005)
│   │   └── routes/
│   │       ├── gateway.py        # POST /v1/chat/completions
│   │       ├── eval_hooks.py     # POST /api/eval/team, GET /api/eval/providers
│   │       ├── admin.py          # /api/admin/metrics (incl. INR savings), traces, teams, keys, orders
│   │       ├── prompts.py        # /api/admin/prompts, promote, evals
│   │       └── agent.py          # POST /api/agent/chat, POST /api/agent/cache-demo
│   ├── Dockerfile                # Production container (Render/Railway/Docker)
│   ├── .dockerignore
│   ├── requirements.txt
│   └── .env.example
├── frontend/                     # Next.js 14 (App Router) + Tailwind CSS + Lucide Icons
│   ├── src/app/                  # layout.tsx, globals.css, page.tsx
│   ├── src/components/           # DashboardShell, OverviewTab, TeamsTab, PromptsEvalsTab, ShadowModeCard, TracesTab, AgentChatTab
│   ├── src/lib/                  # api.ts, types.ts
│   ├── package.json
│   └── .env.local.example
├── ARCHITECTURE.md
├── render.yaml
└── README.md
```

---

## Local Setup & Run Commands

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

Edit `backend/.env` with your keys (never commit `.env`), then start the API server:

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

## Environment Variables

| Variable | Required | Default | Purpose |
| --- | --- | --- | --- |
| `GEMINI_API_KEY` | Yes* | — | Google AI Studio key for `gemini` provider & `text-embedding-004` |
| `GEMINI_MODEL` | No | `gemini-3.5-flash-lite` | Active Gemini chat model |
| `GROQ_API_KEY` | Yes* | — | Groq Console key for `groq` provider |
| `GROQ_MODEL` | No | `llama-3.3-70b-versatile` | Active Groq chat model |
| `ENABLE_EVAL_HOOKS` | Eval | `true` | Enables `POST /api/eval/team` and `GET /api/eval/providers` |
| `DATABASE_URL` | No | `sqlite+aiosqlite:///./tomato_dev.db` | SQLite locally; `postgresql+asyncpg://...` (or `postgresql://...`) on Docker/Supabase/Neon |
| `REDIS_URL` | No | unset (in-memory fallback) | Upstash or local Redis URL for distributed RPM/CB/trace queue |
| `USD_TO_INR_RATE` | No | `84.0` | Conversion rate used for ₹ cost accounting & INR Savings Calculator |
| `SEMANTIC_CACHE_SIMILARITY_THRESHOLD` | No | `0.92` | Cosine similarity cutoff for cache HIT |
| `SEMANTIC_CACHE_TTL_SECONDS` | No | `3600` | TTL for semantic cache entries |
| `CIRCUIT_BREAKER_FAILURE_THRESHOLD` | No | `5` | Consecutive failures within 30s to open circuit |
| `CIRCUIT_BREAKER_RECOVERY_SECONDS` | No | `20` | Cooldown duration before transitioning `OPEN → HALF_OPEN` |
| `CORS_ORIGINS` | No | `http://localhost:3000,...` | Configured in `.env` (note: `main.py` sets `allow_origins=["*"]` with `allow_credentials=False` for seamless Vercel cross-origin access) |
| `NEXT_PUBLIC_API_URL` | Frontend | `http://localhost:8000` | Backend gateway URL consumed by Next.js |

*\*Configure at least one provider key; configure both for real cross-provider fallback and Shadow Mode.*

---

## API Endpoints & Required Eval Test Hooks

### Exact Required Contract
| Method & Path / Header | Description |
| --- | --- |
| `POST /v1/chat/completions` | OpenAI-compatible gateway (`messages`, `model`, `stream`, `tools`, `tool_choice`, `temperature`, `response_format`). Auth: `Authorization: Bearer <api_key>`. `model="auto"` routes using team policy (`cheapest`/`fastest`/`best_quality`). |
| `X-Tomato-Chaos: fail-provider=<name>` | Per-request chaos header treating `<name>` (`gemini` or `groq`) as failing and automatically falling back to the other provider without mutating shared circuit breaker state. |
| `POST /api/eval/team` | Enabled when `ENABLE_EVAL_HOOKS=true`. Accepts optional JSON `{"rpm": 60, "budget_inr": 500, "blocked_topics": ["politics"]}` (or empty body/`{}`) and returns `{"api_key": "tmt_...", "team_id": "..."}` (`201 Created`). |
| `GET /api/eval/providers` | Enabled when `ENABLE_EVAL_HOOKS=true`. Returns `{"providers": ["gemini", "groq"]}` (exact names accepted by `X-Tomato-Chaos`). |
| `GET /health` | Service health, DB dialect/status, Redis/memory mode, configured providers, circuit breakers, and cache stats. |

### Control Plane, Agent & Extra Endpoints
| Method & Path | Description |
| --- | --- |
| `POST /admin/providers/{provider}/outage` | Body `{"enabled": true\|false}` — forces circuit breaker `OPEN` (simulated outage) or resets it `CLOSED`. |
| `POST /admin/shadow-mode` & `GET /admin/shadow-mode` | Configure live A/B Shadow Mode (`{"enabled": true\|false, "shadow_provider": "groq"\|"gemini"}`) and inspect comparison records. |
| `GET /api/admin/metrics` | Returns `total_requests`, `p50_latency_ms`, `p95_latency_ms`, `error_rate`, `cache_hit_rate`, `total_spend_inr`, INR savings (`savings_from_cache_inr`, `savings_from_routing_inr`, `total_saved_inr`, `savings_percent`), `spend_by_team`, and `circuit_breakers`. |
| `GET /api/admin/traces` | Paginated recent traces (`limit`, `offset`, `team_id`, `provider`, `request_id`, `cache_hit`). |
| `GET/POST/PATCH /api/admin/teams` | Manage teams, budgets, RPM limits, routing policies, and blocked topics (+ `POST /api/admin/teams/{id}/keys`). |
| `GET /api/admin/orders` | List seeded mock Tomato orders (`TMT-1001`..`TMT-1005`) and live refund statuses. |
| `GET/POST/PATCH /api/admin/prompts` | Versioned prompt registry (+ `POST /api/admin/prompts/{id}/promote` for live zero-redeploy switching). |
| `POST /api/admin/evals/run` & `GET /api/admin/evals/runs` | Background Prompt v1 vs v2 evaluation runner (5-case dataset, 2-turn mock `lookup_order` tool loop). |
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

# 6. PII redaction check (phone, email, Aadhaar, PAN)
curl -i -X POST http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model": "auto", "messages": [{"role": "user", "content": "Call 9876543210, email user@example.com, Aadhaar 1234 5678 9012, PAN ABCDE1234F"}]}'

# 7. Blocked-topic guardrail (expects HTTP 400 content_policy_violation)
curl -i -X POST http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model": "auto", "messages": [{"role": "user", "content": "Let us discuss politics."}]}'

# 8. Simulated Outage toggle & Shadow Mode
curl -X POST http://localhost:8000/admin/providers/groq/outage \
  -H "Content-Type: application/json" -d '{"enabled": true}'
curl -X POST http://localhost:8000/admin/providers/groq/outage \
  -H "Content-Type: application/json" -d '{"enabled": false}'
curl -X POST http://localhost:8000/admin/shadow-mode \
  -H "Content-Type: application/json" -d '{"enabled": true, "shadow_provider": "gemini"}'

# 9. Reference Refund-Resolution Agent (tool calling via gateway)
curl -X POST http://localhost:8000/api/agent/chat \
  -H "Content-Type: application/json" \
  -d '{"message": "Order TMT-1001 was 90 minutes late, please refund me. My phone is 9876543210."}'

# 10. Admin metrics (includes INR Savings Calculator)
curl http://localhost:8000/api/admin/metrics
```

---

## Deployment

- **Backend (Render / Docker):** Connect this repo on Render; [render.yaml](./render.yaml) deploys `/backend` running `uvicorn app.main:app --host 0.0.0.0 --port $PORT` (also packaged in [backend/Dockerfile](./backend/Dockerfile)). Set `GEMINI_API_KEY`, `GROQ_API_KEY`, `DATABASE_URL`, `REDIS_URL`, and `ENABLE_EVAL_HOOKS=true`.
- **Frontend (Vercel):** Import the repo in Vercel with **Root Directory** set to `frontend` and set `NEXT_PUBLIC_API_URL=https://<your-backend-url>`.

---

## AI Usage Log

This project was built with **Google Antigravity** as an AI coding assistant across the monorepo scaffold, modular FastAPI gateway/services, Next.js 14 Admin UI, and documentation. All architectural decisions—hot-path isolation, pre-stream SSE failover, 3-state circuit breaker thresholds, tenant-isolated semantic caching, Indian PII redaction ordering, latest-message-only blocked-topic enforcement, atomic INR spend accounting, tool-aware eval runner, Shadow Mode A/B comparisons, and gateway-only agent tool calling—were reviewed and understood end to end.
