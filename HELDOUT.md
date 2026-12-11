# Held-Out Benchmark Tasks (`week1-final`)

This file locks in the **5 official SWE-rebench held-out tasks** prior to running **Baseline A**, **Baseline B**, and **Best** (`heuristic-v1`).

| # | Harbor Task Reference | Short Task ID | Environment | Target Agent Image / Notes |
| :-: | :--- | :--- | :--- | :--- |
| 1 | `swe-rebench/copier-org__copier-2646` | `copier-org__copier-2646` | Docker (`--no-force-build`) | Python templating; Oracle verified `1.0` |
| 2 | `swe-rebench/nesquena__hermes-webui-330_interface` | `nesquena__hermes-webui-330_interface` | Docker (`--no-force-build`) | Web UI repository; Oracle verified `1.0` |
| 3 | `swe-rebench/pyinfra-dev__pyinfra-1679_interface` | `pyinfra-dev__pyinfra-1679_interface` | Docker (`--no-force-build`) | Automation/deploy engine |
| 4 | `swe-rebench/olofk__fusesoc-776_interface` | `olofk__fusesoc-776_interface` | Docker (`--no-force-build`) | HDL package manager / build tool |
| 5 | `swe-rebench/sigma67__ytmusicapi-909_interface` | `sigma67__ytmusicapi-909_interface` | Docker (`--no-force-build`) | Python API client library |

## Execution Rules

1. **Fixed held-out set:** All three system configurations (`baseline-a`, `baseline-b`, `best`) evaluate the exact same 5 tasks listed above.
2. **Harbor configuration:** `--env docker`, `--no-force-build`, `--environment-build-timeout-multiplier 2.0`, `--agent-setup-timeout-multiplier 3.0`, executed via [scripts/run_week1_final.ps1](scripts/run_week1_final.ps1).
3. **Export & summary:** Completed trials export sanitized outputs to `runs/<config>/<task_id>/` and `Best` per-turn traces to `traces/<task_id>.jsonl` via [scripts/export_runs_and_traces.py](scripts/export_runs_and_traces.py), summarized directly by [scripts/summarize_harbor_runs.py](scripts/summarize_harbor_runs.py).
