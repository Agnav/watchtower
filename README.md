# Watchtower local demo

Watchtower accepts asynchronous runs and stores their progress in Postgres.
Taskiq/Redis carries wake-ups; the outbox publisher and sweeper recover work
that is delayed or lost. The local stack also starts an idempotent mock ticket
service for tool calls.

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

The local Fake provider returns a deterministic plain-text answer. Tool-loop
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

## Verify

```sh
uv run ruff check .
uv run pytest -q
docker compose config --quiet
```

The integration suite uses real Postgres and Redis through Testcontainers.
