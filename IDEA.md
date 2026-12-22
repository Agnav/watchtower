# Watchtower: Product and Engineering Spec

> Version 1.0 engineering reference. [PRD.md](PRD.md) defines the current scope, build order, acceptance criteria, and feature status. Follow it where it revises this document.
> Audience: a coding agent (and the human supervising it).
> Context: this is a solo-developer portfolio project. The goal is production-grade engineering (reliability, correctness, observability), not feature breadth.

---

## 0. Instructions for the coding agent

1. Read this whole document before writing code.
2. Build in the milestone order in [PRD.md](PRD.md). Do not skip ahead. Each milestone ends with passing tests.
3. Do **not** add features that are not in this spec. Items in section 4 under "Out of scope" and "Stretch" are not to be built unless asked.
4. Do **not** use LangChain, LangGraph, or any agent framework. Call providers through the `Provider` interface (section 11) using `httpx` or the official provider SDKs.
5. Everything is `async`. Never call blocking I/O inside an async function.
6. Use dependency injection for the clock, the provider registry, and the queue, so tests can be deterministic.
7. Write the test first for anything in the execution engine, ledger, or idempotency logic.
8. When the spec is ambiguous, choose the simplest option that preserves the invariants in section 6.3, and record the decision in `docs/decisions/NNN-title.md` (one short file per decision).
9. Do not hard-code model IDs or prices. They live in the `model_prices` table and config. Check provider docs for current model names.
10. Money is always an integer number of **micro-dollars** (1 USD = 1,000,000 micros). Never use floats for money.

---

## 1. Summary

**Watchtower** is a backend service that sits between a client's application and LLM providers (Gemini, OpenAI-compatible APIs). A client submits a task; Watchtower runs the entire agent loop in the background:

> call a model → if the model asks for a tool, call the client's tool endpoint → feed the result back → repeat until a final answer.

The client gets a run ID immediately and receives the result later by signed webhook or polling. Watchtower provides, as a shared layer: crash recovery, safe retries, model routing with fallback, spending limits and billing, and full tracing.

## 2. Problem and users

### Problems solved

| Problem | Consequence without Watchtower |
|---|---|
| Crashes lose work | A restart mid-run throws away progress and the money already spent on model calls |
| Retries cause duplicates | Agents send an email twice, create two tickets, or charge twice |
| Providers fail | 429s and outages take the product down; naive retries make it worse |
| Costs spiral | A looping agent burns money unnoticed; the strongest model is used for trivial requests |
| No visibility | Nobody can see which step failed, how long it took, or what it cost |
| Plumbing is rebuilt per team | Queues, retries, idempotency, and budgets are tedious and easy to get subtly wrong |

### Users

- **Primary (customers):** backend or platform engineers at companies running AI agents in production.
- **Secondary:** engineering managers or finance (cost dashboards, budgets); on-call engineers (traces, dead-letter inspection).
- **Not for:** one-off scripts and prototypes; teams already running a full durable-execution platform.

## 3. Where Watchtower sits (client integration)

Watchtower is a **separate service** that the client calls over HTTPS. It is not a library inside the client's code.

```
End users -> Client's app backend --(1) POST /v1/runs--------------> Watchtower API
                      ^                                                  |
                      |                                       (2) 202 + run_id (immediate)
                      |                                                  v
                      |                                          Agent Engine (workers)
                      |                                           |        |        |
                      |                                (3) model calls  (4) tool calls  saves state
                      |                                           v        v        v
                      |                                    LLM providers  Client's   Postgres
                      |                                                   tool endpoints
                      +----------(5) signed webhook with result---------- Watchtower
```

What the **client** builds:
1. One HTTP call to `POST /v1/runs`.
2. **Tool endpoints** on their own servers that do the real work (e.g. `lookup_order`, `create_ticket`).
3. A **webhook receiver** for results (or they poll).

What the **client developer** does once: registers tools, creates agents, sets budgets and credentials, then monitors cost and failures on dashboards.

**Where the LLM call happens:** inside Watchtower's worker. The client never calls Gemini/OpenAI directly for agent runs. Only **tool calls** leave Watchtower for the client's servers. The implementation of tools (`lookup_order`, etc.) lives entirely on the client's side; Watchtower only stores a registration (URL + schema).

## 4. Scope

### In scope (v1)
- Multi-tenant API with API-key auth
- Versioned agents (saved configs) and ad hoc runs
- Per-tenant HTTP tool registry
- Durable, resumable, step-by-step run execution
- Retries, circuit breakers, model routing with fallback
- Two key modes: managed (platform keys) and BYOK (tenant keys)
- Credit-based ledger, per-run and per-tenant budgets, platform fees
- Signed webhooks
- OpenTelemetry traces, Prometheus metrics, Grafana dashboard
- Dead-letter inspection and replay
- Mock tools server, example agents, chaos test, load test

### Out of scope (v1). Do not build.
- Training or hosting models
- Deciding what an agent should do (clients bring prompts and tools)
- Multi-region deployment
- A polished frontend or UI
- **An evaluation harness** (explicitly deferred; may be added later)
- Real payment processing

### Stretch (only if everything above is done and the user asks)
- Response caching
- Stripe test-mode credit top-ups
- Minimal web UI
- MCP-protocol tool servers
- Built-in utility tools (`http_get`, `current_time`)
- Postgres row-level security for tenant isolation

## 5. Tech stack (fixed)

| Concern | Choice |
|---|---|
| Language | Python 3.12+ |
| API | FastAPI + Pydantic v2 + Uvicorn |
| Database | PostgreSQL 16, SQLAlchemy 2.0 async ORM + asyncpg, Alembic migrations. Use SQLAlchemy ORM/expression APIs for all application data access, including atomic lease and ledger updates; do not write raw SQL strings |
| Queue | Redis + **Taskiq** (async). Wrap it behind one function `enqueue_advance(run_id, delay_s=0)` so it can be swapped (Celery is the documented alternative) |
| HTTP client | `httpx` (async) for providers, tools, webhooks |
| Provider SDKs | `google-genai` (Gemini), `openai` (OpenAI-compatible via `base_url`), or raw `httpx`. All behind the `Provider` interface |
| Tool arg validation | `jsonschema` |
| Settings | `pydantic-settings` |
| Observability | `opentelemetry-sdk` + FastAPI/httpx/SQLAlchemy instrumentations, `prometheus-client`; Jaeger, Prometheus, Grafana via Docker Compose |
| Tests | `pytest`, `pytest-asyncio`, `testcontainers` (real Postgres and Redis), `hypothesis` for ledger/idempotency properties |
| Tooling | `uv`, `ruff`, `pyright` (strict on `src/`), GitHub Actions CI |
| Local environment | `docker compose up` starts everything (api, worker, sweeper, outbox publisher, postgres, redis, jaeger, prometheus, grafana, mock tools server) |

Hand-write (do not import libraries for): retry classification and backoff, the circuit breaker, the lease logic, the ledger, the SSRF guard. These are the point of the project.

## 6. Architecture

### 6.1 Components

| Component | Responsibility |
|---|---|
| **API layer (FastAPI)** | Auth, validation, rate limits, idempotency keys, run submission/status/cancel, CRUD for agents/tools/credentials, usage and admin endpoints |
| **PostgreSQL** | Source of truth for runs, steps, ledger, outbox, config |
| **Outbox publisher** | Polls unpublished outbox rows (`FOR UPDATE SKIP LOCKED`), enqueues jobs after commit, marks published |
| **Redis + Taskiq** | Carries wake-up signals (`advance(run_id)`) only. Holds no business state |
| **Worker pool** | Runs `advance(run_id)`: claim lease, execute exactly one step, persist, enqueue next |
| **Router + policy** | Picks the model per step from the agent's policy |
| **Circuit breakers** | Per provider credential scope; stop hammering a failing provider |
| **Provider adapters** | Gemini, OpenAI-compatible, Fake (tests) |
| **Tool executor** | Validates and calls client tool endpoints with idempotency headers and an SSRF guard |
| **Ledger + budgets** | Reserve-then-settle accounting, per-run and per-tenant budgets |
| **Sweeper** | Recovers runs with expired leases and lost jobs; fails runs past their deadline |
| **Webhook worker** | Delivers HMAC-signed result webhooks with retries |
| **Observability** | One trace per run, one span per step, Prometheus metrics, structured logs |

### 6.2 Request flow

1. Client calls `POST /v1/runs`. API authenticates, validates, resolves the agent version, checks idempotency.
2. In **one transaction**: insert the run (`queued`) and an outbox row `advance`. Return `202 {run_id}`.
3. Outbox publisher enqueues `advance(run_id)` to Redis.
4. A worker runs `advance` (section 9.2): claims the run with a lease, performs one step, persists the result, and in the same transaction writes the next outbox row (or finalizes the run and writes a `webhook` outbox row).
5. Steps repeat (model call, tool call, model call, ...) until the run reaches a terminal state.
6. Webhook worker delivers the result; the client may also poll.

### 6.3 Invariants (must hold at all times; tests assert them)

1. **Postgres is the source of truth.** Redis can be wiped with zero lost runs; the sweeper rebuilds the queue from Postgres.
2. **One step per job**, protected by a lease. A step row is unique per `(run_id, step_index)`.
3. **No duplicate steps:** `UNIQUE (run_id, step_index)`.
4. **No double billing:** ledger entries are unique per `(step_id, kind)`.
5. **No negative balance, no spend above a budget**, even under concurrent steps (conditional `UPDATE ... WHERE balance >= x`).
6. **Enqueue only after commit** (outbox pattern). Consumers are idempotent because the claim is a conditional update.
7. **Delivery guarantees (state these honestly in the README):**
   - Billing and tool side effects: **effectively-once** (idempotency keys and unique constraints).
   - Provider calls: **at-least-once.** A crash after the provider responds but before persistence can repeat one model call. This cannot be prevented on a third party's API. The tenant is never *billed* twice for one step.

---

## 7. Data model (PostgreSQL)

All tables have `created_at timestamptz default now()`. All tenant-owned queries are scoped by `tenant_id`. IDs are UUIDv7 or UUIDv4 unless noted.

| Table | Columns (key ones) | Constraints / indexes |
|---|---|---|
| `tenants` | `id`, `name`, `balance_micros bigint`, `monthly_budget_micros bigint null`, `webhook_secret_encrypted bytea`, `max_concurrent_runs int` | `CHECK (balance_micros >= 0)` |
| `api_keys` | `id`, `tenant_id`, `key_prefix text`, `key_hash text`, `revoked_at` | `UNIQUE (key_hash)` |
| `provider_credentials` | `id`, `tenant_id`, `provider text`, `encrypted_key bytea`, `key_last4 text`, `revoked_at` | partial `UNIQUE (tenant_id, provider) WHERE revoked_at IS NULL` |
| `tools` | `id`, `tenant_id`, `name`, `description`, `url`, `input_schema jsonb`, `auth_type`, `auth_secret_encrypted bytea null`, `timeout_ms int` | `UNIQUE (tenant_id, name)` |
| `agents` | `id`, `tenant_id`, `name` | `UNIQUE (tenant_id, name)` |
| `agent_versions` | `id`, `agent_id`, `version int`, `config jsonb` | `UNIQUE (agent_id, version)`; rows are immutable |
| `runs` | `id`, `tenant_id`, `agent_version_id null`, `config_snapshot jsonb`, `status`, `idempotency_key`, `request_hash`, `input jsonb`, `result jsonb null`, `error jsonb null`, `dead_lettered bool`, `cancel_requested bool`, `step_count int`, `spent_micros bigint`, `max_cost_micros bigint`, `key_source`, `webhook_url null`, `traceparent text`, `locked_by text null`, `locked_until timestamptz null`, `deadline_at`, `finished_at null`, `updated_at` | `UNIQUE (tenant_id, idempotency_key)`; index `(status, locked_until)`; index `(tenant_id, created_at desc)` |
| `steps` | `id`, `run_id`, `step_index int`, `type ('model'|'tool')`, `status ('pending'|'in_flight'|'completed'|'failed')`, `attempt int`, `provider null`, `model null`, `request jsonb`, `response jsonb null`, `tokens_in int`, `tokens_out int`, `provider_cost_micros bigint`, `platform_fee_micros bigint`, `provider_cost_billed bool`, `fallback_used bool`, `error jsonb null`, `started_at`, `finished_at` | `UNIQUE (run_id, step_index)` |
| `ledger_entries` | `id bigserial`, `tenant_id`, `run_id null`, `step_id null`, `kind ('topup'|'reserve'|'settle'|'release')`, `amount_micros bigint`, `balance_before`, `balance_after` | append-only (no UPDATE/DELETE); partial `UNIQUE (step_id, kind) WHERE step_id IS NOT NULL` |
| `outbox` | `id bigserial`, `topic ('advance'|'webhook')`, `payload jsonb`, `available_at timestamptz`, `published_at null` | partial index `WHERE published_at IS NULL` |
| `webhook_deliveries` | `id`, `run_id`, `url`, `status`, `attempts int`, `next_attempt_at`, `last_error` | |
| `model_prices` | `provider`, `model`, `tier ('cheap'|'balanced'|'strong')`, `input_micros_per_1k int`, `output_micros_per_1k int` | `UNIQUE (provider, model)` |

### State machines

**Run:** `queued -> running -> succeeded | failed | cancelled | budget_exceeded`
(`running` may return to `queued` between steps. A failed run caused by exhausted retries has `dead_lettered = true`.)

**Step:** `pending -> in_flight -> completed | failed`

---

## 8. API (v1)

All endpoints are under `/v1`, authenticate with `Authorization: Bearer <api_key>` unless noted, return JSON, and use this error shape:

```json
{ "error": { "code": "budget_exceeded", "message": "Run exceeded max_cost_micros", "details": {} } }
```

### Tenants and keys
- **Superseded:** organization creation and user authentication are handled through WorkOS AuthKit onboarding; no global admin token or public tenant-creation endpoint exists.
- `POST /v1/api-keys` creates a key (shown once). `DELETE /v1/api-keys/{id}` revokes.
- `GET /v1/api-keys` lists the tenant's key IDs, prefixes, and revocation state; full keys are never returned again.
- **Superseded:** credit top-ups are an internal operator concern and are not exposed in the Watchtower console or user API.

### Provider credentials (BYOK)
- `PUT /v1/credentials/{provider}` body `{ "api_key": "..." }`. Stored encrypted; only `key_last4` is ever returned.
- `GET /v1/credentials` lists providers and last4. `DELETE /v1/credentials/{provider}` revokes.

### Tools
```json
POST /v1/tools
{
  "name": "lookup_order",
  "description": "Look up an order's status and delivery estimate by order ID.",
  "url": "https://customer.example/agent-tools/lookup_order",
  "input_schema": {
    "type": "object",
    "properties": { "order_id": { "type": "string" } },
    "required": ["order_id"]
  },
  "auth": { "type": "bearer", "secret": "..." },
  "timeout_ms": 5000
}
```
Also `GET /v1/tools`, `DELETE /v1/tools/{name}`. The `description` and `input_schema` are what the model sees.

### Agents (versioned configs, no code)
```json
POST /v1/agents/support-triage/versions
{
  "system_prompt": "You triage support tickets. Classify urgency and draft a reply.",
  "model_policy": {
    "mode": "tier",                 // "fixed" | "tier" | "fallback_chain"
    "tier": "cheap",                // "cheap" | "balanced" | "strong" | "auto"
    "models": [],                   // for "fixed" / "fallback_chain": ordered [{provider, model}]
    "max_output_tokens": 1024
  },
  "tools": ["lookup_order", "create_ticket"],
  "limits": { "max_steps": 8, "max_duration_s": 120, "max_cost_micros": 250000 },
  "key_source": "platform",         // "platform" (managed) | "tenant" (BYOK)
  "webhook_url": "https://customer.example/hooks/watchtower"
}
```
Also `GET /v1/agents`, `GET /v1/agents/{name}/versions/{n}`. Each publish creates a new immutable version.

### Runs
```
POST /v1/runs            Header: Idempotency-Key: <string>   (recommended; generated if absent)
```
Two forms:
```json
{ "agent": "support-triage", "agent_version": 3, "input": "Where is my order A-1042?" }
```
```json
{ "messages": [...], "tools": ["lookup_order"], "model_policy": {...}, "limits": {...}, "key_source": "platform" }
```
- Returns `202 { "run_id": "...", "status": "queued" }`.
- **Same key + same body** returns the existing run. **Same key + different body** returns `409 idempotency_key_reuse`. (`request_hash` = SHA-256 of canonical JSON of the resolved request.)
- Other endpoints: `GET /v1/runs/{id}`, `GET /v1/runs?status=&agent=&cursor=`, `GET /v1/runs/{id}/steps`, `POST /v1/runs/{id}/cancel`.
- Submission is rejected with `429` + `Retry-After` when the tenant exceeds its rate limit or `max_concurrent_runs`.

### Usage and admin
- `GET /v1/usage?from=&to=&group_by=day|model` returns provider cost, platform fees, and run counts.
- `GET /v1/projects/{project_id}/dead-letters` lists project dead-lettered runs. `POST /v1/projects/{project_id}/dead-letters/{run_id}/replay` resets the failed step to `pending` and the run to `queued`.
- `GET /healthz`, `GET /readyz`, `GET /metrics` (no auth; bind to an internal port in production).

### Webhook delivery
`POST` to the run's `webhook_url`:
```json
{ "event": "run.completed", "run_id": "...", "status": "succeeded",
  "result": { "...": "..." },
  "cost": { "provider_cost_micros": 1200, "platform_fee_micros": 3000, "billed_micros": 4200 } }
```
Headers: `X-Watchtower-Timestamp: <unix>`, `X-Watchtower-Signature: v1=<hex hmac_sha256(webhook_secret, f"{timestamp}.{body}")>`. Retry with exponential backoff (up to 8 attempts over about 24h); non-2xx and timeouts are retried.

---

## 9. Execution engine

### 9.1 Normalized message format
Roles: `system | user | assistant | tool`. Assistant messages may contain `tool_calls: [{id, name, arguments}]`. Tool messages carry `tool_call_id` and `content`. Provider adapters translate to/from each provider's wire format.

### 9.2 `advance(run_id)`: one step per invocation

```
1. CLAIM with one conditional SQLAlchemy ORM update expression, returning the claimed run.
   Match the run ID and eligible state, and require an absent or expired lease.
   No row returned -> another worker owns it, or it is finished -> return.
2. GUARDS: cancel_requested -> finalize 'cancelled' (release any reservation).
           now() > deadline_at -> finalize 'failed' (reason: deadline).
           step_count >= max_steps -> finalize 'failed' (reason: max_steps).
3. REBUILD STATE: load completed steps -> normalized message history.
4. DECIDE next step:
     no steps yet                              -> model step
     last step = model step with tool_calls    -> next un-run tool call as a tool step
     last step = tool step                     -> model step
     last step = model step, no tool_calls     -> FINISH (succeeded; result = assistant content)
5. INSERT step row (run_id, step_index) ON CONFLICT DO NOTHING.
     If it already exists and is 'completed' -> skip to step 8 (resume after crash).
     If 'in_flight' from a dead worker       -> re-execute (attempt += 1).
6. EXECUTE (heartbeat: extend locked_until every lease/3 while a step runs):
     model step: ledger.reserve -> route/breaker/fallback -> provider.complete -> ledger.settle
     tool  step: validate args -> call tool (Idempotency-Key = f"{run_id}:{step_index}")
7. PERSIST in ONE transaction: step result, tokens/costs, runs.step_count/spent_micros,
     ledger settle/release entries, and EITHER
       - outbox('advance', {run_id}, available_at=now()) for the next step, OR
       - terminal status + outbox('webhook', {run_id}) when finished.
8. RELEASE lease (locked_until = NULL).
```

Notes:
- A model response containing multiple tool calls produces multiple sequential tool steps (v1: no parallel tool execution).
- Lease default 60s, heartbeat every 20s. Cancellation is checked at step boundaries; an in-flight provider call is not interrupted in v1.
- Failure branches (retry, fallback, dead-letter) are in 9.3.

### 9.3 Errors and retries

Provider/tool errors are classified:

| Class | Examples | Action |
|---|---|---|
| **transient** | 429, 500, 502, 503, 504, timeouts, connection errors | Retry with backoff; may trigger fallback |
| **permanent** | 400, 401, 403, content-policy refusal, schema violation | Fail the step immediately; no retry |
| **auth (BYOK)** | 401/403 on tenant key | Fail with `credential_invalid`; do not fall back across tenants |

**Backoff:** exponential with full jitter: `delay = random(0, min(cap, base * 2^attempt))`, default base 1s, cap 30s. Honor `Retry-After`. Retries are scheduled as a **delayed outbox row** (`available_at`), never by sleeping while holding the lease.

**Fallback order:** retry the primary model up to `primary_attempts` (default 2) on transient errors, then move to the next model in the chain. If the chain is exhausted, mark the step `failed` and the run `failed` with `dead_lettered = true`. Release any reservation. **Failed steps are not charged.**

**Tool errors:** invalid arguments or 4xx responses are returned to the model as the tool result (so it can self-correct). Timeouts/5xx retry like provider errors, then become a tool-result error message to the model after retries are exhausted (the run continues unless step/budget limits are hit).

### 9.4 Circuit breaker
Per **breaker scope**: `provider` for platform keys; `(tenant_id, provider)` for BYOK. States `closed -> open -> half_open`. Opens after 5 consecutive transient failures; stays open 30s; half-open allows one probe. While open, routing skips that model and moves to the next in the chain. v1 state is in-process per worker (document the limitation; shared state is optional later).

### 9.5 Routing v1 (rules only)
- `mode: fixed`: use the single listed model.
- `mode: fallback_chain`: try listed models in order.
- `mode: tier`: pick models from `model_prices` where `tier` matches, cheapest first, then others as fallback.
- `tier: auto` heuristic (configurable thresholds): use `cheap` if estimated input tokens < `AUTO_CHEAP_MAX_INPUT_TOKENS` and the step is not the final synthesis after multiple tool results; otherwise `balanced`.
- In BYOK mode, filter the chain to providers the tenant has credentials for. If the filtered chain is empty, fail with `no_usable_provider`.
- Routing quality evaluation is **out of scope** for v1.

---

## 10. Tools

Implementation of tools lives on the **client's servers**. Watchtower stores a registration and makes an HTTP call.

**Tool executor checklist:**
1. **Permission:** the tool must be in the agent's `tools` list; otherwise return an error result to the model.
2. **Validate arguments** against `input_schema` (`jsonschema`); on failure, return the validation error to the model as the tool result.
3. **Call:** `POST` JSON body = arguments, headers `Idempotency-Key: {run_id}:{step_index}`, `X-Watchtower-Run-Id`, auth header from the encrypted secret, timeout from the tool config. No redirects.
4. **SSRF guard:** HTTPS required (HTTP allowed only with `ALLOW_INSECURE_TOOLS=true` in dev). Resolve DNS and **verify the connected IP at connect time** (custom `httpx` transport/resolver) is not loopback, private (RFC1918), link-local, or cloud-metadata (169.254.169.254). Block redirects. Optional per-tenant host allowlist.
5. **Response cap:** truncate bodies above 256 KB with a visible truncation marker before feeding them to the model.
6. **Secrets:** tool auth secrets are encrypted at rest and never appear in logs, traces, or agent configs.

Clients must honor the `Idempotency-Key` header so a retried `create_ticket` returns the existing ticket. Document this in the README.

**Examples:** `examples/tools_server/` is a small FastAPI app implementing `lookup_order` and `create_ticket` against an in-memory store, honoring `Idempotency-Key` (used by demos and the chaos test).

---

## 11. Providers and key modes

### 11.1 Provider interface

```python
class Provider(Protocol):
    name: str
    async def complete(self, req: CompletionRequest, *, api_key: str, timeout_s: float) -> CompletionResponse: ...

# CompletionRequest:  model, messages (normalized), tools (JSON schemas), max_output_tokens, temperature
# CompletionResponse: text, tool_calls[{id,name,arguments}], usage{input_tokens,output_tokens}, finish_reason
# Errors: raise ProviderError(kind="transient"|"rate_limited"|"permanent"|"auth"|"content_policy", retry_after=None)
```

Adapters: `gemini.py`, `openai_compat.py` (works with any OpenAI-compatible `base_url`), `fake.py`.

**Fake provider (build first):** configurable latency, token counts, scripted responses (including tool calls), and injected failures (429/500/timeout by probability or by call index), deterministic via a seed. All engine tests and the chaos test use it.

### 11.2 Two key modes

| | **Managed (`key_source: platform`)** | **BYOK (`key_source: tenant`)** |
|---|---|---|
| Key used | Watchtower's own provider keys (env/secrets manager) | Tenant's key, stored encrypted |
| Who pays the provider | Watchtower | The tenant, directly |
| Tenant is charged | provider cost + markup + platform fee | platform fee only |
| Provider cost | recorded and billed | recorded (`provider_cost_billed = false`) for budgets/reports |
| Breaker scope | per provider | per (tenant, provider) |
| Rate limiting | per-tenant fair share of the shared key | tenant's own provider limits |

Rules:
- Fallback chains are filtered by the credentials the tenant actually has (BYOK).
- Never log or return a provider key; return only `key_last4`.
- Encryption: AES-256-GCM, master key from env `WATCHTOWER_MASTER_KEY` (base64, 32 bytes); store `nonce || ciphertext`.

---

## 12. Billing and ledger

**Units:** integer micro-dollars. Config (env): `PLATFORM_FEE_PER_STEP_MICROS`, `MARKUP_BPS` (basis points; 2000 = 20%).

**Charge per successful model step:**
```
provider_cost = ceil(tokens_in * input_micros_per_1k / 1000) + ceil(tokens_out * output_micros_per_1k / 1000)
managed: charge = provider_cost + ceil(provider_cost * MARKUP_BPS / 10000) + PLATFORM_FEE_PER_STEP_MICROS
BYOK:    charge = PLATFORM_FEE_PER_STEP_MICROS        (provider_cost recorded, not billed)
```
Tool steps incur no model cost; a platform fee applies only to model steps in v1. (Hypothetical example for illustration only: provider cost 400, markup 20% = 80, fee 1000 -> managed charge 1480, BYOK charge 1000.)

**Reserve then settle (per model step):**
1. **Reserve** (transaction): compute an estimate = worst case using estimated input tokens and `max_output_tokens`, plus markup and fee (BYOK: fee only). Execute
   Use a conditional SQLAlchemy ORM update expression to decrement the balance only when
   `balance_micros >= est`, returning the updated balance. No row returned means insufficient funds.
   No row -> fail the step with `insufficient_balance`. Insert `reserve` ledger entry (unique per step).
   Also enforce per-run `max_cost_micros` (`spent_micros + est <= max`) and the tenant's monthly budget; on breach finalize the run `budget_exceeded`.
2. Call the provider.
3. **Settle** (same transaction as persisting the step): compute the actual charge, insert `settle` entry for it and a `release` entry for `reserved - actual`, and credit the difference back. All unique per `(step_id, kind)`, so retries cannot double-apply.
4. **On failed step:** `release` the full reservation; no charge.

The ledger is append-only. `balance_before`/`balance_after` are recorded on every entry. Property tests must show `sum(ledger entries) == balance change` for every tenant.

---

## 13. Security

- API keys: 32 random bytes, format `ag_live_<random>`; store only the SHA-256 hash and a short prefix; constant-time comparison; revocable.
- Tenant isolation: every query is filtered by `tenant_id`; tests assert cross-tenant reads return 404.
- Rate limit per tenant (Redis token bucket) on `POST /v1/runs`; `max_concurrent_runs` per tenant.
- Request body size limit (e.g. 1 MB).
- SSRF guard on all tenant-supplied URLs (tools **and** webhook URLs).
- Webhooks signed with HMAC-SHA256 and timestamped (reject replays older than 5 min on the receiver side; document this).
- Prompts, completions, and tool payloads are **not** logged by default. Retention is configurable (`RETAIN_PAYLOAD_DAYS`; a purge job nulls `request`/`response` columns).
- Secrets only from environment or a secrets manager; never committed.

## 14. Observability

- **Tracing:** one trace per run. Root span `run`; child spans `step.model` / `step.tool`. Store `traceparent` on the run so workers continue the same trace after the queue hop. Span attributes: `run_id`, `tenant_id`, `step_index`, `provider`, `model`, `tokens_in`, `tokens_out`, `provider_cost_micros`, `platform_fee_micros`, `attempt`, `fallback_used`, `error_class`.
- **Metrics (Prometheus):** `watchtower_runs_total{status}`, `watchtower_step_duration_seconds{type,provider,model}`, `watchtower_step_retries_total{provider,error_class}`, `watchtower_fallback_total{from_model,to_model}`, `watchtower_dead_letter_runs_total`, `watchtower_cost_micros_total{provider,model,key_source}`, `watchtower_breaker_state{scope}`, `watchtower_stuck_runs_recovered_total`, `watchtower_outbox_lag_seconds`. Do not put `tenant_id` on high-cardinality metrics.
- **Logs:** structured JSON with `run_id`, `step_index`, `tenant_id`.
- **Dashboard (Grafana, provisioned in repo):** runs by status, p50/p95 step latency, retry and fallback rate, cost by model, dead-letter depth, breaker state.

---

## 15. Functional requirements (checklist)

**Tenants and auth**
- [ ] FR-1 Create tenants and issue/revoke API keys (hashed storage)
- [ ] FR-2 Authenticate every request; enforce tenant isolation

**Agents and tools**
- [ ] FR-3 CRUD for tools (HTTP endpoints with JSON schema)
- [ ] FR-4 Versioned, immutable agent configs; runs record the exact version and a config snapshot
- [ ] FR-5 Ad hoc runs with inline config (same engine path as saved agents)

**Runs**
- [ ] FR-6 `POST /v1/runs` returns `202` immediately with a run ID
- [ ] FR-7 Idempotency keys (same key + body returns same run; different body returns 409)
- [ ] FR-8 Status, list (filters, cursor pagination), steps listing, cancel
- [ ] FR-9 Signed webhook on completion with retries; polling also works

**Execution**
- [ ] FR-10 Run state machine and step state machine as specified
- [ ] FR-11 Every step persisted before and after execution
- [ ] FR-12 Crash recovery: a run resumes from its last completed step; finished steps never re-execute
- [ ] FR-13 Transient errors retry with backoff + jitter; permanent errors fail fast
- [ ] FR-14 Retry exhaustion dead-letters the run; admins can list and replay
- [ ] FR-15 Sweeper recovers expired leases and lost jobs, and fails runs past their deadline
- [ ] FR-16 Limits per run: max steps, max duration, max cost
- [ ] FR-17 Tool executor with permission check, schema validation, idempotency header, SSRF guard, size cap

**Routing and providers**
- [ ] FR-18 Provider adapters (Gemini, OpenAI-compatible, Fake) behind one interface
- [ ] FR-19 Routing policies: fixed, fallback chain, tier, auto
- [ ] FR-20 Per-provider-scope circuit breakers and automatic fallback
- [ ] FR-21 Managed and BYOK key modes; encrypted credential storage; chain filtering by available credentials

**Billing**
- [ ] FR-22 Price table and per-step cost computation (integer micros)
- [ ] FR-23 Append-only ledger with reserve / settle / release and unique per-step entries
- [ ] FR-24 Per-run and per-tenant monthly budgets; `budget_exceeded` terminal state
- [ ] FR-25 Platform fee and markup configuration; usage API

**Observability**
- [ ] FR-26 Trace per run, span per step; trace continuity across the queue
- [ ] FR-27 Metrics and provisioned Grafana dashboard
- [ ] FR-28 Structured logs; payload retention setting

## 16. Non-functional requirements

**Reliability and correctness (highest priority)**
- NFR-1 Invariants in section 6.3 hold under worker crashes, Redis loss, duplicate jobs, and provider failures.
- NFR-2 Concurrent steps can never drive a balance negative or exceed a budget.
- NFR-3 Sweeper recovers a stuck run within about 2 minutes (lease 60s, sweeper interval 15s).
- NFR-4 Graceful shutdown: workers finish or release in-flight leases on SIGTERM.

**Performance (measure and publish actual numbers; the targets below are goals, not claims)**
- NFR-5 `POST /v1/runs` p95 under 100 ms (fake provider, local).
- NFR-6 Gateway overhead p95 under 50 ms per step, excluding provider and tool time.
- NFR-7 Sustain 200+ run submissions/second on one modest instance.

**Scalability**
- NFR-8 API and workers are stateless and horizontally scalable; per-tenant and global concurrency limits give backpressure.

**Security:** section 13. **Observability:** section 14.

**Maintainability**
- NFR-9 Providers and tools are pluggable behind interfaces. Typed code (`pyright` strict on `src/`), `ruff` clean.
- NFR-10 One-command local setup; OpenAPI docs served at `/docs`; CI runs lint, types, unit and integration tests.

## 17. Testing and definition of done

### Test layers
- **Unit:** routing, retry classification and backoff, circuit breaker, cost math, idempotency hashing, SSRF guard.
- **Property (hypothesis):** ledger never goes negative; `sum(entries)` equals balance delta; replaying the same step settlement is a no-op.
- **Integration (testcontainers: real Postgres + Redis):** end-to-end runs with the Fake provider and the mock tools server; tenant isolation; webhook signing and retries; sweeper recovery.
- **Chaos test (`tests/chaos/`):**
  1. Start N=1000 runs (mix of tool-using and plain), K=4 worker processes, the sweeper, and the mock tools server.
  2. Fake provider injects ~5% transient failures.
  3. Randomly `SIGKILL` and restart workers (and once, flush Redis) throughout.
  4. Assert at the end: every run is terminal; step indices are contiguous with no duplicates; each `(step_id, kind)` appears at most once in the ledger; tenant balances equal initial balance minus settled charges; no balance is negative; the mock tools server created **exactly one** ticket per `(run_id, step_index)`; billing counts steps, not provider call attempts.
- **Load test (`k6` or `locust`):** publish measured throughput and latency for NFR-5 to NFR-7.

### Definition of done
1. Chaos test passes repeatedly (run it 10 times in CI-like conditions).
2. Every run has a viewable trace in Jaeger and a cost breakdown in Grafana.
3. README contains: architecture diagram, "what happens when X fails" table, the delivery-guarantee caveat (6.3 item 7), measured benchmark numbers with method, and `docker compose up` quickstart.
4. A cost comparison of routing policies using the fake provider's price table is included (cost only; quality evaluation is explicitly future work).
5. CI is green; `ruff` and `pyright` clean.

## 18. Repository layout

```
watchtower/
  pyproject.toml
  docker-compose.yml
  README.md
  docs/decisions/                # short ADRs
  grafana/ prometheus/           # provisioned dashboards and config
  src/watchtower/
    main.py                      # FastAPI app factory
    config.py                    # pydantic-settings
    api/                         # routers (runs, agents, tools, credentials, usage, admin), auth deps
    core/                        # errors, idempotency, hashing, crypto (AES-GCM), clock
    db/                          # models, session, alembic/
    engine/                      # advance.py, steps.py, sweeper.py, outbox.py
    providers/                   # base.py, gemini.py, openai_compat.py, fake.py, breaker.py
    routing/                     # policies.py, heuristics.py
    tools/                       # registry.py, executor.py, ssrf.py
    ledger/                      # reserve.py, settle.py, budgets.py
    webhooks/                    # signer.py, delivery.py
    observability/               # tracing.py, metrics.py, logging.py
    worker.py                    # Taskiq broker + task definitions (enqueue_advance lives here)
  tests/
    unit/  integration/  chaos/  load/
  examples/
    tools_server/                # FastAPI mock: lookup_order, create_ticket
    agents/                      # support_triage.json, data_extraction.json, flaky_agent.json
    client_demo.py               # submits a run and prints the webhook/result
```

## 19. Build order (milestones)

> Original plan for reference. The current build order starts with the local release in [PRD.md](PRD.md).

**Milestone 1: Engine core on the Fake provider (week 1).** Repo, Docker Compose (Postgres, Redis), Alembic schema, API-key auth, tenant creation. `POST /v1/runs` with idempotency. `Provider` interface and Fake provider. `advance` with lease claim, single model step, persistence, outbox publisher, sweeper. First kill-a-worker test passes.

**Milestone 2: Full loop and tools (week 2).** Multi-step loop, tool executor (schema validation, idempotency header, SSRF guard), mock tools server, step and run state machines, cancel, deadlines, dead-letter list/replay. Agent versions CRUD. Gemini adapter (free-tier key) behind the interface.

**Milestone 3: Billing (week 3).** Price table, cost math, ledger with reserve/settle/release, per-run and per-tenant budgets, managed mode, usage API, property tests.

**Milestone 4: Routing and resilience (week 4).** Routing policies, retry classification and backoff via delayed outbox, circuit breakers, fallback chains, OpenAI-compatible adapter, BYOK (encrypted credentials, filtered chains, per-credential breakers).

**Milestone 5: Delivery and observability (week 5).** Webhook signing and retries, OpenTelemetry traces with queue-hop continuity, Prometheus metrics, provisioned Grafana dashboard, structured logs, retention purge.

**Milestone 6: Proof and polish (week 6).** Chaos test, load test, README with diagram and failure-modes table, benchmarks, CI, optional deployment. Final check of every checklist item in section 15.

---

## 20. Appendix

### Example agent configs (put in `examples/agents/`)
1. `support_triage.json`: tool-using agent (`lookup_order`, `create_ticket`), `tier: cheap`.
2. `data_extraction.json`: structured JSON output, no tools, fallback chain across two providers.
3. `flaky_agent.json`: designed for the chaos test: always calls `create_ticket` so idempotency is exercised.

### Glossary
- **Run:** one execution of an agent for one input. **Step:** one model call or one tool call within a run.
- **Lease:** a time-limited claim a worker holds on a run so only one worker advances it.
- **Outbox:** a table written in the same transaction as state changes, so jobs are enqueued only after commit.
- **Sweeper:** a periodic job that re-queues runs whose lease expired or whose job was lost.
- **BYOK:** bring your own key; the tenant supplies their provider API key.
- **Micros:** micro-dollars, integer money unit (1 USD = 1,000,000).

### Decisions already made
- Python + FastAPI (not NestJS). Taskiq for the queue, wrapped behind `enqueue_advance`.
- No LangChain/LangGraph. Direct provider calls through the `Provider` interface.
- Agents are user-created, versioned configs; there is no catalog of prebuilt agents. Examples ship in the repo only as templates.
- Tools are implemented by the client; Watchtower stores only a registration.
- Support both managed keys and BYOK. "Payment" in this project is an internal credit balance; no real payment processing.
- No evaluation harness in v1.
