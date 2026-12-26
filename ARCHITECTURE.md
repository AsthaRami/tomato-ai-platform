# Tomato AI Platform — System Architecture

This document describes the architecture, runtime boundaries, resilience patterns, data model, and scaling trade-offs of **Tomato AI Platform** — an OpenAI-compatible internal LLM Gateway built for the **AccioJob India AI Open (AI Engineer • Scale track)**.

---

## 1. System Architecture Diagram (Mermaid)

```mermaid
flowchart TD
    Teams["Product Teams (40+ Apps) / OpenAI SDK"] -->|"POST /v1/chat/completions\nBearer tmt_..."| GW
    Agent["Refund-Resolution Agent (M8)\nPOST /api/agent/chat"] -->|"In-process ASGITransport\nPOST /v1/chat/completions"| GW
    Eval["Eval Runner (M6)\nv1 vs v2 + Mock lookup_order"] -->|"In-process ASGITransport\nPOST /v1/chat/completions"| GW

    subgraph GW["FastAPI Data Plane — Hot Path (backend/app/routes/gateway.py)"]
        A1["1. Auth (SHA-256 API Key)"] --> A2["2. Per-Key RPM & INR Budget (M3)\n429 on exceed"]
        A2 --> A3["3. Blocked Topics (M5)\nLatest user msg only -> 400"]
        A3 --> A4["4. Indian PII Redaction (M5)\nAadhaar -> PAN -> Email -> Phone"]
        A4 --> A5["5. Semantic Cache Lookup (M4)\nteam_id + backend + format_sig"]
        A5 -->|"MISS"| A6["6. SmartRouter + 3-State Circuit Breaker (M2)\nRetries w/ backoff + X-Tomato-Chaos"]
        A6 --> A7["7. JSON / Schema Repair (M5)\n1 auto-repair retry"]
        A7 --> A8["8. Atomic INR Spend Update + Cache Store"]
        A5 -->|"HIT (~1ms, Rs 0)"| A9["9. Non-Blocking Trace Enqueue"]
        A8 --> A9
    end

    A6 -->|"OpenAI-compat REST"| Gemini["Google Gemini\ngemini-3.5-flash-lite\n+ text-embedding-004"]
    A6 -->|"OpenAI-compat REST"| Groq["Groq\nllama-3.3-70b-versatile"]

    A8 -.->|"Fire-and-forget asyncio.create_task\n(0ms extra latency)"| Shadow["Shadow Mode (A/B)\nPOST/GET /admin/shadow-mode"]
    Shadow -.-> Gemini
    Shadow -.-> Groq

    A2 <--> Redis["Redis (Upstash-compatible)\n+ Automatic In-Memory Fallback\n• RPM Sliding Windows\n• Circuit Breaker State\n• Trace Queue List"]
    A6 <--> Redis
    A9 -->|"RPUSH / put_nowait"| Redis

    Redis -->|"BLPOP / batch <= 25"| Worker["Async TraceWorker (M7)\nbackend/app/services/tracer.py"]
    Worker -->|"Batched INSERT\n(PII re-redacted)"| DB[("PostgreSQL + pgvector\n(SQLite Local Fallback)\nTeams • Keys • Policies • Prompts\nTraces • EvalRuns • MockOrders\nsemantic_cache_entries")]
    A5 -.->|"Cosine >= 0.92"| DB
    A8 -->|"Atomic spent_inr +"| DB

    UI["Next.js 14 Admin UI (G1)\nOverview • Teams • Prompts & Evals\nTraces Explorer • Refund Agent Demo"] <-->|"REST (5s live refresh)\n+ Simulate Outage + Export CSV"| Admin["Control Plane APIs\n/api/admin/metrics (+ INR Savings)\n/api/admin/traces • /teams • /prompts\n/admin/providers/*/outage"]
    Admin <--> DB
    Admin <--> Redis
    Admin <--> Shadow
```

---

## 2. ASCII System Overview

```text
+----------------------------------+         +------------------------------------------+
|     Product Teams (40+ apps)     |         |       Control Plane / Admin UI (G1)      |
|   OpenAI SDK / curl / Clients    |         |  Next.js 14 (App Router) + Tailwind CSS  |
+----------------+-----------------+         |  Overview (INR Savings + Outage Toggle)  |
                 | Bearer tmt_...            |  Teams | Prompts & Shadow | Traces | Agent |
                 v                           +---------------------+--------------------+
+---------------------------------------------------------------------------------------+
|                          FastAPI Application  (/backend/app)                          |
|                                                                                       |
|  +--------------------------- DATA PLANE (HOT PATH) --------------------------------+ |
|  |  POST /v1/chat/completions                                                       | |
|  |    [1] Auth -> [2] RPM & ₹ Budget (429) -> [3] Blocked Topics (400, latest msg)  | |
|  |    [4] PII Redaction (Aadhaar -> PAN -> Email -> Phone)                          | |
|  |    [5] Semantic Cache Lookup (team_id, backend, format_sig, θ=0.92)              | |
|  |    [6] SmartRouter + 3-State Circuit Breaker + Chaos / Simulated Outage (M2)     | |
|  |    [7] JSON / Schema Validation + 1 Auto-Repair Retry (M5)                       | |
|  |    [8] Atomic ₹ Spend Update + Cache Store + Optional Shadow Mode Task           | |
|  |    [9] Non-blocking Trace Enqueue (RPUSH / put_nowait) ---> [Return Response]    | |
|  +----------+----------------------------+---------------------------+--------------+ |
|             |                            |                           |                |
|  +----------v--------------+  +----------v--------------+  +---------v--------------+ |
|  |  Control Plane APIs     |  | Reference App (M8)      |  | Eval Runner (M6)       | |
|  |  /api/admin/metrics     |  | POST /api/agent/chat    |  | POST /api/admin/evals  | |
|  |  /api/admin/traces      |  | Tools: lookup_order,    |  | 5 cases, v1 vs v2 on   | |
|  |  /admin/shadow-mode     |  | issue_refund, escalate  |  | gemini & groq + mock   | |
|  |  /admin/providers/*/out |  | (live active prompt)    |  | lookup_order loop      | |
|  +-------------------------+  +-------------------------+  +------------------------+ |
+--------------+----------------------------+---------------------------+---------------+
               |                            |                           |
               v                            v                           v
+--------------------------+  +--------------------------+  +---------------------------+
|      LLM Providers       |  |  Redis (Upstash-compat)  |  |  PostgreSQL (+ pgvector)  |
|  1. Google Gemini API    |  |  (In-memory fallback)    |  |  (SQLite dev fallback)    |
|     gemini-3.5-flash-lite|  |  - RPM sliding windows   |  |  - teams, api_keys        |
|     + text-embedding-004 |  |  - Circuit breaker state |  |  - routing_policies       |
|  2. Groq API             |  |  - Trace queue list      |  |  - prompt_versions        |
|     llama-3.3-70b-versatile |  +------------+-------------+  |  - traces (async writes)  |
+--------------------------+               | BLPOP / get()  |  - eval_runs, mock_orders |
                                           v                |  - semantic_cache_entries |
                              +--------------------------+  +-------------^-------------+
                              | Async TraceWorker (M7)   |----------------+
                              | Batched INSERT (<= 25)   |  PII re-redacted
                              +--------------------------+
```

---

## 3. Hot Path vs. Async Background Work

### Synchronous Hot Path (`POST /v1/chat/completions`)
The client waits **only** for:
1. **Authentication** — SHA-256 hash lookup on `api_keys` joined with `teams` and `routing_policies`.
2. **Quota & Policy Enforcement** — Redis sliding-window RPM check (`ZREMRANGEBYSCORE` / `ZCARD` / `ZADD`), fresh `spent_inr < budget_inr` check, and blocked-topic check against **only the latest `user` message** (prevents historical blocked messages from poisoning subsequent normal turns).
3. **PII Redaction** — In-process regex masking (`Aadhaar -> PAN -> Email -> Indian Phone`) applied before LLM calls, caching, and logs.
4. **Semantic Cache Lookup** — Team-isolated cosine lookup (bypassed for `tools`, tool history, or `no_cache`).
5. **Upstream LLM Call** — `SmartRouter` with circuit breaker, exponential backoff retries, pre-stream SSE failover, cross-provider fallback, and optional 1-shot JSON repair retry.
6. **Atomic Spend Deduction** — Single `UPDATE teams SET spent_inr = spent_inr + :cost WHERE id = :team_id`.
7. **Fire-and-Forget Trace Enqueue** — `RPUSH` to Redis (or `asyncio.Queue.put_nowait()` in memory fallback; drops oldest if full so the hot path never blocks).

### Asynchronous Background Work
- **TraceWorker (`app/services/tracer.py`)**: Background `asyncio.Task` draining up to `25` events per batch into `traces` with defense-in-depth PII redaction. Flushes remaining items on shutdown.
- **Shadow Mode (`app/services/shadow_mode.py`)**: When enabled, schedules `asyncio.create_task` after primary completion to mirror the already PII-redacted prompt to the shadow provider (`groq`/`gemini`), recording latency, ₹ cost, and winner (`Primary Faster` / `Shadow Faster`) with **zero added user latency**.
- **Eval Runner (`app/services/eval_runner.py`)**: Background `asyncio.create_task` comparing Prompt v1 vs v2 across `gemini` and `groq` over 5 seeded refund QA cases using a **2-turn mock `lookup_order` tool loop** (plus inline JSON tool-intent detection so tool-first prompts like v2 are never falsely scored 0%).
- **Streaming Cleanup**: For `stream: true`, cost deduction, cache storage, Shadow Mode scheduling, and trace enqueueing run inside the generator's `finally` block using a fresh `AsyncSessionLocal()`.

---

## 4. Circuit Breaker State Machine (`app/services/router.py`)

Each provider (`gemini`, `groq`) has an independent 3-state circuit breaker persisted in Redis (`tomato:cb:{provider}`) with in-memory fallback.

```mermaid
stateDiagram-v2
    [*] --> CLOSED
    CLOSED --> OPEN : 5 consecutive failures in 30s
    CLOSED --> OPEN : Admin Simulate Outage (locked OPEN)
    OPEN --> HALF_OPEN : 20s cooldown elapsed (if not simulated)
    OPEN --> CLOSED : Admin Restore Provider
    HALF_OPEN --> CLOSED : 1 probe succeeds
    HALF_OPEN --> OPEN : 1 probe fails (fresh 20s cooldown)
```

| Parameter | Default | Description |
| --- | --- | --- |
| `failure_threshold` | `5` | Consecutive exhausted request failures within the window required to open the circuit. |
| `window_seconds` | `30s` | Sliding lookback window for counting failures. |
| `recovery_seconds` | `20s` | Cooldown spent in `OPEN` before transitioning to `HALF_OPEN`. |
| `half_open_probes` | `1` | Strictly 1 probe allowed concurrently (`probe_in_flight=true`, no retries). |
| Retries per provider | `2` | Exponential backoff (`0.25s`, `0.50s`, cap `2.0s`) + jitter on `429`, `5xx`, and timeouts. |

- **Chaos header isolation:** `X-Tomato-Chaos: fail-provider=<name>` short-circuits only that request without mutating shared circuit breaker state.
- **Simulated Outage toggle:** `POST /admin/providers/{provider}/outage` sets `simulated_outage=true` and locks the circuit `OPEN` until restored, letting judges demo live failover directly from the UI.

---

## 5. Semantic Cache Isolation Strategy (`app/services/semantic_cache.py`)

Every lookup and store is isolated by **three keys**:
1. **`team_id`** — Prevents cross-tenant cache leakage.
2. **`embedding_backend`** — Prevents comparing Gemini `text-embedding-004` (768-dim) vectors against local hashed TF/bigram fallback vectors (256-dim).
3. **`format_signature`** — SHA-256 hash of `response_format` so JSON/schema requests never receive plain-text cached responses.

**Bypass rules (never cached):** non-empty `tools`, `role: "tool"` / `tool_calls` history, `tool_calls` responses, `no_cache` system prompts, or `X-Tomato-Cache-Control: no-cache`.

---

## 6. Data Model Summary (`app/models.py`)

| Model / Table | Purpose | Key Columns |
| --- | --- | --- |
| `Team` (`teams`) | Team identity, quotas & guardrails | `id`, `name`, `slug`, `rpm_limit`, `budget_inr`, `spent_inr`, `blocked_topics`, `is_eval_team` |
| `ApiKey` (`api_keys`) | Hashed bearer keys (`tmt_...`) | `id`, `team_id` (FK), `label`, `key_prefix`, `key_hash` (SHA-256), `is_active`, `last_used_at` |
| `RoutingPolicy` (`routing_policies`) | Per-team routing & overrides | `id`, `team_id` (FK unique), `strategy`, optional provider/model overrides, `extra_config` |
| `PromptVersion` (`prompt_versions`) | Versioned prompt registry | `id`, `team_id` (FK), `name`, `version`, `system_prompt`, `user_template`, `temperature`, `is_active` |
| `Trace` (`traces`) | Async observability record | `id`, `request_id`, `team_id`, `provider`, `resolved_model`, tokens, `cost_inr`, `latency_ms`, `cache_hit`, `fallback_used`, `pii_redacted_count`, `guardrail_blocked`, redacted previews |
| `EvalRun` (`eval_runs`) | Prompt v1 vs v2 benchmark runs | `id`, `name`, `status`, `prompt_v1_id`, `prompt_v2_id`, `models_compared`, `summary_metrics`, `case_results` |
| `MockOrder` (`mock_orders`) | Refund Agent mock orders DB | `id`, `order_number`, `customer_name`, `restaurant_name`, `items`, `total_amount_inr`, `status`, `refund_eligible`, `refund_status`, `refund_amount_inr` |
| `semantic_cache_entries` | Optional `pgvector` cache table | `id`, `team_id`, `embedding_backend`, `format_signature`, `embedding_vec vector(768)`, `response_json`, `expires_at` |

---

## 7. INR Savings Calculator (`app/routes/admin.py`)

`GET /api/admin/metrics` computes real estimated savings against a baseline premium model (`gemini-2.5-pro`: ₹0.105/1K input, ₹0.840/1K output at ₹84/USD) with zero caching:
- `savings_from_cache_inr`: Baseline cost avoided on successful `cache_hit=True` requests.
- `savings_from_routing_inr`: `max(0, baseline_cost - actual_cost)` across non-cached completions routed to `gemini-3.5-flash-lite` or `llama-3.3-70b-versatile`.
- `total_saved_inr` & `savings_percent`: Displayed live on the Overview dashboard beside Total Spend.

---

## 8. Trade-offs & What Breaks First at 10× Traffic

| Decision | Upside | Trade-off |
| --- | --- | --- |
| **In-memory fallback for Redis/cache** | Zero-friction local dev & blip resilience | Per-process state (not shared across multiple replicas). |
| **Atomic DB `spent_inr` on hot path** | Prevents budget overrun race conditions | Adds 1 short write tx per non-cached LLM completion. |
| **Regex-based Indian PII redaction** | <0.2ms, deterministic, zero external calls | Can miss obfuscated/spelled-out PII. |
| **In-process `TraceWorker` & `ShadowMode`** | Simple single-container deployment | Shares CPU/event loop with FastAPI under heavy load. |

### Scaling Fixes at 10× Traffic
1. **DB row-lock contention on `spent_inr` & `last_used_at` (breaks first):** Buffer spend deltas in Redis `INCRBYFLOAT` and flush to Postgres every 5–10s; throttle `last_used_at` writes.
2. **`GET /api/admin/metrics` full-table scan on `traces`:** Replace Python-side percentiles with Postgres `percentile_cont(0.5/0.95)` + materialized roll-up tables (or ClickHouse).
3. **In-process `TraceWorker`:** Extract into a dedicated worker deployment consuming from Redis Streams with consumer groups + DLQ.
4. **Sync embedding call on cache miss:** Add an L1 Redis exact-hash cache ahead of L2 `pgvector` HNSW index.
5. **Single-process `asyncio.Lock` for `HALF_OPEN` probe:** Replace with an atomic Redis Lua script across replicas.
