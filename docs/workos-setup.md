# WorkOS setup

Watchtower uses WorkOS AuthKit for browser sign-in and WorkOS User Management for
organization membership, roles, and invitations. The application does not provide
a global administrator token or a tenant-creation endpoint.

## Dashboard configuration

1. Create or select a WorkOS project and enable **User Management / AuthKit**.
2. Configure the redirect URI to exactly match
   `WATCHTOWER_WORKOS_REDIRECT_URI` (for local development:
   `http://localhost:8000/auth/callback`).
3. Add the frontend origin as an allowed AuthKit redirect destination
   (`http://localhost:5173/` locally, or the deployed console origin).
4. Create organization membership roles with slugs `admin` and `member`.
   Watchtower treats `admin` as organization-wide administration and `member`
   as project-scoped access.
5. Copy the WorkOS API key and Client ID into the environment. Set
   `WATCHTOWER_WORKOS_COOKIE_PASSWORD` to a stable, high-entropy value supported
   by WorkOS session sealing. Keep it secret and do not rotate it without
   planning for existing browser sessions to be invalidated.
6. Set `WATCHTOWER_WORKOS_ISSUER` and, when needed,
   `WATCHTOWER_WORKOS_JWKS_URL` to the issuer and JWKS URL for the WorkOS
   environment. WorkOS must be configured to issue tokens for the same Client
   ID used by Watchtower.
7. Set `WATCHTOWER_WORKOS_FRONTEND_URL` to the console URL and
   `WATCHTOWER_SESSION_COOKIE_SECURE=true` outside local HTTP development.

For local development, set these variables in the environment used by the API;
the Docker Compose API service forwards them. A stable
`WATCHTOWER_MASTER_KEY` is also required to decrypt stored provider and tool
credentials.

## Organization and project hierarchy

- The first user who signs in without an existing or pending organization
  membership receives a WorkOS organization and becomes its `admin`. Watchtower
  creates a `Default` project for that organization.
- Users arriving through an invitation join the inviter's organization. The
  invitation's Watchtower project scope is applied after successful acceptance.
- Organization membership and role are managed by WorkOS. Watchtower stores
  project-access assignments locally. An active non-admin without an explicit
  Watchtower access record sees no projects; invitation tokens not recorded by
  Watchtower are rejected.
- Projects own agents, tools, runs, API keys, webhook secrets, budgets, and
  execution limits. Provider credentials and the internal credit ledger remain
  organization-level. BYOK provider usage is not subject to a Watchtower
  platform fee.
- Archiving a project prevents new execution, replay, and webhook delivery
  attempts. Historical records remain available for reads; external calls that
  already started cannot be recalled.

## Operational notes

The callback uses OAuth state validation and a sealed, HTTP-only session cookie.
Use HTTPS and secure cookies in production. Do not expose the WorkOS API key,
cookie password, or `WATCHTOWER_MASTER_KEY` to the frontend. The console keeps
no bearer token or tenant API key in browser storage.

Every authenticated human request checks the user's active membership in the
selected WorkOS organization. Membership removal or deactivation therefore
blocks subsequent requests even while the user's signed session remains
unexpired. If WorkOS membership lookup is unavailable, human requests fail
closed with an identity-unavailable response. For emergency revocation, also
revoke the user's WorkOS sessions from the WorkOS dashboard.
