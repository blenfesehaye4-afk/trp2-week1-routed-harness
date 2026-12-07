
## 3. Evidence From LLM-Advisor Run (`traces/llm_advisor_decisions.jsonl`)
- **Level 1 + Level 2 routing verified live:** `llm-advisor-v1` routed both main turns (`level: "turn"`) and an autonomous `delegate_subtask` call (`level: "subtask"`, fresh 400-token context).
- **Warm-cache estimate vs. provider reality gap (for `KNOWN_GAPS.md`):**
  - On Turn 2 (`8,470` prefix tokens, `1.473s` after Turn 1), the router estimated `$0.000325` to stay (assuming a `cache_read` discount) vs. `$0.001299` to switch.
  - OpenRouter reported `cache_read_tokens: 0` (`actual_cost_usd: $0.0006974`), showing that OpenRouter/Gemini Flash-Lite does not grant implicit prefix-cache discounts on short prompts without explicit cache breakpoints.
- **Advisor overhead gap (for `KNOWN_GAPS.md`):**
  - `LlmAdvisorEngine` makes a lightweight classification call (`max_tokens: 120`) per decision whose token cost is external to Pi's `message_end` accounting.

## 3. Evidence From LLM-Advisor Run (`traces/llm_advisor_decisions.jsonl`)
- **Level 1 + Level 2 routing verified live:** `llm-advisor-v1` routed both main turns (`level: "turn"`) and an autonomous `delegate_subtask` call (`level: "subtask"`, fresh 400-token context).
- **Warm-cache estimate vs. provider reality gap (for `KNOWN_GAPS.md`):**
  - On Turn 2 (`8,470` prefix tokens, `1.473s` after Turn 1), the router estimated `$0.000325` to stay (assuming a `cache_read` discount) vs. `$0.001299` to switch.
  - OpenRouter reported `cache_read_tokens: 0` (`actual_cost_usd: $0.0006974`), showing that OpenRouter/Gemini Flash-Lite does not grant implicit prefix-cache discounts on short prompts without explicit cache breakpoints.
- **Advisor overhead gap (for `KNOWN_GAPS.md`):**
  - `LlmAdvisorEngine` makes a lightweight classification call (`max_tokens: 120`) per decision whose token cost is external to Pi's `message_end` accounting.
