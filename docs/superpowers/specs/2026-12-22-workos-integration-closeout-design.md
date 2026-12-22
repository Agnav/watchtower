# WorkOS integration closeout

## Intent

Complete the WorkOS organization and project-tenancy experience so a user can
sign in, onboard into an organization, access only authorized projects, manage
members and invitations, and use project-scoped API keys. Remove remaining
integration gaps and provide reliable regression coverage.

## Goals

- Verify AuthKit login, callback state validation, session cookies, onboarding,
  and logout behavior with a fake identity provider.
- Verify organization membership and project access isolation, including
  invitation acceptance and selected-project access.
- Fix any defects exposed by those tests and by the existing migrated
  project-scoped integration suite.
- Update remaining user-facing examples and run the complete backend and
  frontend checks.

## Non-goals and constraints

- Do not add an admin token, global tenant-creation API, or compatibility
  workaround for those removed flows.
- Keep browser administration session-based and project API keys scoped to one
  project.
- Preserve unrelated local changes and existing untracked documents.
- Do not push changes.

## Approaches

1. **Full integration closeout (chosen):** audit sign-in through project use,
   add fake-WorkOS coverage for onboarding, sessions, membership isolation, and
   invitations, fix failures, update remaining user-facing paths, and run all
   checks. This validates the complete user journey.
2. **Test-only closeout:** add WorkOS tests and run them without reviewing
   remaining user-facing paths or route aliases. This is faster but can leave
   integration gaps undiscovered.

## Implementation calls

- Use the existing identity-provider boundary and fake provider; tests must not
  call WorkOS.
- Seed test organizations/projects directly where endpoint behavior does not
  require onboarding, and exercise real AuthKit routes for onboarding/session
  behavior.
- Commit each verified, meaningful slice separately; keep unrelated changes out
  of commits.
- Report any unresolved failing checks or design-level security concerns rather
  than bypassing them.
