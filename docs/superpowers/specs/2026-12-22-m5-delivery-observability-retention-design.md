# M5 Delivery, Observability, and Retention Design

## Intent

Give tenants reliable signed terminal-run callbacks while making system behavior observable and bounding retained prompt/result payloads. Polling remains available whether a callback succeeds or fails.

## Goals

- Add optional per-run webhook URLs, tenant-managed signing secrets, durable delivery events, bounded retries, and admin visibility for exhausted deliveries.
- Preserve trace context from submission through model/tool steps; emit structured payload-free logs and the M5 Prometheus metrics.
- Provision Prometheus/Grafana locally with a dashboard for run health, latency, retries/fallbacks, spend, dead letters, breakers, recovery, and outbox lag.
- Purge eligible terminal run/step payloads after a configurable retention window while preserving run/accounting/trace metadata, active-run data, replay-eligible data, and delivery records.
- Provide console controls for signing-secret rotation and callback URL configuration.

## Non-goals

- Webhook receiver implementation, guaranteed delivery beyond the configured retry window, user-visible delivery history in the React console, distributed tracing storage operated by Watchtower, or retaining payloads indefinitely.
- Adding tenant identifiers, credentials, prompts, completions, or tool payloads to default logs/traces or high-cardinality metric labels.

## Approaches

- Tenant-managed signing secrets with durable delivery rows and the existing outbox/worker path (chosen): meets tenant isolation and crash recovery guarantees without another task queue.
- A deployment-wide secret: simpler setup, but weakens tenant separation and makes rotation affect every receiver.
- Direct callbacks from the run worker: fewer tables, but couples run progress to network availability and makes delivery recovery/idempotency harder.

## Design

### Signed callbacks

- A run may provide an HTTPS `webhook_url`; apply the existing tool outbound URL policy and connection-time destination guard, reject redirects, and keep the local-demo exception limited to the configured mock service.
- Tenants create/rotate a random signing secret through an authenticated API. Return its value once, store it encrypted with the configured master key, and expose only status/last-four metadata afterward. Rotation always leaves one active secret; there is no separate delete operation. Runs with a callback URL require an active secret at submission.
- On every terminal transition, create a delivery row and `webhook` outbox event in the same transaction. Persist the exact JSON body bytes, stable event ID, run/generation, encrypted signing-secret snapshot, attempt count, and next-attempt time. A later terminal completion after admin replay receives a new event ID; retry attempts reuse it.
- Delivery snapshots use the active secret when that terminal event is committed. The run's callback URL is part of its accepted immutable config, so replay uses that same URL and snapshots the then-active tenant secret for its new terminal event. Previously created pending deliveries keep their original encrypted secret snapshot.
- Sign `timestamp + "." + exact_body` using HMAC-SHA256. Send timestamp, `v1=` signature, and event-ID headers. Attempt at most eight deliveries with capped exponential backoff over about 24 hours. Retry timeouts and non-2xx; keep exhaustion visible to administrators.
- Outbox publication and a delivery sweeper recover lost wake-ups. Delivery workers never sleep while holding a database lease. Rotations do not silently change signatures on already-created delivery events.

### Traces, logs, and metrics

- Store W3C trace context on each run and create a run root span at submission; worker model/tool spans continue that trace and include only safe identifiers, provider/model, attempt, cost, and error metadata.
- Emit structured logs correlated by run, tenant, step, and trace IDs, excluding request/response content and all credentials.
- Use Prometheus client metrics with bounded labels and Redis-backed counters/histogram buckets so API and worker processes contribute to one scrape. Serve metrics through an internal-only exporter; do not publish its port on the host.
- Add Prometheus/Grafana Compose services and provision a dashboard without tenant or credential labels. Document that per-worker circuit-breaker state remains local.

### Payload retention

- Add a positive `WATCHTOWER_PAYLOAD_RETENTION_DAYS` setting and run purge work from the existing sweeper.
- Purge only terminal runs whose retention age has elapsed and which are no longer replay-eligible. Following existing replay behavior, a failed run is eligible only while it remains dead-lettered, uncancelled, and before its deadline; there is no replay-count limit. Preserve active/replayable run input and step payloads. Delivery body/signature state, run status, accounting ledger/attempts, trace identifiers, and non-payload metadata survive purge.
- Make the purge repeatable and bounded; do not delete run, step, billing, or delivery records.

### Console

- Extend Tenant access with one-time webhook-secret create/rotate and metadata display.
- Add an optional callback URL field to run submission. Do not persist the signing secret in browser storage or display it after the one-time reveal.
- Keep operational dashboards in the provisioned Grafana surface; no second React operations dashboard.

## Verification

- Integration tests cover terminal-transition atomicity, exact-body signatures, timeout/non-2xx retry and exhaustion, wake-up recovery, SSRF rejection, secret rotation behavior, trace continuity, metric label safety, and retention exclusions/idempotency.
- Run backend lint/full integration suite/Compose validation and frontend lint/build before marking M5 PRD items complete.
