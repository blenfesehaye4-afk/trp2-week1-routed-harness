# Observed Failures & Brier Score Analysis (`FAILURES.md`)

This document records every failure observed across the held-out `Best` evaluation (`traces/<task_id>.jsonl`, `200` total turns across `5` tasks) and scores them against the pre-run probabilities frozen in [PREDICTIONS.md](PREDICTIONS.md) (commit `524081b`, prior to held-out execution).

---

## 1. Brier Score Against `PREDICTIONS.md` Scenarios (Brier 1950)

$$\text{Brier Score} = \frac{1}{N}\sum_{i=1}^{N}(p_i - o_i)^2 = \frac{0.5184 + 0.5184 + 0.2025}{3} = \mathbf{0.4131}$$

| Interim Scenario ID | Predicted $p_i$ | Observed $o_i$ | $(p_i - o_i)^2$ | Evidence in Held-Out `traces/` |
| :--- | :---: | :---: | :---: | :--- |
| `copperline-turn0-bailout` | `0.72` | `0` | `0.5184` | `0` occurrences: none of the 5 held-out tasks exited on Turn 0 with `stop` and zero tool calls (`10`–`79` turns executed per task). |
| `copperline-cache-cost-mispricing` | `0.28` | `1` | `0.5184` | **`12` occurrences** where `cache_state.is_warm == true`, provider returned `cache_read_tokens == 0`, and `reported_usage.reference_cost_usd` exceeded `stay_estimate_usd` (e.g., `copier-2646` Turns 14, 18, 29, 62, 71). |
| `copperline-gateway-402-stepup` | `0.45` | `0` | `0.2025` | `0` occurrences: zero HTTP `402` errors across all 200 turns. |

### Why the Misses Happened (Calibration Postmortem)

Our Brier score (`0.4131`, worse than a `0.25` uninformative `0.50` baseline) was driven by **engineering mitigations applied between the Wednesday Interim freeze (`policy_version: 1.0.0`) and the Saturday Final run (`1.3.0`)**:

1. **Over-predicted `copperline-turn0-bailout` (`0.72` vs. `0`):** At interim freeze, Turn 0 routed to `openrouter/google/gemini-2.5-flash-lite` using a broken `pi.setModel(provider, id)` signature. In `1.3.0`, switching the default tier to `kilo/nvidia/nemotron-3.5-lightning:free`, fixing `ctx.modelRegistry.find(...)`, and adding a Turn-0 bailout guard eliminated Turn-0 exits across all 5 held-out tasks.
2. **Under-predicted `copperline-cache-cost-mispricing` (`0.28` vs. `1`):** We assumed the 2-turn cache guard and `cacheRead === 0` reset would keep warm-cache mispricing rare. In practice, cross-provider handoffs into Google Gemini triggered `pi.on("context", ...)` flattening of unsigned foreign `toolCall` blocks and provider-side implicit cache eviction, causing `12` turns where `is_warm` was `true` (`stay_estimate_usd` assumed `0.10x` cache read) yet Google billed `100%` uncached input. Example: on `traces/copier-org__copier-2646.jsonl` Turn 71, the router estimated `$0.005564` to stay warm, while Google returned `cache_read_tokens: 0` on `44,325` input tokens (`$0.035216` reference cost—`6.3x` higher than estimated).
3. **Over-predicted `copperline-gateway-402-stepup` (`0.45` vs. `0`):** At interim freeze, all cheap and step-up traffic traversed OpenRouter paid credits (which failed with `402` in `probe-v3`/`probe-v4`). Migrating the primary pool to Kilo's unauthenticated `:free` gateway and direct Google AI Studio removed OpenRouter `402` errors completely—replacing them with Google `429` RPD limits and Kilo timeouts instead.

**Calibration takeaway:** A Brier score of `0.4131` (worse than the `0.25` uninformative `0.50` baseline) shows our frozen probabilities (`0.72`, `0.28`, `0.45`) were overconfident relative to a small `5`-task noisy Harbor benchmark and planned `1.0.0 -> 1.3.0` mitigations. We keep [PREDICTIONS.md](PREDICTIONS.md) frozen at pre-run commit `524081b` for integrity, and for future evaluations will shrink forecasts toward `[0.35, 0.65]` whenever $n \le 5$ or when engineering fixes remain in flight.

---

## 2. Unpredicted Failures Observed in Held-Out Runs

### F1 — Cross-Provider Gemini `HTTP 400` (`missing thought_signature`) [Fixed Before Final Export]
- **Symptom:** Initial `Best` runs failed immediately upon switching from Kilo to Google Gemini (`copier-2646` crashed at `3m 33s` with `HTTP 400: Function call is missing a thought_signature`).
- **Root cause:** Google's Gemini 3.x tool-calling API strictly validates cryptographic `thought_signature` fields on prior assistant `toolCall` parts in conversation history. When Pi `1.8.0` switched from Kilo (which emits standard OpenAI-format `toolCall` objects without Google `thoughtSignature`) to Google mid-session, Google rejected the entire transcript.
- **Mitigation during held-out runs & final context-integrity correction:** During the held-out runs, a narrow `pi.on("context", ...)` adapter flattened unsigned non-Google `toolCall`/`toolResult` pairs for Google turns, yielding **zero `HTTP 400` errors** across `84` Google turns. However, mutating `messages` inside `pi.on("context")` altered shared session history outside sub-tasks and contributed to cache misses. In the final hardened `plugin/index.ts`, that `pi.on("context")` hook was **removed completely** so Pi's normal message history, system prompt, and tool list remain strictly untouched outside Level 2 `delegate_subtask`; proper Gemini cross-provider compatibility belongs in a request-local provider serializer in Pi core (disclosed in [KNOWN_GAPS.md](KNOWN_GAPS.md) #8).

### F2 — Telemetry Under-Counting of Staged Cross-Provider Switches (`2` Logged vs. `38` Observed)
- **Symptom:** `RESULTS.md` and `runs/best/*/receipt.json` report `switch_count: 2` total (`2` on `copier-2646`, `0` on the other 4 tasks), even though all 5 traces ran on both Kilo and Google with **`38` actual turn-to-turn provider transitions** (`17` copier, `3` hermes-webui, `3` fusesoc, `6` pyinfra, `9` ytmusicapi).
- **Root cause:** Because Pi `1.8.0` binds the HTTP provider transport at `turn_start`, `plugin/index.ts` defers cross-provider changes in `before_provider_request` (`policy_rule_fired: "staged_cross_provider_switch_next_turn"`, `switched: false`) and applies `pi.setModel(...)` during `turn_end`. When the next turn's `before_provider_request` fires, `currentModel` has already updated to the newly staged model, so `previous_model === selected_model` and `switched` evaluates to `false`.
- **Impact:** Under-reports switch counts in receipts and summary tables; disclosed in [RESULTS.md](RESULTS.md) and [KNOWN_GAPS.md](KNOWN_GAPS.md).

### F3 — Upstream Free-Tier Rate Limits, `503`s, and `300s` Timeouts (`29` Errors / `200` Turns)
- **Observed error breakdown (`traces/`):**
  - Google AI Studio `HTTP 429` (`20` RPD per-project cap across 5 rotating projects): **`19`** turns (`copier`: 4, `hermes-webui`: 4, `fusesoc`: 4, `pyinfra`: 3, `ytmusicapi`: 4).
  - Google AI Studio `HTTP 503` (transient service unavailable): **`6`** turns (`copier`: 4, `pyinfra`: 1, `ytmusicapi`: 1).
  - Kilo AI Gateway `Request timed out` (`300,000 ms` abort): **`3`** turns (all on `copier-2646`, adding ~`15` minutes of wall-clock latency).
  - Kilo AI Gateway `HTTP 503`: **`1`** turn (`hermes-webui-330`).
- **Behavior:** All `29` errors were absorbed with `0` Harbor exceptions via key rotation, bounded backoff, and cross-provider failover, though quota exhaustion truncated Google escalations on `hermes-webui-330` (`5` Google turns) and `fusesoc-776` (`5` Google turns).

### F4 — Zero Held-Out Task Resolution (`0/5` Across A, B, and Best)
- **Symptom:** All three agent configurations scored `0.0` on all 5 held-out tasks (`oracle` passed `4/5`, failing only `ytmusicapi-909` due to live YouTube auth).
- **Root cause:** Free-tier model capability ceilings (`nemotron-3.5-lightning:free`, `gemini-3.8-flash`), combined with Gemini RPD exhaustion and Kilo timeouts, prevented complete fail-to-pass + pass-to-pass patches within trial budgets.
