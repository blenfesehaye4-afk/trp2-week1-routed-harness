# Routing Policy Specification (`policy_version: "1.2.0"`)

This plain-English specification matches [policy.json](policy.json) rule-for-rule so engineers and non-engineers share one source of truth.

**Billing Mode:** `free_tier_zero_usd` (`$0` actual spend) | **Reference Prices Checked:** `2026-12-11`

---

## 1. Approved Model Pool & Reference Prices

| Role | Full Model ID | Provider | Tier (`rank`) | Effort | Cache TTL | Ref Input / 1M | Ref Cache Read / 1M | Ref Cache Write / 1M | Ref Output / 1M |
| :--- | :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **Default / Baseline B** (`cheap`, primary) | `requesty/nvidia/nemotron-3.5-lightning-30b-a3b` | `requesty` | `cheap` (`1`) | `low` | `300s` | `$0.06` | `$0.015` | `$0.075` | `$0.24` |
| **Optional Backup** (`cheap`, used only if `OPENROUTER_API_KEY` set) | `openrouter/nvidia/nemotron-3.5-super-vl:free` | `openrouter` | `cheap` (`1`) | `low` | `300s` | `$0.15` | `$0.05` | `$0.1875` | `$0.47` |
| **Escalation / Baseline A** (`frontier`) | `gemini/gemini-3.8-flash` | `google` | `frontier` (`3`) | `high` | `300s` | `$0.75` (`12.50x` vs Requesty / `5.00x` vs OR) | `$0.075` | `$0.9375` | `$3.75` (`15.63x` vs Requesty / `7.98x` vs OR) |

- Requesty (`https://router.requesty.ai/v1`) provides **`nvidia/nemotron-3.5-lightning-30b-a3b` at `$0` (`200` RPD free tier)**; `$0.06/$0.24` reflects the live Requesty catalog Nebius paid price (`nebius/nemotron-3.5-lightning-30b-a3b`). Both primary providers run at **`$0` actual spend**, and published reference prices serve strictly for switch economics and counterfactual estimation—never claimed as real dollars saved.

## 2. Hard Safety Floors & Ceilings (Enforced After Engine Advice)

1. **Allowed Models & Configured Key Guard:** Any suggestion outside `allowed_models` falls back to `default_model` (`requesty/nvidia/nemotron-3.5-lightning-30b-a3b`), and providers without a configured API key (`openrouter` when unset) are never selected.
2. **Sensitive Path Floors (`sensitive_path_floors`):** Any task prompt or touched file matching `payments/`, `auth/`, or `security/` **cannot** be routed below tier `frontier` (`gemini/gemini-3.8-flash`).
3. **Cost Ceiling (`cost_ceiling_usd_per_task: $1.50`):** When `block_switch_if_cost_ceiling_exceeded` is `true` and cumulative spend reaches `$1.50`, routing reverts to `pinned_baseline_b_model` (`low` effort).
4. **Latency Target (`latency_target_ms: 8000`):** If the previous call exceeded `8,000 ms`, non-mandatory routine turns with cold cache and clean history rebalance to an available alternate provider in budget.

## 3. Step-Up, Step-Down & No-Switch Rules

- **Step-Up (`step_up_rules` -> `frontier`):** Triggered immediately when any threshold hits:
  - `consecutive_failures_threshold >= 2`
  - `repeated_file_edits_threshold >= 3` on any single file
  - `turns_without_progress_threshold >= 4`
  - Turn-0 zero-tool bailout guard, or `escalate_on_edit_or_write_error: true`, or projected prefix `> 20,000` tokens (`provider_budget_rules`).
- **Step-Down (`step_down_rules` -> `cheap`):** Downgrading from `frontier` to `cheap` requires **`consecutive_clean_turns_required >= 2`** *and* passing the warm-cache net savings gate (`require_cold_cache_or_net_savings: true`).
- **No-Switch Cache Gate (`no_switch_rules`):** If the current provider prefix cache is warm (call within `cache_ttl_seconds: 300`, no compaction reset, and `cacheRead > 0` or `cacheWrite > 0`), non-mandatory switches are blocked unless 2-turn lookahead (`lookahead_turns_for_payback: 2`) yields at least `min_expected_savings_usd: $0.0005` after paying the target model's `cache_write` premium.

## 4. Provider Quota Spacing & Error Recovery (`provider_budget_rules`)

- **Soft per-task provider budgets:** `30` Requesty requests per key (`200` RPD capacity), `4` Google AI Studio requests per key (`20` RPD per-project capacity), and optional `10` OpenRouter requests per key; when exhausted, `provider_soft_budget_rebalance` shifts non-cooldown traffic to an available alternate provider with configured credentials.
- **Google 5-RPM spacing:** Minimum `12,500 ms` gap between consecutive Google requests (`google_min_request_interval_ms`).
- **HTTP Guardrails:** `413` switches provider immediately (no retry); `429` short-circuits exhausted daily limits or backs off once then rotates key / switches provider; `503` retries up to 2 times with bounded backoff then rotates / switches; `401/402/403/404` rotate keys or fail over with safe `key_label` logging (`requesty_key_1`, `gemini_key_1`).

## 5. Operator Visibility & Override

- `/route` prints a plain-English summary of the latest 5 decisions; `/route-off` sets `hold_model_when_disabled: true` and pins `pinned_baseline_a_model` (`gemini/gemini-3.8-flash`).
