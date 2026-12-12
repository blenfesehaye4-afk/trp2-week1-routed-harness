# Copperline Model-Routing Design (`DESIGN.md`)

**Branch:** `week1-final` | **Runtime:** `@earendil-works/pi-coding-agent@1.8.0` inside Harbor `0.28.0`

---

## 1. Policy vs. Engine Separation

Copperline decouples **advisory routing** ([plugin/engines.ts](plugin/engines.ts)) from **deterministic policy enforcement** ([policy.json](policy.json) + [plugin/index.ts](plugin/index.ts)):

- **Shared `DecisionEngine` interface:** Any engine implements `recommend(input: RoutingContextInput): Promise<EngineRecommendation>` using policy-supplied `availableModels` and `modelTiers`. Swapping engines requires only setting `PI_ROUTER_ENGINE`—never editing `policy.json`.
  - **`HeuristicFeatureEngine` (`heuristic-v1`, zero LLM calls):** Scores session signals (turn count, consecutive tool failures, repeated single-file edits, stalled turns, `>20,000` prefix tokens, subtask keyword scan) deterministically in `< 1 ms`.
  - **`LlmAdvisorEngine` (`llm-advisor-v1`):** Optional classifier calling Kilo Gateway (`nvidia/nemotron-3.5-lightning:free`, `max_tokens: 120`, zero key required or rotated if `KILO_API_KEYS` set; fails safe to higher tier on error).
- **Post-advice policy enforcement:** After `engine.recommend()` returns, `evaluateRouting()` enforces allowed models & provider availability, struggle step-ups, `payments/`/`auth/`/`security/` sensitive floors, 2-clean-turn step-down guards, `$1.50` task cost ceiling, `8,000 ms` latency target rebalancing, provider soft budgets (`35` Kilo / `4` Google), and warm-cache payback checks.

## 2. Two Routing Levels & Context Integrity

| Level | Trigger Hook / Tool | Context Scope | Outgoing Request Mutation |
| :--- | :--- | :--- | :--- |
| **Level 1 (Per-call)** | `before_provider_request` + `turn_end` | Full active session history | Never rewrites system prompts or normal prefixes; `pi.on("context")` only flattens unsigned non-Google `toolCall`/`toolResult` blocks into text when `activeProvider === "google"` to prevent Gemini `HTTP 400` (`missing thought_signature`) |
| **Level 2 (Sub-task)** | `delegate_subtask` tool (`execute({ spec })`) | Fresh written `spec` (~`spec.length / 4` tokens, min `400`), isolated from parent history | Writes isolated subtask trace without altering parent prompt |

## 3. Switch-Cost & Cache-Warmth Model

Before every candidate switch, `estimateCallCosts()` compares staying vs. switching over `lookahead_turns_for_payback: 2` using published reference rates (`$0.02/$0.096` Kilo serverless ref vs. `$0.75/$3.75` Google) and provider cache TTL (`300s`):
- **Stay cost:** Uses `cache_read` rate when `isCacheWarm === true`, else full `input` rate, plus `output` (`600` projected tokens).
- **Switch cost:** Pays target `cache_write` premium on turn 1 + target `cache_read` on turn 2 (`stay_2 - switch_2` must reach `>= $0.0005` unless overridden by a mandatory floor/struggle/cooldown rule).
- **Worked break-even example (`60,000`-token warm prefix, `600` output tokens, `policy.json` reference rates):**
  - *Warm Google -> Cold Kilo:* Staying warm on Google costs `$0.00450` (cache read) + `$0.00225` (out) = **`$0.00675`**; switching cold to Kilo costs `$0.00150` (cache write) + `$0.000058` (out) = **`$0.001558`**, paying back on **Turn 1** (`+$0.00519` saved immediately).
  - *Warm Google -> Cold OpenRouter backup:* Turn 1 cache write costs `$0.01125` + `$0.000282` = **`$0.011532`** (`+$0.004782` penalty vs. staying); Turn 2 warm read saves `$0.003468/turn`, so 2 turns still lose `$0.001314` and break-even requires **3 turns**.
  - *Warm Kilo -> Cold Google:* Staying warm on Kilo costs **`$0.000658`** vs. **`$0.05850`** cold write on Google (**`88.9x`** higher), so non-mandatory step-ups are blocked by `no_switch_warm_cache_penalty_exceeds_savings` (fired `13` times in held-out traces); only mandatory floors, struggle thresholds, or cold caches (`after compaction`, `TTL > 300s`, or `sub-task`) override it.
- **Logged before & after:** `stay_estimate_usd` and `switch_estimate_usd` are written before the HTTP call; provider `input_tokens`, `cache_read_tokens`, `cache_write_tokens`, `output_tokens`, `actual_cost_usd` (`0`), `reference_cost_usd`, `task_outcome`, and `latency_ms` are recorded in `message_end`.

**What a switch loses (`context_lost_on_switch`):** Every model switch invalidates provider prefix cache (`provider_prompt_cache_invalidated`); cross-provider switches also drop prior provider thinking blocks (`cross_provider_thinking_blocks_dropped`).

## 4. Compaction Reset & Next-Call Switch Verification

- **Explicit cache reset:** `session_before_compact`, `session_compact`, `>40%` prefix shrinkage in `before_provider_request`, and `cacheRead === 0 && cacheWrite === 0` in `message_end` reset `compactionResetPending = true` and clear `lastCallTimestampMs`.
- **Next-call switch mechanics & verification:**
  - *Same provider:* `applyModelSelection` (`ctx.modelRegistry.find(provider, id)` + `pi.setModel`) and `event.payload.model` override take effect immediately on the current call.
  - *Cross provider:* Because Pi `1.8.0` binds the HTTP transport (`kilo` vs `google`) at `turn_start`, `turn_end` pre-stages cross-provider switches via `ctx.modelRegistry.find(...)` + `pi.setModel(model)` before `turn_start` so the very next LLM call runs on the target provider. Verified live in smoke `jobs/week1-final-smoke/2026-12-11__18-08-10` and unit-tested in [tests/verify_router.py](tests/verify_router.py).

## 5. Two-Provider `$0` Pool & Guardrails

- **Two distinct providers & `>= 3x` spread (`price_checked_date: "2026-12-11"`):** Kilo AI Gateway `kilo/nvidia/nemotron-3.5-lightning:free` (`200` req/hr/IP unauthenticated pool; `$0.02` in / `$0.096` out serverless ref) and Google AI Studio `gemini/gemini-3.8-flash` (`20` RPD free tier; `$0.75` in / `$3.75` out -> **`37.50x` input, `39.06x` output**), plus optional OpenRouter backup (`$0.15/$0.47` -> `5.00x`/`7.98x`). All execute at **`$0` actual spend**; published reference prices serve purely for routing math and counterfactual estimation.
- **Unauthenticated Kilo handling & guardrails:** Live probing showed Kilo rejects `Authorization: Bearer public` with `401 INVALID_TOKEN`. Both `pi.registerProvider("kilo", ...)` (`authHeader: false`) and `$HOME/.pi/agent/models.json` plus `before_provider_headers` explicitly strip `Authorization` (`null`) when no real `KILO_API_KEY` is provided (`key_label: "kilo_public_free"`). HTTP `413`/`429`/`503`/`401-404` guardrails rotate keys or fail over cleanly across providers.
