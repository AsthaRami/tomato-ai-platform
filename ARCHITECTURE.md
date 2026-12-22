# Tomato AI Platform — System Architecture

This document describes the architecture, runtime boundaries, resilience patterns, data model, and scaling trade-offs of **Tomato AI Platform** — an OpenAI-compatible internal LLM Gateway built for the **AccioJob India AI Open (AI Engineer • Scale track)**.

---

## 1. High-Level System Architecture

```text
+----------------------------------+         +------------------------------------------+
|     Product Teams (40+ apps)     |         |       Control Plane / Admin UI (G1)      |
|   OpenAI SDK / curl / Clients    |         |  Next.js 14 (App Router) + Tailwind CSS  |
+----------------+-----------------+         |  Overview | Teams | Prompts | Traces     |
                 |                           |  Refund Agent Demo Chat                  |
                 | Authorization:            +---------------------+--------------------+
                 | Bearer tmt_...                                  | REST (JSON)
                 v                                                 v
+---------------------------------------------------------------------------------------+
|                          FastAPI Application  (/backend/app)                          |
|                                                                                       |
|  +--------------------------- DATA PLANE (HOT PATH) --------------------------------+ |
|  |  POST /v1/chat/completions                                                       | |
|  |    [1] Auth (SHA-256 key lookup + eager policy load)                             | |
|  |    [2] Limits & Budget (M3: sliding-window RPM + ₹ INR budget -> HTTP 429)       | |
|  |    [3] Blocked Topics (M5: team policy check -> HTTP 400)                        | |
|  |    [4] PII Redaction (M5: Aadhaar, PAN, Email, Indian Phone masked)              | |
|  |    [5] Semantic Cache Lookup (M4: team-isolated cosine match, θ=0.92)            | |
|  |    [6] SmartRouter + 3-State Circuit Breaker + Chaos Hook (M2)                   | |
|  |        - Retries w/ exp. backoff + jitter (max 2 retries on 429/5xx/timeout)     | |
|  |        - Pre-stream validation for SSE failover before emitting bytes            | |
|  |    [7] JSON / JSON-Schema Validation + 1 Auto-Repair Retry (M5)                  | |
|  |    [8] Cost Accounting (atomic spent_inr update) + Cache Store                   | |
|  |    [9] Non-blocking Trace Enqueue (RPUSH / put_nowait) ---> [Return Response]    | |
|  +----------+----------------------------+---------------------------+--------------+ |
|             |                            |                           |                |
|             | (only on cache MISS)       | (in-process ASGI loop)    |                |
|             |                            |                           |                |
|  +----------v--------------+  +----------v--------------+  +---------v--------------+ |
|  |  Control Plane APIs     |  | Reference App (M8)      |  | Eval Runner (M6)       | |
|  |  /api/admin/metrics     |  | POST /api/agent/chat    |  | POST /api/admin/evals  | |
|  |  /api/admin/traces      |  | Tools: lookup_order,    |  | Compares v1 vs v2 on   | |
|  |  /api/admin/teams       |  | issue_refund,           |  | gemini & groq via      | |
|  |  /api/admin/prompts     |  | escalate_to_human       |  | ASGITransport          | |
|  |  /api/eval/* (optional) |  +-------------------------+  +------------------------+ |
|  +-------------------------+                                                          |
+--------------+----------------------------+---------------------------+---------------+
               |                            |                           |
               v                            v                           v
+--------------------------+  +--------------------------+  +---------------------------+
|      LLM Providers       |  |  Redis (Upstash-compat)  |  |  PostgreSQL (+ pgvector)  |
|  1. Google Gemini API    |  |  (In-memory fallback)    |  |  (SQLite dev fallback)    |
|     (OpenAI-compat REST) |  |  - RPM sliding windows   |  |  - teams, api_keys        |
|  2. Groq API             |  |  - Circuit breaker state |  |  - routing_policies       |
|     (OpenAI-compat REST) |  |  - Trace queue list      |  |  - prompt_versions        |
|  + text-embedding-004    |  |    (`tomato:traces:...`) |  |  - traces (async writes)  |
+--------------------------+  +------------+-------------+  |  - eval_runs, mock_orders |
                                           |                |  - semantic_cache_entries |
                                           | BLPOP / get()  +-------------^-------------+
                                           v                              |
                              +--------------------------+                |
                              | Async TraceWorker (M7)   |----------------+
                              | Background asyncio task  |  batched INSERT
                              | (batch size <= 25)       |  (re-checks PII redaction)
                              +--------------------------+
```

---

## 2. Hot Path vs. Async Background Work

Keeping tail latency low means isolating critical request-time work from slow observability writes.

### Synchronous Hot Path (`POST /v1/chat/completions`)
The client waits **only** for:
1. **Authentication** — SHA-256 hash lookup on `api_keys` joined with `teams` and `routing_policies` (~1 indexed query).
2. **Quota & Policy Enforcement** — Redis sliding-window RPM check (`ZREMRANGEBYSCORE` / `ZCARD` / `ZADD`), fresh `spent_inr < budget_inr` check, and blocked-topic check before calling any LLM.
3. **PII Redaction** — In-process regex masking (`Aadhaar -> PAN -> Email -> Indian Phone`) so sensitive fields never leave the gateway.
4. **Semantic Cache Lookup** — Embedding lookup scoped strictly to `team_id` (skipped for `tools` or `no_cache`).
5. **Upstream LLM Call** — `SmartRouter` with circuit breaker checks, exponential backoff retries, cross-provider failover, and optional 1-shot JSON repair retry.
6. **Atomic Spend Deduction** — Single `UPDATE teams SET spent_inr = spent_inr + :cost WHERE id = :team_id` statement (prevents concurrent lost updates).
7. **Fire-and-Forget Trace Enqueue** — `RPUSH` to Redis list (or `asyncio.Queue.put_nowait()` in memory fallback; drops oldest if full so the hot path never blocks or crashes).

> **Where the hot path ends:** As soon as the trace JSON is pushed to Redis / `asyncio.Queue`, the gateway returns the HTTP response (or completes the SSE stream) immediately.

### Asynchronous Background Work
- **TraceWorker (`app/services/tracer.py`)**: Runs as a dedicated background `asyncio.Task` started during FastAPI lifespan. It consumes events via `BLPOP` (or `asyncio.Queue.get`), groups up to `25` events per batch, re-applies PII redaction on previews and error strings as defense-in-depth, and commits them to `traces`. On graceful shutdown, it flushes remaining queued events.
- **Eval Runner (`app/services/eval_runner.py`)**: Launched via `asyncio.create_task` from `POST /api/admin/evals/run` (returns `202 Accepted` immediately). It compares Prompt v1 vs v2 across `gemini` and `groq` using `httpx.ASGITransport` and updates `eval_runs` when complete.
- **Streaming Cleanup**: For `stream: true`, cost deduction, eligible cache writes, and trace enqueueing run in the generator's `finally` block using a **fresh** `AsyncSessionLocal()` so they never collide with FastAPI's closed request-scoped session.

---

## 3. Circuit Breaker State Machine (`app/services/router.py`)

Each upstream provider (`gemini`, `groq`) maintains an independent 3-state circuit breaker persisted in Redis (`tomato:cb:{provider}`) with automatic in-memory fallback.

```text
                    5 consecutive failures within 30s
         +------------------------------------------------------+
         |                                                      |
         |                                                      v
   +-----+------+                                        +------+-----+
   |   CLOSED   |                                        |    OPEN    |
   | (Normal)   |                                        | (Fail Fast)|
   +-----+------+                                        +---+----+---+
         ^                                                   |    ^
         |          cooldown elapsed (20s)                   |    |
         |     +---------------------------------------------+    |
         |     v                                                  |
         |  +--+--------+   1 probe fails (429/5xx/timeout)       |
         +--| HALF_OPEN |-----------------------------------------+
   1 probe  | (1 Probe) |
   succeeds +-----------+
```

### Exact Parameters & Semantics
| Parameter | Default | Description |
| --- | --- | --- |
| `failure_threshold` | `5` | Consecutive failed requests within the sliding window required to open the circuit. |
| `window_seconds` | `30s` | Sliding lookback window for counting failures. |
| `recovery_seconds` | `20s` | Cooldown duration spent in `OPEN` before transitioning to `HALF_OPEN`. |
| `half_open_probes` | `1` | Strictly 1 probe request allowed concurrently (`probe_in_flight=true`). Extra requests fail over immediately. |
| Retries per provider | `2` | Exponential backoff (`0.25s`, `0.50s`, capped `2.0s`) + jitter on `429`, `5xx`, and network errors. |

**Important Design Choices**
- **1 failure per exhausted request:** If a request fails all retry attempts against a provider, it increments the circuit breaker failure count **once** (not 3×), preventing a single transient blip from tripping the breaker prematurely.
- **No retries during `HALF_OPEN`:** Probe requests fail fast directly back to `OPEN` so outages recover cleanly without amplifying load.
- **Chaos header isolation:** `X-Tomato-Chaos: fail-provider=<name>` short-circuits that provider **only for that request** without mutating shared circuit breaker state, keeping chaos evaluation tests deterministic.

---

## 4. Semantic Cache Isolation Strategy (`app/services/semantic_cache.py`)

A naive semantic cache is dangerous: serving Team A's answer to Team B leaks tenant data, and serving a plain-text cached answer to a JSON-schema or tool-calling request breaks application logic.

### Isolation Keys & Safety Guards
Every lookup and write is strictly partitioned by **three isolation dimensions**:
1. **`team_id`** — Cross-tenant cache hits are structurally impossible.
2. **`embedding_backend`** — Vectors from Google Gemini `text-embedding-004` (768-dim) are **never** compared against local hashed TF/bigram fallback vectors (256-dim).
3. **`format_signature`** — SHA-256 hash of `response_format` ensures a `json_object` or `json_schema` request never receives an incompatible plain-text cached response.

### Strict Bypass Rules (Never Cached)
- Request includes non-empty `tools`.
- Conversation history contains `role: "tool"` messages or `tool_calls`.
- Upstream response contains `tool_calls`.
- Any `system` prompt matches `no_cache` / `no-cache` (dynamic prompts).
- Request includes header `X-Tomato-Cache-Control: no-cache`.

### Similarity & Storage
- **Threshold:** Cosine similarity `>= 0.92` (`SEMANTIC_CACHE_SIMILARITY_THRESHOLD`).
- **TTL:** `3600s` (`SEMANTIC_CACHE_TTL_SECONDS`).
- **Storage:** PostgreSQL `pgvector` table (`semantic_cache_entries`) using `<=>` cosine distance when available; automatic per-team in-memory cosine store with lazy TTL eviction and capped entries (`500`/team) on SQLite or Postgres without `pgvector`.
- **Embedding resilience:** Uses Gemini `text-embedding-004` with a 4s timeout and gracefully falls back to a deterministic 256-dim L2-normalized hashed token + bigram vector if unconfigured or unreachable.

---

## 5. Data Model Summary (`app/models.py`)

All ORM models use SQLAlchemy 2.0 `Mapped` types with a cross-DB `JSONColumn` (`JSONB` on PostgreSQL, `JSON` on SQLite).

| Model / Table | Purpose | Key Columns |
| --- | --- | --- |
| `Team` (`teams`) | Product team identity, quotas & guardrails | `id`, `name`, `slug`, `rpm_limit`, `budget_inr`, `spent_inr`, `blocked_topics` (JSON), `is_eval_team` |
| `ApiKey` (`api_keys`) | Hashed bearer keys (`tmt_...`) scoped to a team | `id`, `team_id` (FK), `label`, `key_prefix`, `key_hash` (SHA-256 unique), `is_active`, `last_used_at`, `revoked_at` |
| `RoutingPolicy` (`routing_policies`) | Per-team routing & failover policy | `id`, `team_id` (FK unique), `strategy` (`cheapest`/`fastest`/`best_quality`), optional provider/model overrides, `extra_config` (e.g., `token_budget`) |
| `PromptVersion` (`prompt_versions`) | Versioned prompt registry for live promotion | `id`, `team_id` (FK), `name`, `version`, `system_prompt`, `user_template`, `temperature`, `is_active` |
| `Trace` (`traces`) | Async observability record per gateway request | `id`, `request_id`, `team_id`, `provider`, `resolved_model`, `prompt_tokens`, `completion_tokens`, `cost_inr`, `latency_ms`, `cache_hit`, `fallback_used`, `pii_redacted_count`, `guardrail_blocked`, `request_preview` (redacted), `created_at` |
| `EvalRun` (`eval_runs`) | Prompt v1 vs v2 benchmark runs | `id`, `name`, `status`, `prompt_v1_id`, `prompt_v2_id`, `models_compared`, `summary_metrics` (JSON), `case_results` (JSON) |
| `MockOrder` (`mock_orders`) | Reference Refund Agent orders database | `id`, `order_number`, `customer_name`, `restaurant_name`, `items` (JSON), `total_amount_inr`, `status`, `refund_eligible`, `refund_status`, `refund_amount_inr`, `notes` |
| `semantic_cache_entries` | Optional `pgvector` cache storage (Postgres only) | `id`, `team_id`, `embedding_backend`, `format_signature`, `embedding_vec vector(768)`, `response_json`, `expires_at` |

---

## 6. Trade-offs & What Breaks First at 10× Traffic

### Intentional Trade-offs
| Decision | Upside | Trade-off |
| --- | --- | --- |
| **In-memory fallback for Redis & cache** | Zero-friction local dev & resilient if Redis blips | State is per-process in fallback mode (not shared across multiple replicas). |
| **Atomic DB `spent_inr` update on hot path** | Strong consistency — prevents budget overrun races | Adds 1 short write transaction per non-cached LLM completion (~2–5ms). |
| **Regex-based Indian PII redaction** | <0.2ms latency, zero external calls, deterministic | Can miss obfuscated/spelled-out PII or rare non-standard formats. |
| **Exact `O(n)` cosine scan in memory fallback** | Simple, zero extra dependencies | Degrades if a single team caches tens of thousands of entries without `pgvector` HNSW indexing. |
| **Single-container in-process `TraceWorker`** | Simple deployment on free/starter tiers | Worker competes for the same CPU/event loop as FastAPI under heavy load. |

### What Breaks First at 10× Traffic (and How to Scale It)
1. **Database writes on `spent_inr` & `last_used_at` (breaks first)**
   - *Symptom:* Connection pool exhaustion and row-lock contention on hot `teams` / `api_keys` rows.
   - *Fix:* Buffer spend deltas in Redis (`INCRBYFLOAT`) and flush to Postgres every 5–10s; batch/throttle `last_used_at` updates (at most once per minute per key).
2. **`GET /api/admin/metrics` full-table scan on `traces`**
   - *Symptom:* Slow dashboard queries as `traces` grows past 100k–1M rows.
   - *Fix:* Replace Python-side percentile computation with Postgres `percentile_cont(0.5/0.95) WITHIN GROUP (ORDER BY latency_ms)` and roll-up materialized views / hourly summary tables (or TimescaleDB / ClickHouse).
3. **In-process `TraceWorker` sharing the API event loop**
   - *Symptom:* Elevated p99 gateway latency during large batch commits.
   - *Fix:* Extract `TraceWorker` into its own horizontally scaled worker deployment consuming from Redis Streams (with consumer groups + dead-letter queue for retry safety).
4. **Synchronous embedding call on every cache miss**
   - *Symptom:* Extra ~100–250ms added to cache-miss requests when Gemini embedding endpoint is slow.
   - *Fix:* Add an L1 exact-prompt SHA-256 cache in Redis (<1ms) ahead of L2 semantic vector lookup, use `pgvector` HNSW indexes, and run embeddings through a dedicated local ONNX model or fast embedding microservice.
5. **Single-process circuit breaker lock (`asyncio.Lock`)**
   - *Symptom:* Slight cross-worker drift on `HALF_OPEN` probe exclusivity across multiple Uvicorn/K8s replicas.
   - *Fix:* Move circuit breaker state transitions into an atomic Redis Lua script so `HALF_OPEN` allows strictly 1 global probe across the entire fleet.
