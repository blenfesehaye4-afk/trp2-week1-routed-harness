# Copperline Pi Model-Routing Harness (`trp2-week1-routed-harness`)

Harbor-compatible Pi (`1.8.0`) model-routing extension, policy engine, and held-out evaluation suite routing across **two distinct providers at `$0` actual spend**: **Kilo AI Gateway public free pool (`200` req/hr per IP, no key required)** (`kilo/nvidia/nemotron-3.5-lightning:free`) and **Google AI Studio direct free tier** (`gemini/gemini-3.8-flash`), with optional OpenRouter `:free` backup.

## Pinned Versions & Adapter

- **Pinned Pi:** `@earendil-works/pi-coding-agent@1.8.0`
- **Pinned Harbor:** `0.28.0`
- **Agent Adapters:** `harbor_adapter.routed_pi:RoutedPiAgent` (Best), `harbor_adapter.routed_pi:BaselineAPiAgent` (pinned Model A), & `harbor_adapter.routed_pi:BaselineBPiAgent` (pinned Model B) in [harbor_adapter/routed_pi.py](harbor_adapter/routed_pi.py)

## Quickstart Commands

### 1. Install the plugin into pinned Pi (`1.8.0`) in one command
```bash
npm install -g @earendil-works/pi-coding-agent@1.8.0 && pi --extension ./plugin/index.ts
```

### 2. Run Baseline A, Baseline B, or Best through Harbor on `HELDOUT.md`

Export your Google AI Studio key in PowerShell (`KILO_API_KEY` is optional—Kilo's public `:free` pool needs no API key):
```powershell
$env:GEMINI_API_KEY = "..."   # or $env:GEMINI_API_KEYS = "g1,g2,..."
```

Single commands for preflight, each benchmark system across the 5 held-out tasks, and final summary:
```powershell
# Preflight Kilo (unauthenticated public :free) + Gemini (gemini-3.8-flash) + unit tests
powershell -ExecutionPolicy Bypass -File scripts\run_week1_final.ps1 -Phase check-keys
.venv\Scripts\python.exe -B -m unittest -v tests\verify_router.py

# Baseline A (pinned gemini/gemini-3.8-flash via Google AI Studio direct)
powershell -ExecutionPolicy Bypass -File scripts\run_week1_final.ps1 -Phase baseline-a

# Baseline B (pinned kilo/nvidia/nemotron-3.5-lightning:free via Kilo AI Gateway)
powershell -ExecutionPolicy Bypass -File scripts\run_week1_final.ps1 -Phase baseline-b

# Best (Copperline routed heuristic-v1 across Kilo AI Gateway + Google AI Studio)
powershell -ExecutionPolicy Bypass -File scripts\run_week1_final.ps1 -Phase best

# Export sanitized runs/ + traces/ and print RESULTS summary metrics
powershell -ExecutionPolicy Bypass -File scripts\run_week1_final.ps1 -Phase report
```

## Documentation & Deliverables

- **[POLICY.md](POLICY.md)** — Versioned human-readable routing policy matching [policy.json](policy.json) (`1.3.0`) rule-for-rule.
- **[DESIGN.md](DESIGN.md)** — <= 2-page technical architecture: engines, Level 1/2 routing, cache & switch-cost math, compaction reset, next-call switch verification, and `413`/`429`/`503`/`401-404` guardrails.
- **[HELDOUT.md](HELDOUT.md)** — Locked 5 official held-out SWE-rebench task IDs (`copier-org__copier-2646`, `nesquena__hermes-webui-330_interface`, `pyinfra-dev__pyinfra-1679_interface`, `olofk__fusesoc-776_interface`, `sigma67__ytmusicapi-909_interface`).
- **[PREDICTIONS.md](PREDICTIONS.md)** & **[interim/](interim/ADMISSION.md)** — Frozen Week 1 Interim world admissions, sources, plays, and Brier-scored predictions.
- **[RESULTS.md](RESULTS.md)** — Held-out 5-task comparison table (`Baseline A`, `Baseline B`, `Best`) matching `runs/` and `traces/` row-for-row.
- **[FAILURES.md](FAILURES.md)** — Brier score (`0.4131`) against `PREDICTIONS.md` plus every observed routing/provider failure.
- **[CLAIMS.md](CLAIMS.md)** & **[KNOWN_GAPS.md](KNOWN_GAPS.md)** — Calibrated claims with backing files and full disclosure of every known gap.
- **[MEMO.md](MEMO.md)** — One-page executive recommendation memo to Copperline's VP of Engineering.
- **[docs/MODEL_RECOMMENDATION.md](docs/MODEL_RECOMMENDATION.md)** & **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)** — Supporting model-selection justification, observed rate-limit tables, and Mermaid lifecycle diagram.

## Credits & Authorship

- **Our work:** Routing extension ([plugin/index.ts](plugin/index.ts), [plugin/engines.ts](plugin/engines.ts)), policy specification ([policy.json](policy.json), [POLICY.md](POLICY.md)), Harbor integration ([harbor_adapter/routed_pi.py](harbor_adapter/routed_pi.py)), test suite ([tests/verify_router.py](tests/verify_router.py)), runner/exporter/summary tooling ([scripts/](scripts/run_week1_final.ps1)), and design/interim documentation.
- **Third-party upstream tools & benchmarks:** `@earendil-works/pi-coding-agent` (Pi coding agent runtime), `harbor` (`harborframework.com`, evaluation harness), `api.kilo.ai` / `ai.google.dev` inference endpoints, and `swe-rebench` held-out software engineering tasks.
