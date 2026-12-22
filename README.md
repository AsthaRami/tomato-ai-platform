# Tomato AI Platform

A production-grade, OpenAI-compatible internal LLM Gateway built for the **AccioJob India AI Open (AI Engineer • Scale track)**.

Tomato AI Platform sits between product teams and multiple LLM providers (`gemini` and `groq`), providing unified routing, automatic cross-provider failover, chaos testing hooks, SSE streaming, tool-call pass-through, and foundations for budgets, rate limits, PII guardrails, semantic caching, async tracing, and prompt evaluations.

---

## Monorepo Structure

```text
tomato-ai-platform/
├── backend/
│   ├── app/
│   │   ├── main.py              # FastAPI app, lifespan, CORS, /health
│   │   ├── config.py            # Typed Pydantic settings (.env)
│   │   ├── database.py          # Async SQLAlchemy engine (Postgres/pgvector + SQLite)
│   │   ├── models.py            # ORM models (Team, ApiKey, RoutingPolicy, PromptVersion, Trace, EvalRun, MockOrder)
│   │   ├── schemas.py           # Pydantic v2 request/response schemas
│   │   ├── security.py          # API key generation (tmt_...), hashing, Bearer auth
│   │   ├── state.py             # Redis wrapper with automatic in-memory fallback
│   │   ├── providers.py         # Async Gemini & Groq adapters, routing, chaos parser
│   │   └── routes/
│   │       ├── gateway.py       # POST /v1/chat/completions
│   │       └── eval_hooks.py    # POST /api/eval/team, GET /api/eval/providers
│   ├── requirements.txt
│   └── .env.example
├── frontend/                    # Next.js 14 (App Router) + Tailwind CSS + Lucide Admin UI
│   ├── src/app/                 # Layout, styles, dashboard entry
│   ├── src/components/          # Overview, Teams, Prompts & Evals, Traces, Refund Agent tabs
│   ├── src/lib/                 # Typed API client & TypeScript types
│   └── .env.local.example
└── README.md
```

---

## Quick Start (Full Stack: Backend + Admin UI)

### Frontend (Next.js 14 Dashboard — G1)

```bash
cd frontend
Copy-Item .env.local.example .env.local   # macOS/Linux: cp .env.local.example .env.local
npm install
npm run dev
```

Open `http://localhost:3000` to access all 5 tabs: **Overview**, **Teams & Policies**, **Prompts & Evals**, **Traces Explorer**, and **Refund Agent Demo**.

---

## Quick Start (Backend — M1–M8)

### 1. Create a virtual environment & install dependencies

```bash
cd backend
python -m venv .venv
# Windows (PowerShell):
.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

pip install -r requirements.txt
```

### 2. Configure environment variables

```bash
# Windows (PowerShell):
Copy-Item .env.example .env
# macOS / Linux:
# cp .env.example .env
```

Edit `backend/.env` and add your real keys:
- `GEMINI_API_KEY` — Google AI Studio API key
- `GROQ_API_KEY` — Groq Console API key
- `ENABLE_EVAL_HOOKS=true` — enables `/api/eval/team` and `/api/eval/providers`

By default, `DATABASE_URL` uses local SQLite (`sqlite+aiosqlite:///./tomato_dev.db`) and Redis automatically falls back to in-memory storage if `REDIS_URL` is not set—so you can run and test immediately with zero Docker setup. For PostgreSQL (Docker / Supabase / Neon), simply uncomment and set `DATABASE_URL`.

### 3. Run the Gateway

```bash
uvicorn app.main:app --reload --port 8000
```

Interactive OpenAPI docs are available at `http://localhost:8000/docs`.

---

## API Contract & Verification

### 1. Health Check
```bash
curl http://localhost:8000/health
```

### 2. List Chaos-Compatible Providers (`ENABLE_EVAL_HOOKS=true`)
```bash
curl http://localhost:8000/api/eval/providers
# -> {"providers":["gemini","groq"]}
```

### 3. Provision an Eval Team + API Key (`ENABLE_EVAL_HOOKS=true`)
```bash
curl -X POST http://localhost:8000/api/eval/team \
  -H "Content-Type: application/json" \
  -d '{"rpm": 60, "budget_inr": 500, "blocked_topics": ["politics"]}'
# -> {"api_key":"tmt_...","team_id":"..."}
```

### 4. Non-Streaming Chat Completion (Auto Routing)
```bash
curl -X POST http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer tmt_YOUR_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "auto",
    "messages": [{"role": "user", "content": "Say hello in one sentence."}]
  }'
```

### 5. Streaming Chat Completion (SSE ending with `data: [DONE]`)
```bash
curl -N -X POST http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer tmt_YOUR_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "auto",
    "stream": true,
    "messages": [{"role": "user", "content": "Count from 1 to 5."}]
  }'
```

### 6. Chaos Failover Test
Force `gemini` to fail and verify automatic fallback to `groq` (or vice versa):
```bash
curl -i -X POST http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer tmt_YOUR_KEY" \
  -H "X-Tomato-Chaos: fail-provider=gemini" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "gemini-2.5-flash",
    "messages": [{"role": "user", "content": "Confirm you responded via fallback."}]
  }'
```
Inspect response headers:
- `X-Tomato-Provider: groq`
- `X-Tomato-Fallback-Used: true`
- `X-Tomato-Chaos-Triggered: true`

### 7. Tool Calling Pass-Through
Standard OpenAI `tools` and `tool_choice` fields are forwarded directly to the active provider, preserving `tool_calls` in both non-streaming and streaming responses.

```bash
curl -X POST http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer tmt_YOUR_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "auto",
    "messages": [{"role": "user", "content": "Check status of order TMT-1001"}],
    "tools": [{
      "type": "function",
      "function": {
        "name": "get_order_status",
        "description": "Look up a Tomato food order by ID",
        "parameters": {
          "type": "object",
          "properties": {"order_id": {"type": "string"}},
          "required": ["order_id"]
        }
      }
    }],
    "tool_choice": "auto"
  }'
```
