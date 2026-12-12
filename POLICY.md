# Routing Policy Specification (`policy_version: "1.3.0"`)

This plain-English specification matches [policy.json](policy.json) rule-for-rule so engineers and non-engineers share one source of truth.

**Billing Mode:** `free_tier_zero_usd` (`$0` actual spend) | **Reference Prices Checked:** `2026-12-11`

---

## 1. Approved Model Pool & Reference Prices

| Role | Full Model ID | Provider | Tier (`rank`) | Effort | Cache TTL | Ref Input / 1M | Ref Cache Read / 1M | Ref Cache Write / 1M | Ref Output / 1M |
| :--- | :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **Default / Baseline B** (`cheap`, primary) | `kilo/nvidia/nemotron-3.5-lightning:free` | `kilo` | `cheap` (`1`) | `low` | `300s` | `$0.02` | `$0.01` | `$0.025` | `$0.096` |
| **Optional Backup** (`cheap`, used only if `OPENROUTER_API_KEY` set) | `openrouter/nvidia/nemotron-3.5-super-vl:free` | `openrouter` | `cheap` (`1`) | `low` | `300s` | `$0.15` | `$0.05` | `$0.1875` | `$0.47` |
| **Escalation / Baseline A** (`frontier`) | `gemini/gemini-3.8-flash` | `google` | `frontier` (`3`) | `high` | `300s` | `$0.75` (`37.50x` vs Kilo / `5.00x` vs OR) | `$0.075` | `$0.9375` | `$3.75` (`39.06x` vs Kilo / `7.98x` vs OR) |

- Kilo AI Gateway (`https://api.kilo.ai/api/gateway`) provides **`nvidia/nemotron-3.5-lightning:free` at `$0` (`200` req/hr per IP, no API key required)**; `$0.02/$0.096` (`input_cache_read: $0.01`) is Kilo's live catalog paid serverless rate (`nvidia/nemotron-3.5-lightning`). Both primary providers execute at **`$0` actual spend**, and published reference prices serve strictly for switch economics and counterfactual estimation—never claimed as real dollars saved.

## 2. Hard Safety Floors & Ceilings (Enforced After Engine Advice)

1. **Allowed Models & Auth Guard:** Any suggestion outside `allowed_models` falls back to `default_model` (`kilo/nvidia/nemotron-3.5-lightning:free`). Optional backup providers without configured API keys (`openrouter` when unset) are never selected, while `kilo` is always available unauthenticated (`authHeader: false`).
2. **Sensitive Path Floors (`sensitive_path_floors`):** Any task prompt or touched file matching `payments/`, `auth/`, or `security/` **cannot** be routed below tier `frontier` (`gemini/gemini-3.8-flash`).
3. **Cost Ceiling (`cost_ceiling_usd_per_task: $1.50`):** When `block_switch_if_cost_ceiling_exceeded` is `true` and `max(cumulative_actual_usd, cumulative_reference_usd)` reaches `$1.50`, routine turns revert to `pinned_baseline_b_model` (`low` effort). **Sensitive-path floor precedence (fail closed):** If an active `sensitive_path_floors` rule (`payments/`, `auth/`, `security/`) requires `frontier`, the router **never** downgrades below the floor (`policy_rule_fired: "cost_ceiling_sensitive_floor_fail_closed"`).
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

- **Soft per-task provider budgets:** `35` Kilo requests (`200` req/hr IP cap), `4` Google AI Studio requests per key (`20` RPD per-project cap), and optional `10` OpenRouter requests per key; when exhausted, `provider_soft_budget_rebalance` shifts non-cooldown traffic to an alternate available provider.
- **Google 5-RPM spacing:** Minimum `12,500 ms` gap between consecutive Google requests (`google_min_request_interval_ms`).
- **HTTP Guardrails:** `413` switches provider immediately (no retry); `429` short-circuits exhausted daily limits or backs off once then rotates key / switches provider; `503` retries up to 2 times with bounded backoff then rotates / switches; `401/402/403/404` rotate keys or fail over with safe `key_label` logging (`kilo_public_free`, `gemini_key_1`).

## 5. Operator Visibility & Override

- `/route` prints a plain-English summary of the latest 5 decisions.
- `/route-off` disables dynamic routing (`routingEnabled = false`) and immediately **pins `pinned_baseline_a_model` (`gemini/gemini-3.8-flash`)** for all subsequent calls (`policy_rule_fired: "routing_disabled_pinned_baseline_a"`), rather than holding whichever cheap model was previously active.
- **Exact `evaluateRouting()` post-advice enforcement order (`plugin/index.ts`):** (0) `/route-off` pin to Baseline A -> (1) `allowed_models` validation -> (2) struggle step-up (`>=2` failures, `>=3` repeated file edits, `>=4` stalled turns, or Turn-0 bailout) -> (3) `sensitive_path_floors` (`payments/`, `auth/`, `security/` -> `frontier`) -> (4) 2-clean-turn step-down guard -> (5) `$1.50` task cost ceiling -> (6) `402`/`429`/`503` cooldown failover -> (7) soft provider request budget rebalance -> (8) `8,000 ms` latency target rebalance -> (9) `estimateCallCosts()` warm-cache 2-turn payback gate.

## 6. Rule-to-Code Parity (`plugin/index.ts`)

| Logged `policy_rule_fired` Value | Trigger Condition in `plugin/index.ts` | Policy Section |
| :--- | :--- | :---: |
| `routing_disabled_pinned_baseline_a` | `/route-off` active (`hold_model_when_disabled: true`) | Section 5 |
| `engine_recommendation_accepted` | Engine suggestion passes all floors, budgets, and cache gates | Sections 2-3 |
| `step_up_*` / Turn-0 bailout escalation | Consecutive failures `>= 2`, repeated file edits `>= 3`, stalled turns `>= 4`, edit/write error, prefix `> 20,000`, or Turn-0 zero-tool guard | Section 3 |
| `sensitive_path_floor_*` | Prompt or touched file matches `payments/`, `auth/`, or `security/` | Section 2 |
| `no_switch_insufficient_clean_turns_for_step_down` | Blocks step-down until `consecutive_clean_turns_required >= 2` | Section 3 |
| `cost_ceiling_fallback_to_cheap` | `max(actual, reference)` task cost hits `$1.50` on non-sensitive paths (`block_switch_if_cost_ceiling_exceeded`) | Section 2 |
| `cost_ceiling_sensitive_floor_fail_closed` | Task cost hits `$1.50` while a sensitive-path floor (`payments/`, `auth/`, `security/`) is active; refuses cheap downgrade and holds `frontier` | Section 2 |
| `provider_402_cooldown_fallback` | Provider in active `402`/`429`/`503` cooldown; fails over to alternate provider | Section 4 |
| `provider_soft_budget_rebalance` | Per-task provider request soft cap reached (`35` Kilo / `4` Google / `10` OR) | Section 4 |
| `latency_target_rebalance` | Previous turn latency `> 8,000 ms` on cold, non-mandatory routine turn | Section 2 |
| `no_switch_warm_cache_penalty_exceeds_savings` | Warm cache 2-turn payback `< $0.0005` blocks non-mandatory switch | Section 3 |
| `staged_cross_provider_switch_next_turn` | Cross-provider switch deferred in `before_provider_request` and applied via `pi.setModel()` in `turn_end` for Pi `1.8.0` transport binding | Section 4 |
