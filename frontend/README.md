# Watchtower frontend

The M1 operator console is a React + TypeScript app using TanStack Query,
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

## Workflows and M1 limits

- Provision a tenant, connect with a tenant API key, and issue/list/revoke keys.
- Register, list, and delete tenant tools. The local mock-ticket example uses
  `http://mock-tools:8081/tools/create_ticket` from the API/worker network.
- Submit text, JSON, or messages input and poll a run until it succeeds or
  fails. Tool permission is opt-in per run.
- See API liveness and dependency readiness independently.

M1 has no run-list or step-trace API, so the console follows the run currently
submitted in the tab rather than showing durable run history. The Fake provider
does not invoke tools by itself. API keys and tool bearer secrets are kept in
memory and are cleared on disconnect or page reload; tenant keys must be entered
again after a reload.

## Checks

```sh
npm run lint
npm run build
```
