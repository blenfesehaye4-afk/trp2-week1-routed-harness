# Copperline Pi Model-Routing Harness (`trp2-week1-routed-harness`)

Harbor-compatible Pi (`1.8.0`) extension, policy engine, and evaluation harness for `$0` two-provider model routing across **OpenRouter (`:free`)** and **Google AI Studio (`gemini`)**.

## Key Documents & Deliverables

- **[docs/MODEL_RECOMMENDATION.md](docs/MODEL_RECOMMENDATION.md)** — Recommended `$0` two-provider pair (`openrouter/nvidia/nemotron-3.5-super-vl:free` vs. `gemini/gemini-3.8-flash`), `>= 3x` published reference price spreads checked `2026-12-11`, empirical evidence, and observed rate limits.
- **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)** — ~1-page architecture overview, Mermaid lifecycle diagram, `413`/`429`/`503`/`401`/`402`/`403`/`404` error-handling matrix, `$0` actual vs. published reference spend accounting, and `key_label` replay logging.
- **[PREDICTIONS.md](PREDICTIONS.md)** — Calibrated failure hypotheses and pre-final benchmark predictions.
- **[interim/](interim/ADMISSION.md)** — Interim Week 1 world admissions ([ADMISSION.md](interim/ADMISSION.md), [PLAYS.md](interim/PLAYS.md), [SOURCES.md](interim/SOURCES.md), [world.yaml](interim/world/world.yaml)).
- **[scripts/run_week1_final.ps1](scripts/run_week1_final.ps1)** & **[scripts/summarize_harbor_runs.py](scripts/summarize_harbor_runs.py)** — Pre-flight key check, Harbor Docker evaluation runner, and 5-task summary script.

## Core Harness Files

- [policy.json](policy.json) — Routing policy (`actual_billing_mode: "free_tier_zero_usd"`, reference pricing, sensitive-path floors, step-up/down thresholds, cache-hold rules, and provider soft budgets).
- [plugin/index.ts](plugin/index.ts) & [plugin/engines.ts](plugin/engines.ts) — Pi routing extension (`heuristic-v1` and `llm-advisor-v1`), `turn_end` cross-provider pre-staging, error recovery, and `decisions.jsonl` / `receipt.json` trace emission.
- [harbor_adapter/routed_pi.py](harbor_adapter/routed_pi.py) — Harbor `BaseAgent` / `Pi` adapter (`harbor_adapter.routed_pi:RoutedPiAgent`) forwarding keys and mounting the extension inside containers.
- [tests/verify_router.py](tests/verify_router.py) — Unit tests for policy math, error guardrails, key rotation labels, adapter wiring, and Harbor summary accounting.

## Reproduction Steps (Windows PowerShell)

1. **Export API keys** (never commit keys or `.env` files; comma-separated `*_API_KEYS` enables multi-key rotation):

   ```powershell
   $env:OPENROUTER_API_KEY = "..."
   $env:GEMINI_API_KEY = "..."
   ```

2. **Run local unit tests & verify key health** (pre-flight check runs before any Docker boot):

   ```powershell
   .venv\Scripts\python.exe -B -m unittest -v tests\verify_router.py
   powershell -ExecutionPolicy Bypass -File scripts\run_week1_final.ps1 -Phase check-keys
   ```

3. **Run Harbor evaluation on the 5 official held-out SWE-rebench tasks** (`copier-org__copier-2646`, `nesquena__hermes-webui-330_interface`, `pyinfra-dev__pyinfra-1679_interface`, `olofk__fusesoc-776_interface`, `sigma67__ytmusicapi-909_interface`):

   ```powershell
   # 1. Oracle sanity baselines (skips tasks already completed with reward = 1.0)
   powershell -ExecutionPolicy Bypass -File scripts\run_week1_final.ps1 -Phase oracle

   # 2. Single-task live smoke validation
   powershell -ExecutionPolicy Bypass -File scripts\run_week1_final.ps1 -Phase smoke

   # 3. Full 5-task routed evaluation
   powershell -ExecutionPolicy Bypass -File scripts\run_week1_final.ps1 -Phase routed

   # 4. Generate Markdown summary table across jobs/
   .venv\Scripts\python.exe scripts\summarize_harbor_runs.py
   ```
