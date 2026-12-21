# M6 process-level chaos test

Run from the repository root:

```sh
uv run python tests/chaos/run_chaos.py
```

The acceptance command runs ten isolated Compose repetitions, each with 1,000
submitted runs and four worker containers. Each repetition injects 5% transient
Fake-provider failures, kills worker containers with `SIGKILL`, flushes Redis
once, and lets the outbox publisher and sweeper recover lost work. It then
checks terminal states, contiguous step indices, unique settlements, balance
reconciliation/non-negativity, and idempotent mock ticket creation.

For a short development pass, scale the workload without changing the
acceptance defaults:

```sh
uv run python tests/chaos/run_chaos.py --runs 25 --repetitions 1
```

The harness builds and runs an isolated Docker Compose project with host ports
derived from the current process ID. It removes only that project and its
dedicated Postgres volume when the repetition finishes. It requires Docker
Compose, `uv`, and the project dependencies; no external model credentials are
used.
