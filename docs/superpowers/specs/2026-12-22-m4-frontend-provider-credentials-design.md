# M4 Frontend Provider Credentials Design

## Intent

Let connected tenant operators store and revoke BYOK provider keys from the existing Tenant access page, without exposing stored secrets after submission.

## Approaches

- Extend Tenant access with provider-key controls (chosen): keeps tenant credentials together and uses existing tenant connection/API patterns.
- Add a separate provider-credentials page: separates the surface but adds navigation for a small credential workflow.
- Leave BYOK API-only: avoids UI changes but makes the M4 tenant key-management capability unavailable in the console.

## Scope and constraints

- Add a provider selector and one-time secret input, list active provider plus last-four metadata, and support revocation with confirmation.
- Keep key input only in component state, clear it after submission and tenant disconnect, and never put it in query keys, persisted state, or rendered output after save.
- Use existing React Query and API client conventions; require an active tenant connection.
- Do not add pricing, routing, or provider availability controls; those remain API/deployment-managed.
- Verify with frontend lint and production build.
