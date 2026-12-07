# Technical Sources & Empirical Evidence (Copperline World)

Every technical mechanism referenced in `interim/world/` and `PREDICTIONS.md` is indexed below by alias, linking official platform documentation to our committed local traces.

---

## 1. Mechanism Aliases & Grounding

| Mechanism Alias | Layer | Summary of Behavior | Primary Evidence / Documentation |
| :--- | :--- | :--- | :--- |
| `silent-turn1-qa-bailout` | Model + Harness | Cheap models treat raw SWE-rebench issue text as conversational Q&A, emit `0` tool calls (`toolResultsCount: 0`, `stopReason: "stop"`), and terminate on Turn 0 with `0.0` verifier reward while `consecutiveFailures` remains `0`. | Local traces: `evidence/probe-v1/routing-traces.jsonl` (`google/gemini-2.5-flash-lite`, `$0.0013`), `evidence/probe-v2/routing-traces.jsonl` (`openai/gpt-4o-mini`, `$0.0004545`), `traces/smoke_decisions.jsonl` (`$0.001329`, `0` tools). |
| `pi-turn-end-boundary` | Pi `1.8.0` Runtime | Returning `{ continue: true }` from a `turn_end` extension hook after a zero-tool assistant turn fails with `Extension error (<boundary>): turn_end requested continuation without runnable model context`. Switching from Gemini to `openai/gpt-4o-mini` also triggers automatic `thinking_level_changed: "off"` clamping. | Local trace: `evidence/probe-v1/pi.txt` and `evidence/probe-v1/routing-traces.jsonl`; Pi `1.8.0` (`@earendil-works/pi-coding-agent@1.8.0`) `docs/extensions.md` (`turn_end`, `pi.setModel()`). |
| `pi-midrun-setmodel` | Pi `1.8.0` Runtime | Calling `await pi.setModel(target)` inside `turn_end` updates `ctx.model` immediately and routes the very next LLM HTTP request (`before_provider_request` `payloadModel`) to the new provider/model. Missing catalog IDs (e.g., `openrouter` / `google/gemini-2.5-flash`) return `undefined` from `ctx.modelRegistry.find()`. | Local traces: `evidence/probe-v2/routing-traces.jsonl` (registry miss), `evidence/probe-v3/routing-traces.jsonl` (`gpt-4o-mini` -> `anthropic/claude-haiku-4.5`), `evidence/probe-v4/routing-traces.jsonl` (`gpt-4o-mini` -> `google/gemini-2.5-flash-lite`). |
| `post-compaction-cache-invalidation` | Router Plugin + Provider Cache | Session compaction rewrites the conversation prefix and invalidates upstream prompt caches. A switch-cost estimator that tracks only wall-clock TTL or assumes implicit cache hits misprices "stay" cost as a discounted cache read when the provider bills uncached input or a `1.25x` cache write. | Local trace: `traces/llm_advisor_decisions.jsonl` (Turn 2: `8,470` prefix tokens, `1.473s` elapsed; router projected `$0.000325` warm stay cost, OpenRouter returned `cache_read_tokens: 0` at `$0.0006974` actual). Provider caching docs: Anthropic Prompt Caching (`1.25x` 5-min write, `2x` 1-hr write, `0.1x` read / `0.05x` on 5.5 tier, 5-min TTL), OpenAI/OpenRouter caching (`1.25x` write on GPT-5.6+, 30-min TTL, `0.25x–0.50x` read), Google Gemini implicit caching via OpenRouter (no write fee, `0.25x` cached read). |
| `openrouter-preauth-402` | Gateway (OpenRouter) + Pi `1.8.0` | Mid-run step-ups fail immediately with HTTP `402` even while cheap turns succeed on the same API key due to two OpenRouter reservation gates: (1) Pi sends default `max_tokens: 64000` for `anthropic/claude-haiku-4.5`, triggering `payment_required` (`limit_source: "openrouter_credits"`) when remaining balance cannot cover worst-case output; (2) firing Turn 1 `59ms` after Turn 0 triggers `in_flight_budget_exhausted` (`Retry-After: "120"`) before Turn 0's reservation settles. | Local traces: `evidence/probe-v3/pi.txt` (`402 payment_required`, requested `64000` tokens vs. `7688` affordable) and `evidence/probe-v4/pi.txt` (`402 in_flight_budget_exhausted`, `Retry-After: 120`, `59ms` inter-turn gap in `evidence/probe-v4/routing-traces.jsonl`). |

---

## 2. Committed Local Artifact Index

- **`src/routed_pi_adapter.py`** & **`src/probe_plugin.ts`**: Harbor adapter (`RoutedPi`) and minimal Pi `1.8.0` probe extension used to verify hook execution and mid-run `pi.setModel()` switches.
- **`evidence/probe-v1/`**: Harbor run (`google/gemini-2.5-flash-lite` on `BerriAI__litellm-14715`) demonstrating Turn-0 Q&A bailout, `turn_end` continuation boundary error, and `thinking_level_changed: "off"` clamping.
- **`evidence/probe-v2/`**: Harbor run (`openai/gpt-4o-mini` on `BerriAI__litellm-14715`) confirming Turn-0 Q&A bailout across a second cheap model family and `google/gemini-2.5-flash` OpenRouter registry miss.
- **`evidence/probe-v3/`**: Isolated 2-turn Docker run (`openai/gpt-4o-mini` -> `anthropic/claude-haiku-4.5`) proving Turn-1 `payloadModel` switch and capturing OpenRouter `402 payment_required` (`max_tokens: 64000`).
- **`evidence/probe-v4/`**: Isolated 2-turn Docker run (`openai/gpt-4o-mini` -> `google/gemini-2.5-flash-lite`) confirming Turn-1 `payloadModel` switch and capturing OpenRouter `402 in_flight_budget_exhausted` (`Retry-After: 120`).
- **`traces/smoke_decisions.jsonl`** & **`traces/smoke_receipt.json`**: Heuristic baseline smoke run (`$0.001329` actual vs. `$0.030828` pinned frontier estimate, `0` tool calls, `0.0` reward).
- **`traces/llm_advisor_decisions.jsonl`** & **`traces/llm_advisor_receipt.json`**: LLM-advisor run (`$0.002228` actual vs. `$0.046680` pinned frontier estimate) capturing the Turn-2 cache-read expectation miss (`cache_read_tokens: 0`).
