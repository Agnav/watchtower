from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parent


def read_config(name: str) -> dict[str, Any]:
    config_path = ROOT / "agents" / f"{name}.json"
    with config_path.open(encoding="utf-8") as config_file:
        value = json.load(config_file)
    if not isinstance(value, dict):
        raise ValueError(f"Agent configuration must be an object: {config_path}")
    return value


def main() -> None:
    parser = argparse.ArgumentParser(description="Publish an example agent and submit one run.")
    parser.add_argument("--agent", choices=("support-triage", "data-extraction", "chaos-test"))
    parser.add_argument("--input", default="Summarize this example request.")
    parser.add_argument("--timeout-seconds", type=float, default=180)
    args = parser.parse_args()

    api_key = os.getenv("WATCHTOWER_API_KEY")
    if not api_key:
        parser.error("set WATCHTOWER_API_KEY to an existing project API key")
    project_id = os.getenv("WATCHTOWER_PROJECT_ID")
    if not project_id:
        parser.error("set WATCHTOWER_PROJECT_ID to the project ID for that API key")
    project_path = f"/v1/projects/{project_id}"
    base_url = os.getenv("WATCHTOWER_BASE_URL", "http://127.0.0.1:8000")
    auth = {"Authorization": f"Bearer {api_key}"}
    agent_name = args.agent or "data-extraction"
    config = read_config(agent_name)

    with httpx.Client(base_url=base_url, timeout=30) as client:
        version_response = client.post(
            f"{project_path}/agents/{agent_name}/versions",
            headers=auth,
            json=config,
        )
        version_response.raise_for_status()
        submitted = client.post(
            f"{project_path}/runs",
            headers=auth,
            json={"agent": agent_name, "input": args.input},
        )
        submitted.raise_for_status()
        run_id = submitted.json()["run_id"]
        deadline = time.monotonic() + args.timeout_seconds
        while time.monotonic() < deadline:
            status_response = client.get(f"{project_path}/runs/{run_id}", headers=auth)
            status_response.raise_for_status()
            run = status_response.json()
            if run["status"] in {"succeeded", "failed", "cancelled"}:
                usage_response = client.get(
                    f"{project_path}/usage",
                    headers=auth,
                    params={"group_by": "model"},
                )
                usage_response.raise_for_status()
                print(json.dumps({"run": run, "usage": usage_response.json()}, indent=2))
                print(
                    f"Inspect trace in Jaeger: {os.getenv('WATCHTOWER_JAEGER_URL', 'http://127.0.0.1:16686')}"
                )
                print("Inspect the cost and run panels in Grafana: http://127.0.0.1:3000")
                return
            time.sleep(0.5)
    raise TimeoutError(f"run {run_id} did not finish before the timeout")


if __name__ == "__main__":
    main()
