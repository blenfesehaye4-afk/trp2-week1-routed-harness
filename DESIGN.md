# Copperline Model-Routing Design (`DESIGN.md`)

**Branch:** `week1-final` | **Runtime:** `@earendil-works/pi-coding-agent@1.8.0` inside Harbor `0.28.0`

---

## 1. Policy vs. Engine Separation

Copperline decouples **advisory routing** ([plugin/engines.ts](plugin/engines.ts)) from **deterministic policy enforcement** ([policy.json](policy.json) + [plugin/index.ts](plugin/index.ts)):

- **Shared `DecisionEngine` interface:** Any engine implements `recommend(input: RoutingContextInput): Promise<EngineRecommendation>` using policy-supplied `availableModels` and `modelTiers`. Swapping engines requires only setting `PI_ROUTER_ENGINE`—never editing `policy.json`.
  - **`HeuristicFeatureEngine` (`heuristic-v1`, zero LLM calls):** Scores session signals (turn count, consecutive tool failures, repeated single-file edits, stalled turns, `>20,000` prefix tokens, subtask keyword scan) deterministically in `< 1 ms`.
  - **`LlmAdvisorEngine` (`llm-advisor-v1`):** Optional classifier calling OpenRouter's `$0` `nvidia/nemotron-3.5-super-vl:free` (`max_tokens: 120`, multi-key rotation, fails safe to higher tier on error).
- **Post-advice policy enforcement:** After `engine.recommend()` returns, `evaluateRouting()` enforces allowed models, struggle step-ups, `payments/`/`auth/`/`security/` sensitive floors, 2-clean-turn step-down guards, `$1.50` task cost ceiling, `8,000 ms` latency target rebalancing, provider soft budgets (`10` OpenRouter / `4` Google), and warm-cache payback checks.

## 2. Two Routing Levels & Context Integrity

| Level | Trigger Hook / Tool | Context Scope | Outgoing Request Mutation |
| :--- | :--- | :--- | :--- |
| **Level 1 (Per-call)** | `before_provider_request` + `turn_end` | Full active session history | **Never rewrites `messages`** (only updates `payload.model`, `reasoning_effort`, and `402` `max_tokens` cap) |
| **Level 2 (Sub-task)** | `delegate_subtask` tool (`execute({ spec })`) | Fresh written `spec` (~`spec.length / 4` tokens, min `400`), isolated from parent history | Writes isolated subtask trace without altering parent prompt |

## 3. Switch-Cost & Cache-Warmth Model

Before every candidate switch, `estimateCallCosts()` compares staying vs. switching over `lookahead_turns_for_payback: 2` using published reference rates (`$0.15/$0.47` vs. `$0.75/$3.75`) and provider cache TTL (`300s`):
- **Stay cost:** Uses `cache_read` rate when `isCacheWarm === true`, else full `input` rate, plus `output` (`600` projected tokens).
- **Switch cost:** Pays target `cache_write` premium on turn 1 + target `cache_read` on turn 2 (`stay_2 - switch_2` must reach `>= $0.0005` unless overridden by a mandatory floor/struggle/cooldown rule).
- **Logged before & after:** `stay_estimate_usd` and `switch_estimate_usd` are written before the HTTP request; provider `input_tokens`, `cache_read_tokens`, `cache_write_tokens`, `output_tokens`, `actual_cost_usd` (`0`), `reference_cost_usd`, and `latency_ms` are recorded in `message_end`.

**What a switch loses (`context_lost_on_switch`):** Every model switch invalidates provider prefix cache (`provider_prompt_cache_invalidated`); cross-provider switches also drop prior provider thinking blocks (`cross_provider_thinking_blocks_dropped`).

## 4. Compaction Reset & Next-Call Switch Verification

- **Explicit cache reset:** `session_before_compact`, `session_compact`, `>40%` prefix shrinkage in `before_provider_request`, and `cacheRead === 0 && cacheWrite === 0` in `message_end` reset `compactionResetPending = true` and clear `lastCallTimestampMs`.
- **Next-call switch mechanics & verification:**
  - *Same provider:* `applyModelSelection` (`ctx.modelRegistry.find(provider, id)` + `pi.setModel`) and `event.payload.model` override take effect immediately on the current call.
  - *Cross provider:* Because Pi `1.8.0` binds the HTTP transport (`openrouter` vs `google`) at `turn_start`, `turn_end` pre-stages cross-provider switches via `ctx.modelRegistry.find(...)` + `pi.setModel(model)` before `turn_start` so the very next LLM call runs on the target provider. Verified live in smoke `jobs/week1-final-smoke/2026-12-11__18-08-10` (Turns `27`, `46`, `50`, `51` switched cleanly to `google` transport with zero OpenRouter `404`s) and unit-tested in [tests/verify_router.py](tests/verify_router.py).

## 5. Two-Provider `$0` Pool & Guardrails

- **Two distinct providers & `>= 3x` spread (`price_checked_date: "2026-12-11"`):** OpenRouter `openrouter/nvidia/nemotron-3.5-super-vl:free` (`$0.15` in / `$0.47` out) and Google AI Studio `gemini/gemini-3.8-flash` (`$0.75` in / `$3.75` out -> **`5.00x` input, `7.98x` output**). Both execute at **`$0` actual spend**; published reference prices serve purely for routing math and counterfactual `Baseline A` estimation in `receipt.json`.
- **Resilience:** `before_provider_headers` + `after_provider_response` + `agent_before_settle` enforce `413` immediate provider switch, `429` daily-cap short-circuit / backoff -> `OPENROUTER_API_KEYS`/`GEMINI_API_KEYS` rotation -> provider switch, `503` bounded backoff (`<= 2`), and `401/402/403/404` failover—logging only safe `key_label` identifiers (`openrouter_key_1`, `gemini_key_1`).
