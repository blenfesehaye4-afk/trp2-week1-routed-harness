# Held-Out Evaluation Results (`RESULTS.md`)

All figures below are computed directly from the committed Harbor run outputs (`runs/baseline-a/`, `runs/baseline-b/`, `runs/best/`) and per-turn decision traces (`traces/<task_id>.jsonl`) across the exact **5 held-out SWE-rebench tasks** locked in [HELDOUT.md](HELDOUT.md). No tuning or smoke runs are included.

**Billing note:** Both primary providers executed under `free_tier_zero_usd` (`$0.00` actual spend). Published serverless/API reference prices (`policy.json`, checked `2026-12-11`) are reported alongside `$0.00` actual spend solely to evaluate switch economics and counterfactual cost—never claimed as real dollars paid.

---

## Held-Out 5-Task Comparison (Baseline A vs. Baseline B vs. Best)

| Config | Model / Engine | Passed | Resolved | Actual Spend ($) | Ref Total ($) | Cost / Passed Task (Actual / Ref Uncached / Cached / Out) | Tokens (Uncached / Cached / Out) | Cache Hit | Median Call Latency | Avg Wall Clock | Switches (Logged / Observed Transitions) |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **Baseline A** | `gemini/gemini-3.8-flash` (pinned) | 0/5 | 0.0% | $0.0000 | $0.010841 | N/A (`0` passed) | 11,333 / 1,319 / 598 | 10.43% | 3288 ms | 123.8s | 0 / 0 |
| **Baseline B** | `kilo/nvidia/nemotron-3.5-lightning:free` (pinned) | 0/5 | 0.0% | $0.0000 | $0.081310 | N/A (`0` passed) | 325,997 / 6,794,304 / 71,322 | 95.42% | 3928 ms | 837.0s | 0 / 0 |
| **Best** | Copperline Router (`heuristic-v1`, policy `1.3.0`) | 0/5 | 0.0% | $0.0000 | $0.488855 | N/A (`0` passed) | 698,828 / 2,792,829 / 47,938 | 79.99% | 3,776 ms | 752.1s | 2 / 38 |

*Environment verification note (excluded from the A/B/Best model comparison above): Harbor's non-LLM `oracle` runner scored `4/5` (`1.0` on `copier-2646`, `hermes-webui-330`, `fusesoc-776`, `pyinfra-1679`; `0.0` on `ytmusicapi-909`, whose verifier depends on live YouTube authentication).*

---

## Per-Task Breakdown (`HELDOUT.md` Tasks Only)

| Config | Held-Out Task ID | Reward | Uncached / Cache Read / Output Tokens | Cache Hit | Actual ($) | Ref Cost ($) | Counterfactual Pinned-A Est. ($) | Median Call Latency | Wall Clock | Switches (Logged / Observed) |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| baseline-a | `copier-org__copier-2646` | 0.0 | 9,381 / 1,319 / 423 | 12.33% | $0.0000 | $0.008721 | — | 5799 ms | 167.9s | 0 / 0 |
| baseline-a | `nesquena__hermes-webui-330_interface` | 0.0 | 0 / 0 / 0 | 0.00% | $0.0000 | $0.000000 | — | 540 ms | 128.0s | 0 / 0 |
| baseline-a | `olofk__fusesoc-776_interface` | 0.0 | 0 / 0 / 0 | 0.00% | $0.0000 | $0.000000 | — | 830 ms | 104.9s | 0 / 0 |
| baseline-a | `pyinfra-dev__pyinfra-1679_interface` | 0.0 | 0 / 0 / 0 | 0.00% | $0.0000 | $0.000000 | — | 489 ms | 79.1s | 0 / 0 |
| baseline-a | `sigma67__ytmusicapi-909_interface` | 0.0 | 1,952 / 0 / 175 | 0.00% | $0.0000 | $0.002120 | — | 3591 ms | 139.2s | 0 / 0 |
| baseline-b | `copier-org__copier-2646` | 0.0 | 138,844 / 3,193,344 / 23,464 | 95.83% | $0.0000 | $0.036963 | — | 4154 ms | 1,601.0s | 0 / 0 |
| baseline-b | `nesquena__hermes-webui-330_interface` | 0.0 | 105,140 / 2,293,632 / 27,699 | 95.62% | $0.0000 | $0.027698 | — | 4232 ms | 973.8s | 0 / 0 |
| baseline-b | `olofk__fusesoc-776_interface` | 0.0 | 0 / 0 / 0 | 0.00% | $0.0000 | $0.000000 | — | 507 ms | 180.3s | 0 / 0 |
| baseline-b | `pyinfra-dev__pyinfra-1679_interface` | 0.0 | 82,013 / 1,307,328 / 20,159 | 94.10% | $0.0000 | $0.016649 | — | 3516 ms | 1,270.8s | 0 / 0 |
| baseline-b | `sigma67__ytmusicapi-909_interface` | 0.0 | 0 / 0 / 0 | 0.00% | $0.0000 | $0.000000 | — | 594 ms | 159.2s | 0 / 0 |
| best | `copier-org__copier-2646` | 0.0 | 406,491 / 1,397,529 / 17,416 | 77.47% | $0.0000 | $0.347840 | $0.474993 | 6,900 ms | 2,385.2s | 2 / 17 |
| best | `nesquena__hermes-webui-330_interface` | 0.0 | 57,824 / 78,144 / 1,065 | 57.47% | $0.0000 | $0.010207 | $0.053223 | 1,720 ms | 166.4s | 0 / 3 |
| best | `olofk__fusesoc-776_interface` | 0.0 | 22,126 / 8,448 / 778 | 27.63% | $0.0000 | $0.003233 | $0.020146 | 3,156 ms | 163.3s | 0 / 3 |
| best | `pyinfra-dev__pyinfra-1679_interface` | 0.0 | 129,597 / 896,087 / 19,447 | 87.36% | $0.0000 | $0.098325 | $0.237331 | 3,362 ms | 673.3s | 0 / 6 |
| best | `sigma67__ytmusicapi-909_interface` | 0.0 | 82,790 / 412,621 / 9,232 | 83.29% | $0.0000 | $0.029250 | $0.127659 | 2,976 ms | 372.2s | 0 / 9 |

---

## Plain Statement: Where Best Did Worse Than Baseline A (and Baseline B)

1. **No pass-rate gain (`0/5` vs. `0/5`):** Best did not solve any held-out task (`0.0%` resolved), tying both baselines at `0/5`. Cost per passed task is undefined (`N/A`) for all three configurations.
2. **Higher observed reference cost than Baseline A (`$0.488855` vs. `$0.010841`) and Baseline B (`$0.081310`):** On raw benchmark totals, Best consumed `45.1x` Baseline A's observed reference cost and `6.0x` Baseline B's observed reference cost. Baseline A's low raw cost is heavily confounded because 3 of 5 pinned Google free-tier runs (`hermes-webui-330`, `fusesoc-776`, `pyinfra-1679`) terminated with `0/0/0` tokens on `429`/`503` rate limits; against each `Best` run's own end-of-task receipt counterfactual estimate of running those same 200 turns pinned on Model A (`$0.913352`), Best's published reference cost (`$0.488855`) was `$0.424497` (`46.48%`) lower, but this is a counterfactual estimate rather than an empirical head-to-head savings measurement.
3. **Longer wall-clock runtime than Baseline A (`752.1s` vs. `123.8s` average):** Best ran `6.1x` longer per task than Baseline A because multi-provider failover kept sessions alive across `29` upstream errors (including three `300s` Kilo timeouts on `copier-2646`, pushing that task to `2,385.2s`), whereas un-routed Baseline A aborted early on Google rate limits. Best was slightly faster on average than Baseline B (`752.1s` vs. `837.0s`).
4. **Lower cache hit rate than Baseline B (`79.99%` vs. `95.42%`):** Cross-provider switching between Kilo (`116` turns) and Google (`84` turns) incurred cold-prefix rebuilds (`38` observed turn-to-turn provider transitions), dropping overall cache hit rate `15.43` percentage points below pinned Baseline B (`95.42%` across its 3 non-zero tasks).
5. **Switch telemetry defect (`2` logged vs. `38` observed):** Only `2` turns logged `switched: true` (both on `copier-2646`), whereas `38` turn-to-turn provider transitions occurred in the traces due to `staged_cross_provider_switch_next_turn` pre-staging the model before `turn_start` (documented in [FAILURES.md](FAILURES.md) and [KNOWN_GAPS.md](KNOWN_GAPS.md)).

## Reproducibility & Estimate Accuracy

- **Reproduce tables:** `powershell -ExecutionPolicy Bypass -File scripts\run_week1_final.ps1 -Phase report`
- **Switch-cost estimate check (171 non-error turns in `traces/`):** Pre-call estimated cost vs. provider-reported published reference cost had a Mean Absolute Error (MAE) of **`$0.002537`** (`130` over-estimates from conservative `600`-token output projections; `41` under-estimates driven by `12` warm-assumed Google turns that returned `0` cache reads).
- **Policy rules fired across 200 `Best` turns:** `engine_recommendation_accepted` (`102`), `provider_soft_budget_rebalance` (`44`), `staged_cross_provider_switch_next_turn` (`30`), `no_switch_warm_cache_penalty_exceeds_savings` (`13`), `no_switch_insufficient_clean_turns_for_step_down` (`7`), `latency_target_rebalance` (`4`).
