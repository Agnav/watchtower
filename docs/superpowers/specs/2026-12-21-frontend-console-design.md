# Watchtower M1 Frontend Console

## Intent

Add a small React console for operators to exercise the existing M1 API without
curl. Keep the work on `milestone/m1-frontend-console`; do not change backend
behavior or expose secrets in browser persistence.

## Goals

- Provide screens for tenant/API-key access, tool management, run submission and
  run polling, and API readiness.
- Use React, TypeScript, TanStack Query, Zustand, shadcn/ui, and Tailwind.
- Keep tenant credentials in memory only; clear cached tenant data when the
  credential changes or is disconnected.
- Preserve API error messages and validation details in actionable UI feedback.
- Run locally through Vite with a same-origin proxy to the Compose API.

## Non-goals and limits

- No human login, server-side session, authorization changes, backend CORS
  changes, run-list/history endpoint, or step-trace endpoint.
- The default Fake provider does not call tools. Tool availability can be
  configured for a run, but the UI must not imply that a tool will be invoked.
- No credential values in localStorage, sessionStorage, persisted query cache,
  URLs, or logs. A key received on creation is displayed once and held only in
  component memory until dismissed.

## Approved approach

Use a Vite React/TypeScript app in `frontend/` and proxy `/v1`, `/healthz`, and
`/readyz` to `http://localhost:8000`. Use feature-oriented folders:
`features/access`, `features/tools`, `features/runs`, and `features/status`;
shared typed API, query setup, and reusable UI live under `lib/` and `components/`.
TanStack Query owns server data and run polling. Zustand owns the current
in-memory API credential and connection mode. shadcn/ui primitives and Tailwind
provide a restrained responsive console.

The visual direction is warm gray application chrome, white work surfaces,
charcoal text, blue actions, and monospace identifiers and JSON. The run form
and active run result sit side by side on wide screens and stack on narrow ones.

## Supported workflows

- Create a tenant using the admin bearer token; reveal/copy its first API key
  once. Connect using a tenant key and disconnect/change it.
- List, create, and revoke tenant API keys. Newly created key values are shown
  once and not cached.
- List, register, and delete tools, including JSON Schema, auth mode, bearer
  secret, timeout, and a local mock-ticket example.
- Submit one of the API's supported input shapes, allowed tool names, model
  policy, limits, and optional idempotency key. Show accepted run ID and poll
  status until terminal success/failure; expose result/error clearly.
- Show liveness and readiness independently. Readiness is public in the current
  API; tenant-specific screens require tenant credentials.

## Security and consistency

- API clients add bearer credentials only at request time from in-memory state.
- On connect/disconnect/key change, cancel/remove tenant-scoped queries before
  exposing data for the next credential.
- Never put admin or tenant credentials in a URL or query key. Do not include
  auth values in error text, toast copy, or console output.
- Distinguish run submission acceptance from terminal execution; poll at a
  bounded interval and stop on succeeded/failed.
- Handle 401, 404, 409 idempotency conflicts, 422 validation errors, network
  failures, and unready service states without losing form data unnecessarily.

## Implementation plan and commit boundaries

1. Scaffold Vite, TypeScript, Tailwind, shadcn-compatible primitives, the
   responsive shell, API client, query provider, Zustand connection state, and
   Vite proxy. Verify lint/typecheck/build; commit foundation.
2. Implement tenant creation, connect/disconnect, and API-key management with
   secret-once presentation and query isolation. Verify key lifecycle flows;
   commit access workflows.
3. Implement tool list/create/delete and example mock tool. Verify schema,
   none/bearer auth UI, timeout validation, and response refresh; commit tool
   workflows.
4. Implement run submission, active run status polling, result/error display,
   and readiness indicators. Verify accepted, terminal, 401, 409, 422, and
   network states; commit run workflows.
5. Run lint, typecheck, production build, and browser smoke checks against the
   local Compose API when available; document evidence and commit final polish.

## Open implementation choices

- Use existing shadcn/ui components if a shadcn setup can be generated
  consistently; otherwise add a small set of local shadcn-style primitives
  rather than adopting an unrelated component framework.
- Select package versions compatible with the installed Node/npm environment
  and pin them in the frontend lockfile.
