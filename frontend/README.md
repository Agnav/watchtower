# Watchtower frontend

The Watchtower operator console is a React + TypeScript app using TanStack Query,
Zustand, shadcn/ui, and Tailwind CSS.

## Run locally

1. Start the Watchtower API stack from the repository root:

   ```sh
   docker compose up --build -d
   ```

2. Use Node.js 20.19+ and npm to start the console:

   ```sh
   cd frontend
   npm install
   npm run dev
   ```

Open the Vite URL (normally `http://localhost:5173`). Vite proxies `/v1`,
`/healthz`, and `/readyz` to `http://localhost:8000`; the API does not need CORS
changes.

The local API Compose configuration uses `local-admin-token` as its demo admin
token. Do not use that default outside the local demo.

## Workflows and current limits

- Provision a tenant, connect with a tenant API key, and issue/list/revoke keys.
- Register, list, and delete tenant tools. The local mock-ticket example uses
  `http://mock-tools:8081/tools/create_ticket` from the API/worker network.
- Submit text, JSON, or messages input and poll a run until it succeeds or
  fails. Tool permission is opt-in per run.
- Publish immutable saved-agent versions and submit runs with the latest version.
- Browse/filter run history, inspect ordered step status, and request cancellation.
- Review credit balance, monthly budget, confirmed spend, unresolved estimated
  exposure, and configured model prices on the Usage page.
- Store, inspect metadata for, and revoke tenant-owned provider keys from
  Tenant access. Full provider secrets are not shown after saving.
- Create or rotate a webhook signing secret from Tenant access. Save the
  one-time value before dismissing it; only its last four characters remain
  visible afterward.
- Add an optional callback URL when submitting a run. Terminal callbacks are
  signed and retried; polling remains available if delivery is exhausted.
- See API liveness and dependency readiness independently.

The Fake provider does not invoke tools by itself. API keys and tool bearer
secrets are kept in memory and are cleared on disconnect or page reload; tenant
keys must be entered again after a reload. Cancellation is observed at a step
boundary and does not stop an external call already in progress.
Usage is reported in integer micro-dollars by the API and displayed as dollars
with six decimal places. Pricing and credit top-ups are administrator-managed
through the API; tenant users can view, but not change, them in the console.
Provider keys are tenant-managed in the console; model routing and deployment
provider configuration remain administrator-managed.
Webhook signing secrets are tenant-managed and held only in page memory when
first revealed. A callback URL requires an active webhook secret.

## Checks

```sh
npm run lint
npm run build
```
