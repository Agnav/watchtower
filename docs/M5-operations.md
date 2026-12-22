# M5 delivery and operations

## Signed run webhooks

Create or rotate a project signing secret with
`POST /v1/projects/{project_id}/webhook-secret`. The
response includes the new secret exactly once; store it securely.
`GET /v1/projects/{project_id}/webhook-secret` returns configuration metadata only. A run submission may
include `webhook_url` after a secret has been configured. The URL is immutable
for that run and is checked using the same outbound destination policy as tools.

Every accepted terminal transition creates a durable event. The body is kept
byte-for-byte stable across retries. Each attempt sends:

- `X-Watchtower-Event-Id`: stable event ID; deduplicate on this value.
- `X-Watchtower-Timestamp`: Unix timestamp in seconds for this attempt.
- `X-Watchtower-Signature`: `v1=` followed by the lowercase hex HMAC-SHA256.

To verify, compute HMAC-SHA256 with the project secret over the ASCII timestamp,
a literal period (`.`), and the exact raw HTTP request body bytes. Compare the
hex digest to the signature using a constant-time comparison. Reject stale
timestamps according to the receiver's tolerance and deduplicate event IDs.
Retries retain the event ID and body but use a fresh timestamp and signature.
An admin replay creates a new event ID. Delivery retries timeouts and non-2xx
responses up to eight attempts; polling remains authoritative if delivery is
exhausted. Admins can inspect status and safe error metadata at
`GET /v1/projects/{project_id}/webhook-deliveries`.

## Traces, metrics, and retention

The API accepts W3C `traceparent`/`tracestate` context and carries trace context
into model and tool spans. Configure `WATCHTOWER_OTEL_EXPORTER_OTLP_ENDPOINT`
to export traces (Compose defaults to Jaeger). Structured event logs include
only operational identifiers and safe metadata, never prompts, completions,
tool payloads, or secrets.

Prometheus scrapes the internal `metrics-exporter` service. Grafana is available
locally at port 3000; set `WATCHTOWER_GRAFANA_USER` and
`WATCHTOWER_GRAFANA_PASSWORD` outside local development. The exporter is not
published on the host. Metrics use low-cardinality operational labels and do
not include tenant IDs or credential identifiers.

`WATCHTOWER_PAYLOAD_RETENTION_DAYS` controls the age threshold for terminal run
input, result, and step request/response payloads. Active runs, dead-lettered
runs still eligible for replay, and runs with pending webhook deliveries are
preserved. Purging leaves run status, errors, trace metadata, accounting, and
delivery records intact.
