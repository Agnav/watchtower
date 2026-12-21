# M5 Delivery, Observability, and Retention Plan

## Branch and PR sequence

- Backend: `milestone/m5-delivery-observability`, based on M4 frontend. Implement AG-21 through AG-24 and open the backend PR first.
- Frontend: branch from the M5 backend branch after its PR is open. Add tenant secret rotation and callback URL submission controls, then open a stacked frontend PR.
- Do not merge or rebase either PR.

## Implementation order

1. **Webhook schema and secret lifecycle**
   - Add encrypted tenant webhook-secret fields and metadata.
   - Add delivery records with stable event IDs, body bytes, encrypted secret snapshot, generation, attempt count, due time, status, and safe last-error metadata.
   - Add authenticated one-time secret creation/rotation and metadata endpoints.
   - Accept and validate an optional per-run callback URL; require an active tenant secret.
   - Verify schema migration, secret non-disclosure, tenant isolation, and URL validation.

2. **Atomic terminal event creation and delivery**
   - Add a single ORM helper to persist terminal delivery/outbox records with each terminal transition.
   - Cover success, failure, cancellation, deadline/step-limit, and provider/budget terminal paths.
   - Add outbox publication, delivery task handling, connection-time SSRF enforcement, exact-body HMAC signatures, bounded 8-attempt retry, and delivery exhaustion visibility.
   - Verify signing bytes/headers, retry timing, replay event IDs, and recovery after dropped wake-ups.

3. **Trace and structured-log continuity**
   - Persist W3C trace context at submission and continue it across queued model/tool work.
   - Add safe run/step spans and structured logs without payload or secret fields.
   - Verify traceparent continuity and assert captured logs/spans omit sensitive payloads.

4. **Metrics and dashboard**
   - Instrument required low-cardinality run, step, retry, fallback, cost, breaker, recovery, and outbox metrics across API/worker processes.
   - Add an internal-only metrics exporter and Prometheus/Grafana Compose services with a provisioned dashboard.
   - Verify metric exposition, no tenant/credential labels, Compose configuration, and dashboard provisioning.

5. **Payload retention**
   - Add a positive retention-days setting and bounded idempotent purge in the sweeper.
   - Preserve active runs, dead-letter replay-eligible payloads, and durable delivery records; clear expired terminal input/result/step payloads only.
   - Verify eligibility boundaries, outstanding delivery preservation, and repeat purge behavior.

6. **M5 frontend**
   - Add one-time webhook-secret create/rotate and metadata display to Tenant access.
   - Add optional webhook URL input to run submission without persisting secret material.
   - Verify frontend lint/build and document the workflows.

## Release checks

- Run focused integration tests after each backend unit, then the complete backend suite, Ruff, and Compose validation.
- Run frontend lint/build after UI implementation.
- Mark AG-21–AG-24 complete only after all listed checks pass and record exact evidence in `PRD.md`.
