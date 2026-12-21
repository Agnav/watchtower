# AG-06 — Secure client tools design

## Intent

Let a tenant register HTTP tools and let Watchtower safely invoke them as part
of a run. AG-06 delivers the tenant-scoped registry and a durable tool executor;
AG-07 will connect it to the model/tool loop and prove recovery against the
Compose mock service.

## Goals

- Create, list, and delete tenant-owned tool registrations.
- Encrypt tool authentication secrets at rest using AES-256-GCM and a
  deployment-provided 32-byte `WATCHTOWER_MASTER_KEY`.
- Validate tool arguments against the registered JSON Schema.
- POST tool arguments with stable `Idempotency-Key: {run_id}:{step_index}` and
  `X-Watchtower-Run-Id` headers; apply configured auth and timeout.
- Never follow redirects. Cap responses at 256 KB and visibly mark truncation.
- Prevent SSRF by allowing HTTPS only (except exactly
  `http://mock-tools:8081` in local-demo mode), validating the actual connected
  peer IP before sending any request bytes, and rejecting loopback, private,
  link-local, metadata, and other non-public addresses, including IPv6.
- Keep tool secrets out of API responses and normal logs.

## Non-goals

- Tool retries or retry classification; these belong to AG-16.
- Tool/model-loop orchestration and crash recovery across the loop; AG-07.
- Webhook destination checks or provider credential storage.
- Customer-configurable host allowlists in this milestone.

## Constraints

- Preserve the existing FastAPI, SQLAlchemy 2.0 async ORM, Alembic, and `httpx`
  stack; application DB access must use ORM/expression APIs.
- Keep the current tenant API-key authentication model.
- Production destinations must use HTTPS and the outbound IP policy must apply
  at connection time, not only during a prior DNS lookup.
- Local HTTP is allowed only for exactly `http://mock-tools:8081` when
  `WATCHTOWER_LOCAL_DEMO=true`; private peer IPs are permitted only for that
  exact destination. Redirects remain disabled for this exception too.

## Approaches considered

1. **Resolve the hostname, validate it, then use a normal HTTP client.** Small
   implementation, but DNS can change between validation and connection. Not
   acceptable for the required SSRF guarantee.
2. **Validate the connected socket before HTTP bytes are sent (recommended).**
   Use an `httpx` transport backed by a guarded `httpcore` network backend that
   checks the peer address after TCP connect and before returning the stream to
   HTTP Core. This preserves hostname-based TLS verification while preventing
   requests to blocked addresses. Keep redirects disabled and add focused
   tests for actual peer checks.
3. **Allowlist only configured destinations.** Strong and simple for a closed
   deployment, but does not fit a multi-tenant service where customer tool
   endpoints are independently registered.

The user approved approach 2, with the exact Compose mock service as the only
HTTP exception.

## Design

- Add a `tools` table keyed by UUID, tenant ID, and unique tenant/name. Store
  name, description, URL, JSON Schema, auth type, nullable encrypted auth
  secret, and timeout. Tenant-scoped CRUD must not reveal another tenant's
  registrations. Support only `none` and `bearer` auth; bearer requires a
  secret. Listing returns metadata only and never a secret. There is no update
  endpoint in AG-06; delete and recreate to change a registration.
- Add a small crypto module implementing AES-GCM with a random 12-byte nonce
  prepended to ciphertext. Reject missing/invalid master-key configuration
  when a secret is encrypted or decrypted; do not invent a production key.
- Add a tool executor that accepts a registration and call context, checks
  JSON Schema, builds headers, uses a no-redirect async client, applies a
  bounded timeout and response cap, and returns `content` plus an error flag
  suitable for a normalized tool message. Count the 256 KB cap over decoded
  (decompressed) response bytes while streaming; on overflow, stop reading and
  append a visible truncation marker.
- Add a guarded network backend that rejects blocked peer IPs before HTTP
  request data is sent. URL validation also rejects unsupported schemes,
  credentials embedded in URLs, invalid ports, and malformed hosts. The local
  exception is exactly `http://mock-tools:8081` with
  `WATCHTOWER_LOCAL_DEMO=true`; only this exact service destination may use a
  private peer IP. Never follow redirects, including for the exception.
- Add a small Compose mock-tools FastAPI service with an idempotent
  `create_ticket` endpoint and a health endpoint. Keep its state local to the
  process for the M1 demo; use the request idempotency header to return an
  existing ticket on duplicate operations.
- Add Alembic migration and tests for tenant isolation, secret encryption and
  non-disclosure, schema rejection, timeout/redirect behavior, response
  truncation, idempotency headers, and SSRF policy including IPv4 and IPv6.
- AG-07 uses the persisted tool registration in the executor. Its integration
  test injects a failure after the mock side effect but before step
  persistence, then proves recovery creates one ticket and finishes the run.

## Builder choices

- Choose the least brittle supported `httpcore` extension point and pin or
  constrain dependency versions if required.
- Choose conservative default tool timeout and a precise visible truncation
  marker; both remain configurable within bounded limits.
- Keep mock endpoint payloads small and avoid logging request arguments,
  response bodies, or auth headers.

The security review confirmed the calls above: auth modes are limited to
`none`/`bearer`; registrations are replaced by delete-and-create; the response
cap applies to decoded bytes; and the private-network exception is bound to
the exact mock-tools URL and local-demo flag.
