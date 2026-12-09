# Technical Sources & Empirical Evidence (Copperline World)

**Date**: 2026-12-09  
**Related Docs**: [interim/ADMISSION.md](file:///C:/Users/Bibi/trp2-week1-routed-harness/interim/ADMISSION.md), [interim/PLAYS.md](file:///C:/Users/Bibi/trp2-week1-routed-harness/interim/PLAYS.md), [PREDICTIONS.md](file:///C:/Users/Bibi/trp2-week1-routed-harness/PREDICTIONS.md)

This document grounds the admitted Copperline world (`world/software/blenfesehaye4-copperline-routing`, local `world.yaml` `id: software/copperline-routing`) and all three admitted scenarios in `interim/world/` against committed repository artifacts, Pi `1.8.0` reference documentation, provider prompt-caching/limits documentation, and local empirical traces.

---

## 1. Admitted World & Scenario Grounding

- **World (`world/software/blenfesehaye4-copperline-routing`)**: Defined in `interim/world/01-turn0-bailout/world.yaml`, `interim/world/02-cache-cost-mispricing/world.yaml`, and `interim/world/03-gateway-402-stepup/world.yaml` (`id: software/copperline-routing`, `domain: software`, `version: 1.0.0`, 10 components, recorded in `interim/ADMISSION.md`).
- **Scenario 1 — `01-turn0-bailout` (`copperline-turn0-bailout`, v1.0.0)**: *Silent Turn-0 bailouts on cheap-routed sessions* (`interim/world/01-turn0-bailout/scenario.yaml`, `sealed.yaml`, `rubric.yaml`). Grounded by `silent-turn1-qa-bailout`, `pi-turn-end-boundary`, and `pi-midrun-setmodel`.
- **Scenario 2 — `02-cache-cost-mispricing` (`copperline-cache-cost-mispricing`, v1.0.0)**: *Post-compaction cache-cost mispricing on the routing dashboard* (`interim/world/02-cache-cost-mispricing/scenario.yaml`, `sealed.yaml`, `rubric.yaml`). Grounded by `post-compaction-cache-invalidation` and `policy.json` / `plugin/index.ts` cache-pricing assumptions.
- **Scenario 3 — `03-gateway-402-stepup` (`copperline-gateway-402-stepup`, v1.0.0)**: *OpenRouter gateway rejects mid-run model step-ups under scaled workers* (`interim/world/03-gateway-402-stepup/scenario.yaml`, `sealed.yaml`, `rubric.yaml`). Grounded by `openrouter-preauth-402` and `pi-midrun-setmodel`.

---

## 2. Mechanism Aliases & Grounding Matrix

| Mechanism Alias | Admitted Scenario(s) | Empirical Evidence & Local Documentation |
| :--- | :--- | :--- |
| `silent-turn1-qa-bailout` | `copperline-turn0-bailout` | `evidence/probe-v1/routing-traces.jsonl` (`google/gemini-2.5-flash-lite`, Turn 0, `12,113 ms` total trace span, `stopReason: "stop"`, `toolResultsCount: 0`, `1,871` input / `2,798` output / `2,342` reasoning tokens, `cost.total: $0.0013063`); `evidence/probe-v2/routing-traces.jsonl` (`openai/gpt-4o-mini`, Turn 0, `11,088 ms` total trace span, `stopReason: "stop"`, `toolResultsCount: 0`, `1,586` input / `361` output tokens, `cost.total: $0.0004545`); `traces/smoke_decisions.jsonl` & `traces/smoke_receipt.json` (`heuristic-v1`, 1 turn, `latency_ms: 10440`, `$0.001329` actual vs. `$0.030828` pinned baseline estimate, `1,918` input / `2,843` output tokens, `0` tools, `0.0` reward per `PREDICTIONS.md`). |
| `pi-turn-end-boundary` | `copperline-turn0-bailout` | `evidence/probe-v1/pi.txt` (`Extension error (<boundary>): turn_end requested continuation without runnable model context` and `{"type":"thinking_level_changed","level":"off"}`); Pi `1.8.0` (`@earendil-works/pi-coding-agent` `docs/extensions.md` referenced in `evidence/probe-v1/pi.txt`, local copy in `docs/pi-ref/extensions.md` `L663–L750` covering `turn_start / turn_end`, `agent_before_settle`, and `continue: true` boundary semantics). |
| `pi-midrun-setmodel` | `copperline-turn0-bailout`, `copperline-gateway-402-stepup` | `docs/pi-ref/extensions.md` (`L1957–L1964` `pi.setModel(model)`, `L1216–L1224` `ctx.modelRegistry`, `L357` `before_provider_request`, `L935` `model_select`); `src/probe_plugin.ts`; `evidence/probe-v1/`–`probe-v4/` `routing-traces.jsonl` (`model_select` / `switch_attempt` with `setModelReturned: true` and updated `before_provider_request` `payloadModel` on Turn 1 in `probe-v3` and `probe-v4`); `PREDICTIONS.md` (noting `ctx.modelRegistry.find("openrouter", "google/gemini-2.5-flash")` returning `undefined` during `probe-v2` setup). |
| `post-compaction-cache-invalidation` | `copperline-cache-cost-mispricing` | `traces/llm_advisor_decisions.jsonl` & `traces/llm_advisor_receipt.json` (`llm-advisor-v1`, Turn 1 `latency_ms: 13465` at `$0.0015306`, subtask `0.01 s` later with `400` prefix tokens, Turn 2 `1.473 s` later with `prefix_tokens_estimate: 8470`, `is_warm: true`, `latency_ms: 5198`: router projected `stay_estimate_usd: $0.000325` vs. `switch_estimate_usd: $0.001299`, while OpenRouter reported `cache_read_tokens: 0`, `5,298` input / `419` output tokens, and `actual_cost_usd: $0.0006974`; run total `$0.002228` vs. `$0.04668` pinned estimate); `NOTES_FOR_DOCS.md`; `PREDICTIONS.md`; `policy.json` (`cache_ttl_seconds: 300`, `cache_read` at `0.1x` input and `cache_write` at `1.25x` input); `plugin/index.ts` (`estimateCallCosts`, `compactionResetPending`, `isCacheWarm`). |
| `openrouter-preauth-402` | `copperline-gateway-402-stepup` | `evidence/probe-v3/pi.txt` & `evidence/probe-v3/routing-traces.jsonl` (`2,588 ms` total trace span; Turn 0 `openai/gpt-4o-mini` `stopReason: "toolUse"`, `1,010` input / `18` output tokens, `$0.0001623`; Turn 1 switch to `anthropic/claude-haiku-4.5` failed in `223 ms` with HTTP `402` `error_type: "payment_required"`, `limit_source: "openrouter_credits"`: requested `64000` `max_tokens` vs. `7688` affordable, remedy `https://openrouter.ai/settings/credits`); `evidence/probe-v4/pi.txt` & `evidence/probe-v4/routing-traces.jsonl` (`3,182 ms` total trace span; Turn 1 switch to `google/gemini-2.5-flash-lite` fired `59 ms` after Turn 0 `assistant_message_end` and failed in `391 ms` with HTTP `402` `reason: "in_flight_budget_exhausted"`, `limit_source: "openrouter_in_flight_budget"`, `Retry-After: "120"`); OpenRouter limits docs (`https://openrouter.ai/docs/api_reference/limits`). |

---

## 3. Repository Artifact & Documentation Index

### Platform & Provider Caching References
- **`docs/pi-ref/extensions.md`**: Local Pi `1.8.0` extension API reference covering `turn_end` continuation rules, `agent_before_settle`, `before_provider_request`, `session_before_compact` / `session_compact`, `model_select`, `ctx.modelRegistry`, and `pi.setModel()`. (Referenced inside live session system prompts as `@earendil-works/pi-coding-agent` `docs/extensions.md` in `evidence/probe-v1/pi.txt`–`probe-v4/pi.txt`.)
- **Provider Prompt Caching & Gateway Limits Docs**:
  - Anthropic Prompt Caching (`https://platform.claude.com/docs/en/build-with-claude/prompt-caching`): `1.25x` 5-min write, `2.00x` 1-hr write, `0.10x` read; cumulative prefix hash invalidated on compaction.
  - Google Gemini 2.5 Caching & Pricing (`https://aistudio.google.com/docs/caching`, `https://aistudio.google.com/docs/pricing`): `90%` `cached_content_token_count` discount (`gemini-2.5-flash` `$0.30` -> `$0.03`/1M, `gemini-2.5-pro` `$1.25` -> `$0.125`/1M; misses bill `1.00x` uncached).
  - OpenRouter API Limits (`https://openrouter.ai/docs/api_reference/limits` & `https://openrouter.ai/settings/credits`): `openrouter_credits` (`402 payment_required` against requested `max_tokens`) and `openrouter_in_flight_budget` (`402 in_flight_budget_exhausted`, `Retry-After: 120`).
- **`policy.json`, `plugin/index.ts`, & `plugin/engines.ts`**: Copperline routing policy (`policy_version: 1.0.0`, `min_expected_savings_usd: 0.0005`, `cache_ttl_seconds: 300`), decision engines (`heuristic-v1`, `llm-advisor-v1`), and extension implementation encoding tier pricing tables (`cache_read` = `0.1x` input, `cache_write` = `1.25x` input across `openrouter/google/gemini-2.5-flash-lite`, `gemini/gemini-2.5-flash`, and `gemini/gemini-2.5-pro`), `/route` and `/route-off` commands, and `compactionResetPending` invalidation handling.
- **`NOTES_FOR_DOCS.md` & `PREDICTIONS.md`**: Document the Turn-2 OpenRouter/Gemini Flash-Lite implicit prefix-caching miss (`cache_read_tokens: 0` vs. router `stay_estimate_usd: $0.000325`), provider caching tier behavior, and the three Copperline failure probabilities.

### Harness, Probes & Committed Traces
- **`harbor_adapter/routed_pi.py`**, **`src/routed_pi_adapter.py`**, & **`src/probe_plugin.ts`**: Harbor adapters (`RoutedPiAgent`, `RoutedPi`) and minimal Pi `1.8.0` probe extension verifying `turn_end` hooks and mid-run `pi.setModel()` switches.
- **`evidence/probe-v1/`** (`pi.txt`, `routing-traces.jsonl`): Turn-0 Q&A bailout on `google/gemini-2.5-flash-lite`, `thinking_level_changed: "off"`, and `turn_end` continuation boundary error.
- **`evidence/probe-v2/`** (`pi.txt`, `routing-traces.jsonl`): Turn-0 Q&A bailout on `openai/gpt-4o-mini` and `pi.setModel()` trace (`anthropic/claude-haiku-4.5`).
- **`evidence/probe-v3/`** (`pi.txt`, `routing-traces.jsonl`): Isolated 2-turn run (`openai/gpt-4o-mini` -> `anthropic/claude-haiku-4.5`) confirming Turn-1 `payloadModel` switch and capturing OpenRouter `402 payment_required` (`64000` requested vs. `7688` affordable).
- **`evidence/probe-v4/`** (`pi.txt`, `routing-traces.jsonl`): Isolated 2-turn run (`openai/gpt-4o-mini` -> `google/gemini-2.5-flash-lite`) confirming Turn-1 `payloadModel` switch and capturing OpenRouter `402 in_flight_budget_exhausted` (`59 ms` inter-turn gap, `Retry-After: 120`).
- **`traces/smoke_decisions.jsonl`** & **`traces/smoke_receipt.json`**: Heuristic baseline (`heuristic-v1`) smoke trace (`$0.001329` actual vs. `$0.030828` pinned frontier estimate, `0` tool calls, `cache_hit_rate_pct: 0`).
- **`traces/llm_advisor_decisions.jsonl`** & **`traces/llm_advisor_receipt.json`**: LLM-advisor (`llm-advisor-v1`) trace (`$0.002228` actual vs. `$0.046680` pinned frontier estimate, `cache_hit_rate_pct: 0`, Turn-2 `cache_read_tokens: 0` discrepancy).

### Admitted World & Scenario Packs
- **`interim/ADMISSION.md`**: Admission summary for `world/software/blenfesehaye4-copperline-routing` and all three scenarios.
- **`interim/world/01-turn0-bailout/`**: `world.yaml`, `scenario.yaml` (`copperline-turn0-bailout`), `sealed.yaml`, `rubric.yaml`.
- **`interim/world/02-cache-cost-mispricing/`**: `world.yaml`, `scenario.yaml` (`copperline-cache-cost-mispricing`), `sealed.yaml`, `rubric.yaml`.
- **`interim/world/03-gateway-402-stepup/`**: `world.yaml`, `scenario.yaml` (`copperline-gateway-402-stepup`), `sealed.yaml`, `rubric.yaml`.
