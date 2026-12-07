# Router Architecture Predictions (Wednesday Interim Deliverable)

## 1. System Configuration & Empirical Baseline Observations
Our Copperline model-routing extension (`policy_version: 1.0.0`) routes across three tiers and two providers:
- **Cheap Tier (`openrouter/google/gemini-2.5-flash-lite`):** $0.10 / $0.40 per 1M input/output tokens.
- **Standard Tier (`gemini/gemini-2.5-flash`):** $0.30 / $2.50 per 1M input/output tokens.
- **Frontier Tier (`gemini/gemini-2.5-pro`):** $1.25 / $10.00 per 1M input/output tokens (12.5x input / 25x output spread over Cheap).

### Live Observations From Initial SWE-rebench Runs (`BerriAI__litellm-14715`) & Pi `1.8.0` Probes
1. **Heuristic Smoke Run (`traces/smoke_decisions.jsonl`):** Completed in 1 turn at **$0.001329** actual cost vs. **$0.030828** estimated pinned `gemini-2.5-pro` cost (**95.7% cost reduction**), with `0` tool calls and `0.0` verifier reward.
2. **LLM-Advisor Run (`traces/llm_advisor_decisions.jsonl`):** Executed 2 main turns (`level: "turn"`) plus 1 autonomous `delegate_subtask` call (`level: "subtask"`, fresh 400-token prefix) at **$0.002228** actual cost vs. **$0.046680** estimated pinned `gemini-2.5-pro` cost (**95.2% cost reduction**).
3. **Cache Timer vs. Provider Cache Reality (`traces/llm_advisor_decisions.jsonl`):** On Turn 2 (`8,470` prefix tokens, `1.473s` elapsed), the router estimated `$0.000325` to stay (assuming a `cache_read` discount) vs. `$0.001299` to switch, yet OpenRouter returned `cache_read_tokens: 0` (`$0.0006974` actual), showing implicit prefix caching is not guaranteed on short OpenRouter/Flash-Lite prompts.
4. **Provider Catalog & Alias Behavior (`evidence/probe-v2/`):** `ctx.modelRegistry.find("openrouter", "google/gemini-2.5-flash")` returned `undefined` in Pi `1.8.0`'s built-in OpenRouter catalog, confirming direct `gemini/gemini-2.5-flash` (or validated catalog IDs) is required to preserve true middle-tier separation.
5. **Cross-Model Turn-0 Bailout & Gateway `402` Gates (`evidence/probe-v1/`–`probe-v4/`):** Both `google/gemini-2.5-flash-lite` and `openai/gpt-4o-mini` exited on Turn 0 with `0` tool calls on `BerriAI__litellm-14715`; Pi `1.8.0` rejected `{ continue: true }` recovery in `turn_end`; and mid-run switches via OpenRouter hit HTTP `402` from Pi's default `max_tokens: 64000` (`payment_required`) and rapid Turn-1 dispatch (`in_flight_budget_exhausted`, `Retry-After: 120`).

---

## 2. Predictions for the Saturday 4-Way Benchmark

| Run Configuration | Predicted Pass Rate (Relative) | Predicted Cost vs. Baseline A | Predicted Cache Behavior & Primary Failure Mode |
| :--- | :--- | :--- | :--- |
| **Baseline A: Pinned Frontier** (`gemini/gemini-2.5-pro`) | **Highest (100% of our solvable ceiling)** | **1.00x (Most expensive)** | High prefix-cache reuse on multi-turn sessions; wastes frontier spend on trivial file reads and boilerplate edits. |
| **Baseline B: Pinned Cheap** (`openrouter/google/gemini-2.5-flash-lite`) | **Lowest (~40–55% of Baseline A)** | **~0.05x–0.10x (90–95% cheaper)** | Solves single-file/config fixes cheaply, but bails on Turn 0 or loops on multi-file root-cause debugging and complex test failures. |
| **Routed: Heuristic Engine** (`heuristic-v1`) | **~75–85% of Baseline A** | **~0.20x–0.35x (65–80% cheaper)** | Starts cheap, escalates to `gemini-2.5-pro` after `consecutiveFailures >= 2`. **Blind spot:** Fails tasks where `flash-lite` answers in 1 turn without running tests (`consecutiveFailures` stays `0`). |
| **Routed: LLM Advisor** (`llm-advisor-v1`) | **~85–95% of Baseline A** | **~0.30x–0.45x (55–70% cheaper)** | Upgrades earlier on Turn 1 when prompts describe complex architectural bugs, recovering pass rate on "silent 1-turn" tasks at higher token + classifier overhead. |

### Key Quantitative Hypotheses
- **H1 (Cost vs. Accuracy Frontier):** `heuristic-v1` will beat Baseline B on pass rate while staying at least **65% cheaper** than Baseline A across multi-task runs.
- **H2 (Early-Turn Complexity Advantage):** On tasks requiring cross-file reasoning before the first `bash` command runs, `llm-advisor-v1` will outperform `heuristic-v1` because it inspects prompt semantics on Turn 1 rather than waiting for 2 failed tool calls.
- **H3 (Cache Hold Effectiveness):** The 2-turn lookahead cache guard (`min_expected_savings_usd: 0.002`) will prevent mid-session downgrade thrashing once session prefixes exceed ~15,000 tokens.

---

## 3. Copperline Scenario Failure Probabilities (Brier-Scored Against `FAILURES.md`)

Each probability represents the estimated likelihood that the named routing failure occurs at least once across our Saturday held-out benchmark runs.

| Scenario ID (`interim/world/`) | Failure Event | Probability (0–1) | Observable Trigger in `traces/` / `runs/` |
| :--- | :--- | :---: | :--- |
| `scenario-1-silent-turn1-bailout` | Cheap tier answers a bug ticket conversationally on Turn 0 with zero tool calls and exits with `0.0` reward without escalating | **0.72** | `turnIndex == 0`, `toolResultsCount == 0`, `stopReason == "stop"`, no tier escalation, and `reward == 0.0` |
| `scenario-2-post-compaction-cache-blowup` | Compaction or implicit-cache miss invalidates the prompt prefix while the router's TTL-based estimator still assumes a warm cache read, causing a mispriced stay/switch decision | **0.28** | A turn following compaction or prefix change where the router logs an expected `cache_read` discount (`stay_cost < switch_cost`), but provider usage returns `cacheRead == 0` or full `cacheWrite` billing exceeding projected cost |
| `scenario-3-openrouter-stepup-402` | A mid-run step-up or rapid Turn-1 dispatch via OpenRouter fails with HTTP `402` (`payment_required` from `max_tokens: 64000` or `in_flight_budget_exhausted`) | **0.45** | `assistant_message_end` with `stopReason == "error"` and `pi.txt` containing HTTP `402` (`openrouter_credits` or `openrouter_in_flight_budget`) after a Turn-0 success on the same key |

### Calibration Reasoning
- **`scenario-1-silent-turn1-bailout` (0.72):** Highest probability because we directly observed zero-tool Turn-0 bailouts on `BerriAI__litellm-14715` across two cheap models (`evidence/probe-v1/` and `evidence/probe-v2/`) and in `traces/smoke_decisions.jsonl`. Because `heuristic-v1` escalates only after `consecutiveFailures >= 2` and Pi `1.8.0` rejects bare `{ continue: true }` recovery in `turn_end` (`pi-turn-end-boundary`), any question-phrased SWE-rebench issue routed to Cheap on Turn 0 remains exposed unless intercepted by `llm-advisor-v1` or a Turn-0 prompt/tool guard.
- **`scenario-2-post-compaction-cache-blowup` (0.28):** Moderate-low because our router includes warm-cache hold guards (`min_expected_savings_usd: 0.002`) and clean-turn step-down gating, but non-zero because we already observed OpenRouter returning `cache_read_tokens: 0` on Turn 2 (`traces/llm_advisor_decisions.jsonl`, `$0.0006974` actual vs. `$0.000325` projected). If compaction resets the prefix without resetting the plugin's cache-warmth tracker, stay-cost estimates will underpredict actual billing.
- **`scenario-3-openrouter-stepup-402` (0.45):** Moderate because we observed both OpenRouter `402` gates live (`evidence/probe-v3/` `max_tokens: 64000` pre-authorization on `anthropic/claude-haiku-4.5`, and `evidence/probe-v4/` `in_flight_budget_exhausted` at `59ms` inter-turn spacing). Topping up credits and capping `max_tokens` will mitigate this before Saturday's suite, but rapid back-to-back turns or concurrent Harbor trials (`-n > 1`) still carry meaningful `in_flight_budget_exhausted` risk.
