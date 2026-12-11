# Copperline Pi Model-Routing Harness Architecture

**Branch:** `week1-final` | **Runtime:** Pi `1.8.0` (`@earendil-works/pi-coding-agent`) inside Harbor `0.28.0` Docker containers

---

## 1. Request Lifecycle & Routing Flow

Copperline separates **model recommendation** ([plugin/engines.ts](../plugin/engines.ts)) from **deterministic policy & resilience guardrails** ([policy.json](../policy.json) enforced by [plugin/index.ts](../plugin/index.ts)) and **Harbor container wiring** ([harbor_adapter/routed_pi.py](../harbor_adapter/routed_pi.py)):

```mermaid
flowchart TD
    A["Pi turn_start & HTTP transport binding"] --> B["before_provider_request"]
    B --> C{"Same provider as ctx.model?"}
    C -- "Yes" --> D["Apply model_id + reasoning_effort; pace Google 5 RPM"]
    C -- "No (cross-provider)" --> E["Keep current payload on bound provider; stage target for next turn"]
    D --> F["before_provider_headers: inject rotated key_label if rotated"]
    E --> F
    F --> G["Provider HTTP call (OpenRouter :free or Google AI Studio)"]
    G --> H["after_provider_response: capture HTTP 401/402/403/404/413/429/503 & Retry-After"]
    H --> I["message_end: log tokens, actual_cost_usd=0, reference_cost_usd; reset warmth if cacheRead==0"]
    I --> J["turn_end: pre-stage Model A on struggle/edit-error/>20K tokens/soft-budget; Turn-0 guard"]
    J --> K{"pendingErrorRecovery?"}
    K -- "Yes (<=3)" --> L["agent_before_settle: backoff + continue on fallback key/provider"]
    K -- "No" --> M["agent_end: write router_traces/receipt.json"]
```

- **Engines (`plugin/engines.ts`):** `HeuristicFeatureEngine` (`heuristic-v1`) uses turn count, consecutive tool failures, repeated file edits, stalled turns, and `>20,000` prefix tokens; `LlmAdvisorEngine` (`llm-advisor-v1`) classifies via OpenRouter's `$0` `nvidia/nemotron-3.5-super-vl:free` with multi-key rotation.
- **Cross-provider transport safety:** Pi `1.8.0` binds the HTTP transport (`openrouter` vs `google`) before `before_provider_request` fires. Therefore, `turn_end` pre-stages cross-provider switches (via `ctx.modelRegistry.find(provider, modelId)` + `pi.setModel(model)`) *before* the next `turn_start`, and `before_provider_request` never overwrites `event.payload.model` across providers (`staged_cross_provider_switch_next_turn`).
- **Compaction & cache accuracy:** `session_before_compact` / `session_compact` and `message_end` (`cacheRead === 0 && cacheWrite === 0`) reset prompt-cache warmth so warm-cache stay-vs-switch math never assumes non-existent provider discounts.
- **Quota pacing (`provider_budget_rules`):** Soft per-task targets (`10` OpenRouter / `4` Google per key) rebalance traffic between providers, and `paceGoogleRequestIfNeeded()` spaces Google calls (`>= 12.5s`) below Google AI Studio's `5 RPM` ceiling.
- **Level 2 & operator controls:** `delegate_subtask` evaluates isolated sub-tasks without parent history; `/route` explains the last 5 decisions and `/route-off` pins Model A.

---

## 2. Error-Handling Matrix

| HTTP Status / Condition | Immediate Action | Key Rotation / Provider Fallback | Recovery Mechanism |
| :--- | :--- | :--- | :--- |
| **`413`** (Payload too large) | Never blind-retry; `300s` cooldown on failed provider | Immediate cross-provider switch (`http_413_payload_too_large_switch_provider`) | `turn_end` + `agent_before_settle` |
| **`429`** (Rate / daily limit) | Short-circuit if `openrouter_free_tier_daily` / `X-RateLimit-Remaining: 0`; else `1–15s` `Retry-After` backoff retry (`<= 1`) | Rotate through `OPENROUTER_API_KEYS` / `GEMINI_API_KEYS`, then cooldown + switch provider | `agent_before_settle` |
| **`503`** (Overloaded) | Bounded exponential backoff retry (`1s`, `2s`, max `2` retries) | Rotate key, then `30s` provider cooldown + switch provider | `agent_before_settle` |
| **`401` / `403`** (Auth failure) | Immediate rotation / fallback | Rotate key if backup exists, else `300s` cooldown + switch provider | `agent_before_settle` |
| **`402`** (Credits / in-flight budget) | Parse `Retry-After` + affordable `max_tokens` cap (`0.8x`) | `Retry-After` (or `60s`) cooldown + switch provider | `agent_before_settle` |
| **`404`** (Model deprecated / missing) | `300s` cooldown on failed provider | Immediate cross-provider switch (`http_404_model_not_found_switch_provider`) | `agent_before_settle` |

---

## 3. Token, `$0` Spend & Replayable Trace Accounting

- **Where recorded:** Every turn appends a JSON line to `router_traces/decisions.jsonl`, task completion writes `router_traces/receipt.json`, and Harbor writes trial `result.json` (`n_input_tokens`, `n_cache_tokens`, `n_output_tokens`, `cost_usd`).
- **Replayable fields:** Each decision logs `model`, `provider`, `key_label` (e.g., `openrouter_key_1`, `gemini_key_1`—never raw secrets), `policy_rule_fired`, `reason`, `input_tokens`, `cache_read_tokens`, `output_tokens`, `actual_cost_usd`, and `reference_cost_usd`.
- **Actual vs. Reference Spend:** Under `actual_billing_mode: "free_tier_zero_usd"`, `actual_cost_usd` is **`0`**. `reference_cost_usd` (`input * ref_in + output * ref_out`, plus cache rates when cached) is strictly an **estimate of what the tokens would have cost at published paid rates—not money saved**.
- **Key hygiene:** `harbor_adapter/routed_pi.py` forwards env keys into the container at runtime; raw keys are never written to Git, `.env` is gitignored, and `plugin/index.ts` strips accidental quotes/`Bearer ` prefixes while emitting only `key_label`.

---

## 4. Harbor 5-Task Evaluation Harness

[scripts/run_week1_final.ps1](../scripts/run_week1_final.ps1) orchestrates the 5 official held-out SWE-rebench tasks (`copier-org__copier-2646`, `nesquena__hermes-webui-330_interface`, `pyinfra-dev__pyinfra-1679_interface`, `olofk__fusesoc-776_interface`, `sigma67__ytmusicapi-909_interface`) with `certifi` TLS setup, base-image pre-pulling, `--no-force-build`, `--environment-build-timeout-multiplier 2.0`, and `-SkipCompleted` across `-Phase check-keys | oracle | smoke | routed | baselines | report`, summarized into Markdown by [scripts/summarize_harbor_runs.py](../scripts/summarize_harbor_runs.py).
