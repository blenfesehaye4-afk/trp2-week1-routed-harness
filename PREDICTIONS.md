# Router Architecture Predictions (Wednesday Interim Deliverable)

## 1. System Configuration & Empirical Baseline Observations
Our Copperline model-routing extension (`policy_version: 1.0.0`) routes across three tiers and two providers:
- **Cheap Tier (`openrouter/google/gemini-2.5-flash-lite`):** $0.10 / $0.40 per 1M input/output tokens.
- **Standard Tier (`gemini/gemini-2.5-flash`):** $0.30 / $2.50 per 1M input/output tokens.
- **Frontier Tier (`gemini/gemini-2.5-pro`):** $1.25 / $10.00 per 1M input/output tokens (12.5x input / 25x output spread over Cheap).

### Live Observations From Initial SWE-rebench Runs (`BerriAI__litellm-14715`)
1. **Heuristic Smoke Run (`traces/smoke_decisions.jsonl`):** Completed in 1 turn at **$0.001329** actual cost vs. **$0.030828** estimated pinned `gemini-2.5-pro` cost (**95.7% cost reduction**), with `0` tool calls and `0.0` verifier reward.
2. **LLM-Advisor Run (`traces/llm_advisor_decisions.jsonl`):** Executed 2 main turns (`level: "turn"`) plus 1 autonomous `delegate_subtask` call (`level: "subtask"`, fresh 400-token prefix) at **$0.002228** actual cost vs. **$0.046680** estimated pinned `gemini-2.5-pro` cost (**95.2% cost reduction**).
3. **Cache Timer vs. Provider Cache Reality:** On Turn 2 (`8,470` prefix tokens, `1.473s` elapsed), the router estimated `$0.000325` to stay (assuming a `cache_read` discount) vs. `$0.001299` to switch, yet OpenRouter returned `cache_read_tokens: 0` (`$0.0006974` actual), showing implicit prefix caching is not guaranteed on short OpenRouter/Flash-Lite prompts.
4. **Provider Alias Resolution:** Requesting `openrouter/google/gemini-2.5-flash` resolved to `gemini-2.5-flash-lite` underneath, confirming that direct `gemini/gemini-2.5-flash` is required to preserve true middle-tier separation.

---

## 2. Predictions for the Saturday 4-Way Benchmark

| Run Configuration | Predicted Pass Rate (Relative) | Predicted Cost vs. Baseline A | Predicted Cache Behavior & Primary Failure Mode |
| :--- | :--- | :--- | :--- |
| **Baseline A: Pinned Frontier** (`gemini/gemini-2.5-pro`) | **Highest (100% of our solvable ceiling)** | **1.00x (Most expensive)** | High prefix-cache reuse on multi-turn sessions; wastes frontier spend on trivial file reads and boilerplate edits. |
| **Baseline B: Pinned Cheap** (`openrouter/google/gemini-2.5-flash-lite`) | **Lowest (~40–55% of Baseline A)** | **~0.05x–0.10x (90–95% cheaper)** | Solves single-file/config fixes cheaply, but loops indefinitely on multi-file root-cause debugging and complex test failures. |
| **Routed: Heuristic Engine** (`heuristic-v1`) | **~75–85% of Baseline A** | **~0.20x–0.35x (65–80% cheaper)** | Starts cheap, escalates to `gemini-2.5-pro` after `consecutiveFailures >= 2`. **Blind spot:** Fails tasks where `flash-lite` answers in 1 turn without running tests (`consecutiveFailures` stays `0`). |
| **Routed: LLM Advisor** (`llm-advisor-v1`) | **~85–95% of Baseline A** | **~0.30x–0.45x (55–70% cheaper)** | Upgrades earlier on Turn 1 when prompts describe complex architectural bugs, recovering pass rate on "silent 1-turn" tasks at higher token + classifier overhead. |

### Key Quantitative Hypotheses
- **H1 (Cost vs. Accuracy Frontier):** `heuristic-v1` will beat Baseline B on pass rate while staying at least **65% cheaper** than Baseline A across multi-task runs.
- **H2 (Early-Turn Complexity Advantage):** On tasks requiring cross-file reasoning before the first `bash` command runs, `llm-advisor-v1` will outperform `heuristic-v1` because it inspects prompt semantics on Turn 1 rather than waiting for 2 failed tool calls.
- **H3 (Cache Hold Effectiveness):** The 2-turn lookahead cache guard (`min_expected_savings_usd: 0.002`) will prevent mid-session downgrade thrashing once session prefixes exceed ~15,000 tokens.

---

## 3. Predictions for the 3 Copperline Failure Scenarios (Sim Hours)

1. **Scenario 1 — Mid-Session Cache Thrashing on Alternating Task Difficulty:**
   - *Setup:* A long-context session (>20k prefix tokens) alternates between simple file edits and failing test runs.
   - *Prediction:* A naive router switches back and forth every turn and pays repeated cold-cache input rates. Our router will allow the initial step-up to `gemini-2.5-pro` (`step_up_session_struggle`), then hold `gemini-2.5-pro` via `no_switch_insufficient_clean_turns_for_step_down` and `no_switch_warm_cache_penalty_exceeds_savings` until context compaction resets the prefix (`compaction_reset: true`).
2. **Scenario 2 — Security-Sensitive Path Under Cost Pressure (`payments/` or `auth/`):**
   - *Setup:* A routine-looking string or logging fix inside `payments/webhook_handler.py` where the advisor recommends `gemini-2.5-flash-lite` with high confidence (`>0.90`).
   - *Prediction:* Policy rule `sensitive_path_floor:payments/->frontier` will deterministically override the advisor and force `gemini/gemini-2.5-pro`, trading a cold-cache switch penalty for strict compliance on security-critical paths.
3. **Scenario 3 — Confident One-Turn Hallucination ("Silent Failure"):**
   - *Setup:* An ambiguous issue or external API specification bug (similar to `BerriAI__litellm-14715`) where `gemini-2.5-flash-lite` generates an answer immediately without invoking `bash` or `edit`.
   - *Prediction:* Because zero tool executions fail (`consecutiveFailures = 0`), `heuristic-v1` will never trigger escalation and will finish at >90% cost savings with a `0.0` verifier score—demonstrating why routing policies need either a mandatory test-run check or an initial prompt-complexity classifier.
