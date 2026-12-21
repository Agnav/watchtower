# Watchtower local demo

Watchtower accepts asynchronous runs and stores their progress in Postgres.
Taskiq/Redis carries wake-ups; the outbox publisher and sweeper recover work
that is delayed or lost. The local stack also starts an idempotent mock ticket
service for tool calls.

## Architecture and delivery guarantees

```mermaid
flowchart LR
    Client --> API
    API --> Postgres
    API --> Outbox
    Outbox --> Publisher
    Publisher --> Redis
    Redis --> Workers
    Workers --> Postgres
    Workers --> MockTools
    Sweeper --> Postgres
    Sweeper --> Outbox
    Workers --> Jaeger
    Prometheus --> Metrics
    Grafana --> Prometheus
```

Postgres is the source of truth. The outbox is committed with run state before
the publisher sends wake-ups through Redis. Workers claim runs with expiring
leases; the sweeper restores stale work if a worker or Redis disappears.

Delivery guarantees are intentionally not described as exactly-once:

- Billing settlements are unique per logical model step, and tool requests use
  `{run_id}:{step_index}` idempotency keys. A tool service must honor that key
  to provide effectively-once side effects.
- Provider calls are at-least-once. A worker can crash after a provider returns
  and before the response is persisted, so a provider request may be repeated.
  The tenant is not billed twice for a single logical step.
- Webhook delivery is retried at-least-once up to eight attempts. Receivers
  should deduplicate on `X-Watchtower-Event-Id`; polling remains authoritative.

### Failure behavior

| Failure | Recovery or guarantee |
| --- | --- |
| API process exits after accepting a run | The committed Postgres outbox event remains available to the publisher. |
| Redis queue is flushed or unavailable | The sweeper finds stale queued work and recreates outbox events. |
| Worker is killed during a step | The lease expires; the sweeper requeues work. Provider calls can repeat; step and ledger constraints fence duplicate persistence. |
| Tool response is lost after the remote side effect | The retry uses the same `Idempotency-Key`; the tool service must return the original operation. |
| Provider returns a transient error | Persisted retry/backoff runs before fallback or terminal failure. |
| Webhook times out or returns non-2xx | The durable delivery retries up to eight times; admins can inspect exhaustion and clients can poll the run. |
| Tenant credits or run budget are exhausted | Reservation is rejected before dispatch; balances are guarded against going negative. |
| Payload retention expires | Eligible payloads are cleared while status, accounting, traces, and required replay/delivery data remain. |

## Start the local stack

From the repository root:

```sh
export WATCHTOWER_MASTER_KEY="$(openssl rand -base64 32)"
docker compose up --build -d
```

Keep the same `WATCHTOWER_MASTER_KEY` when restarting if you have registered
bearer-authenticated tools. The key is not needed for tools registered with
`"auth": {"type": "none"}`. Compose starts the API, migration job, worker,
outbox publisher, sweeper, Postgres, Redis, and mock-tools service.

Check readiness:

```sh
curl http://localhost:8000/readyz
```

Create a tenant and save the returned API key:

```sh
curl -X POST http://localhost:8000/v1/admin/tenants \
  -H 'Authorization: Bearer local-admin-token' \
  -H 'Content-Type: application/json' \
  -d '{"name":"demo"}'
```

Tenants start with a zero credit balance. Configure the Fake model price and
top up a tenant before its first model step:

```sh
curl -X PUT http://localhost:8000/v1/admin/model-prices \
  -H 'Authorization: Bearer local-admin-token' \
  -H 'Content-Type: application/json' \
  -d '{"provider":"fake","model":"fake","input_micros_per_1k":100,"output_micros_per_1k":200}'

curl -X POST http://localhost:8000/v1/admin/tenants/<TENANT_ID>/top-ups \
  -H 'Authorization: Bearer local-admin-token' \
  -H 'Content-Type: application/json' \
  -d '{"amount_micros":1000000,"reason":"local demo credits"}'
```

Set an optional monthly budget through
`PUT /v1/admin/tenants/{tenant_id}/budget` with
`{"monthly_budget_micros":5000000}`. Usage is available from
`GET /v1/usage?group_by=day` or `group_by=model`; amounts are integer
micro-dollars. `WATCHTOWER_MARKUP_BPS` and
`WATCHTOWER_PLATFORM_FEE_PER_STEP_MICROS` configure managed markup and the
per-successful-model-step fee. Price rates are snapshotted per attempt, so
editing a model price does not change historical accounting.

Submit a plain run and poll it:

```sh
curl -X POST http://localhost:8000/v1/runs \
  -H 'Authorization: Bearer <TENANT_API_KEY>' \
  -H 'Idempotency-Key: demo-run-1' \
  -H 'Content-Type: application/json' \
  -d '{"input":"Say hello"}'

curl http://localhost:8000/v1/runs/<RUN_ID> \
  -H 'Authorization: Bearer <TENANT_API_KEY>'
```

Saved agents are published as immutable versions. A run without an explicit
version resolves to the latest version when first accepted:

```sh
curl -X POST http://localhost:8000/v1/agents/support/versions \
  -H 'Authorization: Bearer <TENANT_API_KEY>' \
  -H 'Content-Type: application/json' \
  -d '{"system_prompt":"Answer support questions","tools":["create_ticket"],"limits":{"max_steps":8}}'

curl -X POST http://localhost:8000/v1/runs \
  -H 'Authorization: Bearer <TENANT_API_KEY>' \
  -H 'Content-Type: application/json' \
  -d '{"agent":"support","input":"Help me with my order"}'
```

Inspect tenant runs with `GET /v1/runs?status=queued&agent=support` and
`GET /v1/runs/{id}/steps`. Cancel with `POST /v1/runs/{id}/cancel`; an active
provider or tool call is allowed to finish, and cancellation is applied before
the next step.

New run submissions are capped at 1 MiB by default and limited to 60 requests
per tenant per 60-second token-bucket window. Tenants have a default maximum of
10 queued or running runs. Override the request and rate defaults with
`WATCHTOWER_MAX_REQUEST_BYTES`, `WATCHTOWER_SUBMISSION_RATE_LIMIT`, and
`WATCHTOWER_SUBMISSION_RATE_WINDOW_S`. Compose runs one worker process by
default; `WATCHTOWER_WORKER_CONCURRENCY` sets the Taskiq worker process count.

Run inputs can set `limits.max_cost_micros` to cap a run. Budget and credit
reservations occur before each model dispatch; tool steps are not charged.
Unknown provider outcomes keep estimated monthly exposure reserved, while
failed calls release their credit hold. The local Fake provider returns a
deterministic plain-text answer. Tool-loop
and crash-recovery tests script the Fake provider and exercise an idempotent
mock ticket endpoint; a Compose smoke check also exercises the live mock-tools
service.

## Register a tool

Tools are tenant-scoped. For the local mock service, register its exact
internal Compose URL:

```sh
curl -X POST http://localhost:8000/v1/tools \
  -H 'Authorization: Bearer <TENANT_API_KEY>' \
  -H 'Content-Type: application/json' \
  -d '{
    "name":"create_ticket",
    "description":"Create a support ticket",
    "url":"http://mock-tools:8081/tools/create_ticket",
    "input_schema":{
      "type":"object",
      "properties":{
        "subject":{"type":"string"},
        "description":{"type":"string"}
      },
      "required":["subject","description"],
      "additionalProperties":false
    }
  }'
```

Bearer tokens are optional. If a tool needs one, use
`"auth":{"type":"bearer","secret":"<TOOL_TOKEN>"}`. Watchtower encrypts that
token with `WATCHTOWER_MASTER_KEY` and never returns it from the API.
Production tool URLs must use HTTPS. The only local HTTP exception is the
exact Compose mock service URL above; redirects are not followed.

## Providers, retries, and tenant keys

The Fake provider remains enabled for local tests. For deployment-managed
credentials, set `WATCHTOWER_OPENAI_API_KEY` with
`WATCHTOWER_OPENAI_BASE_URL` for an OpenAI-compatible endpoint, and/or set
`WATCHTOWER_GEMINI_API_KEY`. Only use compatible endpoints whose enforced
output-token limits and token-usage reporting match the configured billing
prices. These endpoints are trusted deployment configuration.

Tenants can save a provider key with `PUT /v1/provider-credentials`:

```sh
curl -X PUT http://localhost:8000/v1/provider-credentials \
  -H 'Authorization: Bearer <TENANT_API_KEY>' \
  -H 'Content-Type: application/json' \
  -d '{"provider":"gemini","api_key":"<TENANT_PROVIDER_KEY>"}'
```

The API returns provider and last-four metadata only. `GET` lists active
credentials; `DELETE /v1/provider-credentials/{id}` revokes one. BYOK requests
never fall back to deployment credentials. Keep `WATCHTOWER_MASTER_KEY`
stable: changing it makes stored tool and provider credentials undecryptable.

Run submissions accept a `model_policy` with `mode` set to `fixed`,
`fallback_chain`, `tier`, or `auto`. Transient failures are retried with
persisted jittered backoff (`WATCHTOWER_MAX_MODEL_ATTEMPTS`,
`WATCHTOWER_RETRY_BASE_S`, and `WATCHTOWER_RETRY_CAP_S`); tool retries use
`WATCHTOWER_MAX_TOOL_ATTEMPTS`. Provider circuit breakers are in-process per
worker, so separate workers may make independent probe decisions.
Administrators can inspect exhausted model retries at
`GET /v1/admin/dead-letters` and replay one with an `Idempotency-Key` at
`POST /v1/admin/dead-letters/{run_id}/replay`.

## Use the operator console

Start the API stack as above, then run the React console from a second terminal:

```sh
cd frontend
npm install
npm run dev
```

Open the Vite URL printed by npm (normally `http://localhost:5173`). It proxies
the API routes to `localhost:8000`, so no API CORS configuration is needed.
See [frontend/README.md](frontend/README.md) for supported workflows. Admin and tenant credentials stay in browser memory and must be
entered again after a reload.

## Verify

```sh
uv run ruff check .
uv run pyright
uv run pytest -q
docker compose config --quiet
```

The integration suite uses real Postgres and Redis through Testcontainers.

## Example agents and client demo

Example immutable agent configs are in `examples/agents/`. After creating a
tenant, registering the `create_ticket` tool where needed, and topping up its
credits, publish an example and submit a run:

```sh
export WATCHTOWER_API_KEY='<TENANT_API_KEY>'
uv run python examples/client_demo.py --agent data-extraction \
  --input 'Extract the order number and requested delivery date.'
```

The demo prints the terminal run and model-grouped cost usage. It also prints
the local Jaeger and Grafana URLs; search traces using the run ID and inspect
the cost panels. `support-triage` and `chaos-test` are available as alternate
agent names. The chaos agent's fake tool call behavior is enabled only when
`WATCHTOWER_FAKE_TOOL_CALLS_ENABLED=true`.

## M6 verification and benchmark

`tests/chaos/README.md` documents the process-level chaos gate (1,000 runs,
four worker containers, 5% transient errors, `SIGKILL`, Redis flush, and ten
repetitions). For measured load results and benchmark setup, see
`docs/M6-verification.md`. Measurements are local-environment-specific and are
not model-quality claims.
