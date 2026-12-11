# Copperline Pi Model-Routing Harness Architecture

**Branch:** `week1-final` | **Runtime:** Pi `1.8.0` (`@earendil-works/pi-coding-agent`) inside Harbor `0.28.0` Docker containers

---

## 1. Request Lifecycle & Routing Flow

Copperline separates **model recommendation** ([plugin/engines.ts](../plugin/engines.ts)) from **deterministic policy & resilience guardrails** ([policy.json](../policy.json) enforced by [plugin/index.ts](../plugin/index.ts)) and **Harbor container wiring** ([harbor_adapter/routed_pi.py](../harbor_adapter/routed_pi.py)):

```mermaid
flowchart TD
    A["Pi turn_start & HTTP transport binding (kilo / google)"] --> B["before_provider_request"]
    B --> C{"Same provider as ctx.model?"}
    C -- "Yes" --> D["Apply model_id + effort; pace Google 5 RPM"]
    C -- "No (cross-provider)" --> E["Keep current payload on bound provider; stage target for next turn"]
    D --> F["before_provider_headers: strip Authorization for public Kilo or inject rotated key_label"]
    E --> F
    F --> G["Provider HTTP call (Kilo 200/hr :free or Google AI Studio)"]
    G --> H["after_provider_response: capture HTTP 401/402/403/404/413/429/503 & Retry-After"]
    H --> I["message_end: log tokens, actual_cost_usd=0, reference_cost_usd, latency_ms; reset if cacheRead==0"]
    I --> J["turn_end: pre-stage Model A on struggle/edit-error/>20K tokens/soft-budget; Turn-0 guard"]
    J --> K{"pendingErrorRecovery?"}
    K -- "Yes (<=3)" --> L["agent_before_settle: backoff + continue on fallback key/provider"]
    K -- "No" --> M["agent_end: write router_traces/receipt.json"]
```

- **Engines (`plugin/engines.ts`):** `HeuristicFeatureEngine` (`heuristic-v1`, zero LLM calls) evaluates turn count, consecutive failures, repeated file edits, stalled turns, and `>20,000` prefix tokens; `LlmAdvisorEngine` (`llm-advisor-v1`) classifies via Kilo `$0` (`nvidia/nemotron-3.5-lightning:free`) without requiring a key.
- **Cross-provider transport safety:** `RoutedPiAgent` (and `BaselineBPiAgent`) writes `$HOME/.pi/agent/models.json` (`authHeader: false`) and `plugin/index.ts` calls `pi.registerProvider("kilo", ...)` pointing at `https://api.kilo.ai/api/gateway`. `before_provider_headers` removes `Authorization: null` for unauthenticated Kilo calls so Kilo never returns `401 INVALID_TOKEN` on `"public"`. Because Pi `1.8.0` binds the HTTP transport at `turn_start`, `turn_end` pre-stages cross-provider switches (`ctx.modelRegistry.find(provider, modelId)` + `pi.setModel`) *before* the next `turn_start`.
- **Compaction & cache accuracy:** `session_before_compact` / `session_compact`, `>40%` prefix drops, and `message_end` (`cacheRead === 0 && cacheWrite === 0`) reset prompt-cache warmth.
- **Quota pacing (`provider_budget_rules`):** Soft per-task budgets (`35` Kilo / `4` Google / optional `10` OpenRouter) and `12,500 ms` Google 5-RPM spacing keep 5 held-out tasks within free limits.
- **Level 2 & operator controls:** `delegate_subtask` routes fresh bounded specs; `/route` explains the last 5 decisions and `/route-off` pins Model A.

---

## 2. Error-Handling Matrix

| HTTP Status / Condition | Immediate Action | Key Rotation / Provider Fallback | Recovery Mechanism |
| :--- | :--- | :--- | :--- |
| **`413`** (Payload too large) | Never blind-retry; `300s` cooldown on failed provider | Immediate cross-provider switch (`http_413_payload_too_large_switch_provider`) | `turn_end` + `agent_before_settle` |
| **`429`** (Rate / daily limit) | Short-circuit if daily quota exhausted; else `1–15s` `Retry-After` backoff (`<= 1`) | Rotate through `KILO_API_KEYS` / `GEMINI_API_KEYS` / `OPENROUTER_API_KEYS`, then switch provider | `agent_before_settle` |
| **`503`** (Overloaded) | Bounded backoff retry (`1s`, `2s`, max `2`) | Rotate key, then `30s` provider cooldown + switch provider | `agent_before_settle` |
| **`401` / `403`** (Auth failure) | Immediate key rotation / failover | Rotate backup key if present, else `300s` cooldown + switch provider | `agent_before_settle` |
| **`402`** (Credits / budget) | Parse `Retry-After` + affordable `max_tokens` cap (`0.8x`) | `Retry-After` (or `60s`) cooldown + switch provider | `agent_before_settle` |
| **`404`** (Deprecated / missing) | `300s` cooldown on failed provider | Immediate cross-provider switch (`http_404_model_not_found_switch_provider`) | `agent_before_settle` |

---

## 3. Token, `$0` Spend & Harbor Export

- **Where recorded:** Every turn writes to `router_traces/decisions.jsonl` -> exported to `traces/<task_id>.jsonl`, `router_traces/receipt.json` + Harbor `result.json` -> sanitized in `runs/<config>/<task_id>/`.
- **Actual vs. Reference Spend:** Under `actual_billing_mode: "free_tier_zero_usd"`, `actual_cost_usd` is **`0`**. `reference_cost_usd` (`uncached * ref_in + cache_read * ref_cache_read + output * ref_out`) is strictly an **estimate of what the tokens would have cost at published paid rates—not money saved**.
- **Harbor 5-Task Harness:** [scripts/run_week1_final.ps1](../scripts/run_week1_final.ps1) validates Kilo + Gemini (`-Phase check-keys`) and runs `-Phase oracle | best | baseline-b | baseline-a | report` across all 5 [HELDOUT.md](../HELDOUT.md) tasks, summarized from `runs/` and `traces/` by [scripts/summarize_harbor_runs.py](../scripts/summarize_harbor_runs.py).
