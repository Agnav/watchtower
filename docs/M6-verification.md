# M6 verification and load measurements

## Local CI checks

The regular GitHub Actions workflow runs Ruff, strict Pyright on `src/`, the
Postgres/Redis Testcontainers suite, and the frontend lint/build. The scheduled
and manually dispatchable M6 chaos workflow runs the full process-level gate.

Run the full chaos gate locally with:

```sh
uv run python tests/chaos/run_chaos.py --runs 1000 --repetitions 10
```

For a development smoke pass, use the reduced command in
[`tests/chaos/README.md`](../tests/chaos/README.md). Smoke results do not replace
the ten-repetition acceptance gate.

## Load benchmark method

Start a dedicated local Compose project with the Fake provider and a high
submission limit. The benchmark uses no external provider:

```sh
WATCHTOWER_SUBMISSION_RATE_LIMIT=100000 \
WATCHTOWER_FAKE_FAILURE_PROBABILITY=0 \
WATCHTOWER_FAKE_LATENCY_S=0 \
WATCHTOWER_DATABASE_POOL_SIZE=10 \
WATCHTOWER_DATABASE_POOL_MAX_OVERFLOW=10 \
docker compose --project-name watchtower-m6-benchmark up \
  --build --detach --wait --scale worker=4
```

Then run 250 plain Fake-provider runs (or pass `--runs N`) across up to 50
funded tenants with 100 concurrent submission clients:

```sh
WATCHTOWER_BASE_URL=http://127.0.0.1:8000 \
WATCHTOWER_DATABASE_URL=postgresql+asyncpg://watchtower:watchtower@127.0.0.1:15432/watchtower \
uv run python benchmarks/run_m6.py --runs 250
```

The script reports submission request p95 and aggregate accepted submissions
per second. For each persisted model step, gateway overhead is computed as
`step duration - sum(model attempt duration)`, floored at zero; this removes the
recorded provider-call intervals while retaining database, queue, and internal
orchestration overhead. The Fake provider is local, so this measurement is not
representative of network/provider latency. Save the JSON output with the
environment details below when recording a result.

### Measured local result

Measured on 2026-12-22 from base commit `46fb84e` plus the then-current
uncommitted M6 changes, Ubuntu 7.0.0-43-generic
(x86_64), Intel Core i5-1035G1 (8 logical CPUs), 10 GiB RAM with about 1.9 GiB
available at measurement time, Docker Compose v5.6.1, Python 3.13.15. This is a
resource-constrained local laptop result, not a production capacity estimate.

Unedited benchmark JSON:

```json
{
  "runs_requested": 250,
  "runs_terminal": 250,
  "submission_p95_ms": 3792.724,
  "gateway_step_overhead_p95_ms": 106.068,
  "sustained_submissions_per_second": 49.356,
  "submission_elapsed_seconds": 5.065,
  "sampled_model_steps": 250,
  "routing_cost_comparison": {
    "method": "Fake price table; 800 input and 150 output tokens; managed key; 20% markup; $0.001 platform fee per successful model step.",
    "rates_micros_per_1k": {
      "cheap": {"input": 100, "output": 200},
      "balanced": {"input": 250, "output": 500},
      "premium": {"input": 800, "output": 1600}
    },
    "quality_claim": "none; cost-only comparison",
    "costs_micros": {
      "fixed_cheap": 1132,
      "fixed_balanced": 1330,
      "fixed_premium": 2056,
      "tier_cheap_small_input": 1132,
      "auto_large_input_balanced": 1990
    }
  }
}
```

The run completed successfully, but all three numeric goals were missed:
submission p95 was 37.9× the 100 ms goal, gateway step-overhead p95 was 2.1×
the 50 ms goal, and throughput was 24.7% of the 200 submissions/s goal. Keep
these misses visible; no tuning or extrapolation is represented as passing.

The cost comparison uses a declared Fake price table (micro-dollars per 1,000
tokens): cheap 100/200, balanced 250/500, premium 800/1,600. It compares
fixed/tier/auto route selections for managed keys using 20% markup and a
1,000-micro-dollar platform fee, with 800 input/150 output tokens except for
the 3,000-input auto case. It is a cost-only comparison; it makes no model
quality claim.

## Results

### Full chaos acceptance gate

Command: `uv run python tests/chaos/run_chaos.py --runs 1000 --repetitions 10`
on the same local environment described above, 2026-12-22. All ten isolated
repetitions completed and passed the harness invariants. Every repetition
submitted 1,000 runs, used four worker containers with transient failures,
worker kills/restarts, and a Redis flush. The lower step/ticket counts in
repetitions 7 and 8 are retained as measured; those runs still reached terminal
states and passed the invariants.

| Rep | Runs | Steps | Model attempts | Settled steps | Unique tickets | Ticket requests |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 1,000 | 2,000 | 1,579 | 1,500 | 500 | 500 |
| 2 | 1,000 | 2,000 | 1,589 | 1,500 | 500 | 500 |
| 3 | 1,000 | 2,000 | 1,552 | 1,500 | 500 | 500 |
| 4 | 1,000 | 2,000 | 1,600 | 1,499 | 500 | 500 |
| 5 | 1,000 | 2,000 | 1,548 | 1,500 | 500 | 500 |
| 6 | 1,000 | 2,000 | 1,560 | 1,500 | 500 | 500 |
| 7 | 1,000 | 929 | 789 | 677 | 211 | 214 |
| 8 | 1,000 | 1,881 | 1,505 | 1,406 | 463 | 464 |
| 9 | 1,000 | 2,000 | 1,580 | 1,500 | 500 | 500 |
| 10 | 1,000 | 2,000 | 1,584 | 1,499 | 500 | 500 |

Checks covered terminal state for all runs, contiguous unique step indices,
exactly one settlement for each completed model step, ledger/balance
reconciliation and nonnegative balance, and idempotent ticket keys with no
duplicate ticket creation.

The load benchmark command and unedited output are recorded above. It completed
with 250/250 terminal successes; submission p95, gateway overhead p95, and
throughput missed the stated goals as explicitly reported.

## CI, example, and trace verification

- Added `.github/workflows/ci.yml` for Ruff, strict Pyright, the integration
  suite, frontend lint, and frontend build. Added
  `.github/workflows/m6-chaos.yml` for the scheduled/manual full chaos gate.
- Local CI-equivalent verification passed: `uv run ruff check .`,
  `uv run pyright`, `uv run pytest -q` (71 passed), `docker compose config
  --quiet`, `npm ci`, `npm run lint`, and `npm run build` in `frontend/`.
- All three JSON agent configs parsed. `examples/client_demo.py` published and
  ran `data-extraction` successfully, returning model-grouped cost usage.
- The live API served `/docs` and `/openapi.json` with HTTP 200. Jaeger returned
  the `watchtower` service and trace results; Grafana health returned `ok`.

## Trace and cost walkthrough

Run `examples/client_demo.py` against the local Compose stack with a funded
tenant and `WATCHTOWER_API_KEY`. The output includes terminal run data and
model-grouped usage. Search Jaeger by the printed run ID and use the provisioned
Grafana run/cost panels. This is a walkthrough, not a claim that external
production tracing or deployment has been tested.
