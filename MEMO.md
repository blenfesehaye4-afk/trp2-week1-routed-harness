# Memo: Evaluation of Pi Model Routing for Copperline Engineering

**To:** VP of Engineering, Copperline
**From:** Internal Tooling Team
**Date:** December 12, 2026
**Subject:** Hold production rollout of Pi model routing until paid-tier accuracy evaluation and telemetry fixes complete

---

## Recommendation

**Do not enable automated model routing across Copperline's 220 engineers yet.** Keep the plugin in opt-in staging until we (1) run the same 5-task held-out suite on Copperline's paid frontier pool (`Claude`/`GPT`/`Gemini` paid tiers) where pass-rate differences are measurable, and (2) fix two concrete defects surfaced by our evaluation—staged-switch under-counting (`2` logged vs. `38` actual provider transitions) and warm-cache cost under-estimation on cross-provider Google handoffs (`12` turns).

On our `$0` free-tier benchmark, the router proved **engineering viability** (policy separation, `0` crashes across `29` upstream `429`/`503`/timeout errors, `79.99%` cache reuse), but **did not prove positive ROI**: every configuration scored `0/5` (`0.0%`), leaving cost-per-passed-task undefined. Per your mandate, the honest answer today is that **this run does not yet prove routing pays for Copperline**.

---

## What Routing Saved and Cost on the 5 Held-Out Tasks

| Metric (5 Held-Out SWE-rebench Tasks) | Baseline A (`gemini-3.8-flash`) | Baseline B (`nemotron-3.5-lightning:free`) | Best (Copperline `heuristic-v1`, `policy 1.3.0`) |
| :--- | :---: | :---: | :---: |
| **Tasks Passed / Resolved** | `0/5` (`0.0%`) | `0/5` (`0.0%`) | `0/5` (`0.0%`) |
| **Actual Spend / Published Ref Cost** | `$0.00` / `$0.0108` *(3/5 runs 0-token)* | `$0.00` / `$0.0813` *(2/5 runs 0-token)* | `$0.00` / `$0.4889` *(counterfactual A: `$0.9134`)* |
| **Cache Hit Rate / Avg Wall Clock** | `10.43%` / `123.8s` | `95.42%` / `837.0s` | `79.99%` / `752.1s` (`3,776 ms` median call) |
| **Switches (Logged / Observed)** | `0` / `0` | `0` / `0` | `2` / `38` (`116` Kilo + `84` Google turns) |

- **Where routing helped:** Against each task's counterfactual estimate of running those same `200` turns pinned on Model A (`$0.9134` at published rates), routing reduced reference spend by **`$0.4245` (`46.5%`)** while surviving `29` upstream API failures that aborted un-routed Baseline A on 3 of 5 tasks.
- **What routing cost:** Cross-provider switching reduced cache hit rate by `15.4` points vs. pinned Baseline B (`79.99%` vs. `95.42%`), added wall-clock latency when Kilo's free gateway timed out (`3 × 300s` on `copier-2646`), and caused `12` cache-miss cost spikes on Google handoffs (up to `6.3x` above the warm stay estimate).

---

## What an Engineer Will See—and How to Turn It Off

Every rule lives in one human-readable file ([POLICY.md](POLICY.md) / `policy.json`, currently `1.3.0`), including non-negotiable `frontier` floors for `payments/`, `auth/`, and `security/` paths and a `$1.50` per-task ceiling. Inside Pi:
- **Live transparency (`/route`):** Prints a plain-English summary of the latest 5 routing decisions (model chosen, rule fired, and stay-vs-switch estimate).
- **End-of-task receipt (`runs/best/*/receipt.json`):** Reports total calls, model mix, cache hit rate, actual cost (`$0` on free tier), reference cost, and the estimated counterfactual cost of staying pinned to Baseline A (explicitly labelled as an estimate).
- **Audit trail (`traces/<task_id>.jsonl`):** One JSONL record per decision containing engine inputs/output, policy rule fired, stay/switch estimates, reported usage, and outcome.
- **One-command kill switch:** Running **`/route-off`** inside any Pi session immediately disables routing and pins Pi to Baseline A (`gemini/gemini-3.8-flash`) for the rest of the session. To remove routing completely at launch, run `pi` without `--extension ./plugin/index.ts`.

**Next gate for Copperline:** Allocate ~$25 of paid API credits to re-run `HELDOUT.md` after fixing the staged-switch counter and cache-invalidation flag on Google handoffs; ship only if `Best` stays within `<= 2` points of Baseline A's pass rate while cutting real billed cost per passed task by `>= 25%`.
