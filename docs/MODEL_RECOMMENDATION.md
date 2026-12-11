# Model Recommendation (Week 1 Final)

**Date:** 2026-12-11  
**Branch:** `week1-final`  
**Policy:** [policy.json](../policy.json) (`policy_version: "1.1.0"`, `actual_billing_mode: "free_tier_zero_usd"`)

---

## 1. Recommended Two-Provider `$0` Pair

We route across **two distinct providers**—OpenRouter (`openrouter`) for routine exploration/tool turns and Google AI Studio direct (`google`, Gemini Developer API) for escalated debugging, edit recovery, and long-context turns—both operating at **`$0` actual spend**:

| Role | Model ID | Provider | Context Window | Billing Mode | Ref Input / 1M (`2026-12-11`) | Ref Output / 1M (`2026-12-11`) | Spread vs Model B |
| :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: |
| **Model B (Lower / Default)** | `openrouter/nvidia/nemotron-3.5-super-vl:free` | `openrouter` | `1,000,000` | `free_tier_zero_usd` (`$0`) | `$0.15` | `$0.47` | `1.00x` |
| **Model A (Higher / Escalation)** | `gemini/gemini-3.8-flash` | `google` | `1,048,576` | `free_tier_zero_usd` (`$0`) | **`$0.75`** | **`$3.75`** | **`5.00x` in / `7.98x` out** (`>= 3x`) |

- **Two distinct providers:** OpenRouter routes via `https://openrouter.ai/api/v1` (`OPENROUTER_API_KEY` / `OPENROUTER_API_KEYS`), whereas Google AI Studio routes directly to `generativelanguage.googleapis.com` (`GEMINI_API_KEY` / `GEMINI_API_KEYS`), isolating provider outages, gateway `402`/`413`/`429` limits, and daily caps.
- **Verified `>= 3x` published reference spread (`price_checked_date: "2026-12-11"`):** Both input (`$0.75 / $0.15 = 5.00x`) and output (`$3.75 / $0.47 = 7.98x`) meet the `>= 3x` spread requirement using OpenRouter's published paid price for `nvidia/nemotron-3.5-super-vl` (`$0.15`/`$0.47`) and Google AI Studio's published price for `gemini-3.8-flash` (`$0.75`/`$3.75` introductory rate in `@earendil-works/pi-ai@1.8.0` `google.json`).

---

## 2. Empirical Evidence From Repo Runs

### Live Smoke Run (`jobs\week1-final-smoke\2026-12-11__18-08-10`, `swe-rebench/copier-org__copier-2646`)
Captured in [result.json](../jobs/week1-final-smoke/2026-12-11__18-08-10/dd5a7d3a1c330c52a906bc1e7567bf0e__gXnrtHJ/result.json), [decisions.jsonl](../jobs/week1-final-smoke/2026-12-11__18-08-10/dd5a7d3a1c330c52a906bc1e7567bf0e__gXnrtHJ/agent/router_traces/decisions.jsonl), [receipt.json](../jobs/week1-final-smoke/2026-12-11__18-08-10/dd5a7d3a1c330c52a906bc1e7567bf0e__gXnrtHJ/agent/router_traces/receipt.json), and [test-stdout.txt](../jobs/week1-final-smoke/2026-12-11__18-08-10/dd5a7d3a1c330c52a906bc1e7567bf0e__gXnrtHJ/verifier/test-stdout.txt):

- **Opening request & tool execution:** Turn 1 succeeded on OpenRouter (`2,022` uncached input, `125` output, `4,976 ms`). Across `44` successful OpenRouter turns, the agent executed **`44` tool calls** (`20` `bash`, `17` `read`, `7` `edit` with **`5` successful file edits** to `/testbed/copier/_vcs.py` and `/testbed/copier/_template.py`, and `6` tool errors).
- **Tokens, cache & cost accounting:** `947,522` total input tokens (`145,250` uncached + `802,272` cache_read = **`84.67%` cache hit rate**), `12,103` output tokens, **`$0` actual spend** (`actual_cost_usd: 0`), and **`$0.138325` published reference spend** (vs `$0.402876` estimated pinned Baseline A reference cost).
- **Why `gemini-2.5-pro` was replaced by `gemini-3.8-flash`:** On Turns `27`, `46`, `50`, and `51`, our router cleanly pre-staged and switched Pi's HTTP transport to Google AI Studio, where Google returned **`404 NOT_FOUND`**: `"This model models/gemini-2.5-pro is no longer available to new users. Please update your code to use models/gemini-3.8-flash..."` (and `gemini-3.1-pro-preview` carries `0` free-tier quota / `429`). Switching Model A to `gemini/gemini-3.8-flash` and Model B to `openrouter/nvidia/nemotron-3.5-super-vl:free` restores an active free-tier `5.00x / 7.98x` pair.
- **Oracle baseline verification:** `swe-rebench/copier-org__copier-2646` passed oracle (`reward = 1.0`, `0` exceptions, `2m 13s`) in [oracle-copier-retry](../jobs/oracle-copier-retry/2026-12-11__16-39-24/dd5a7d3a1c330c52a906bc1e7567bf0e__q5aNn2p/result.json).
- **Earlier probes (`traces/`, `evidence/`):** Established Turn-0 zero-tool bailouts (`probe-v1`, `probe-v2`, `smoke_decisions.jsonl`), Turn-2 implicit cache misses (`llm_advisor_decisions.jsonl`), and OpenRouter HTTP `402` pre-auth limits (`probe-v3`, `probe-v4`).

---

## 3. Observed Rate Limits & Quota Pacing

| Provider / Tier | Observed / Documented Caps | Source | Harness Mitigation |
| :--- | :--- | :--- | :--- |
| **OpenRouter (`:free`)** | `50` requests/day, `20` RPM (`X-RateLimit-Limit: 50`, `X-RateLimit-Remaining: 0` observed on Turns `47–49`) | `18-08-10` `pi.txt` headers | `soft_max_requests_per_task_openrouter: 10`, immediate `429` daily-limit short-circuit, `OPENROUTER_API_KEYS` rotation |
| **Google AI Studio (`gemini-3.8-flash`)** | `5` RPM, `20` RPD, `250,000` TPM (per Google Cloud project) | Google AI Studio rate-limit docs | `google_min_request_interval_ms: 12500` (`4.8` RPM), `soft_max_requests_per_task_google: 4`, `GEMINI_API_KEYS` rotation |

---

## 4. Held-Out 5-Task Results

> **[PENDING 5-TASK ROUTED RUN]**  
> Populate this table from `.venv\Scripts\python.exe scripts\summarize_harbor_runs.py` once `-Phase oracle` (remaining 4 tasks) and `-Phase routed` (`gemini/gemini-3.8-flash` + `openrouter/nvidia/nemotron-3.5-super-vl:free`) complete on the 5 official held-out tasks:
> `copier-org__copier-2646`, `nesquena__hermes-webui-330_interface`, `pyinfra-dev__pyinfra-1679_interface`, `olofk__fusesoc-776_interface`, `sigma67__ytmusicapi-909_interface`.

| Configuration | Tasks | Passed | Resolved Rate | Actual Spend | Reference Spend | Ref Cost / Passed Task |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| Oracle (`copier-org__copier-2646` verified; 4 pending) | `1/5` | `1` | `100.0%` *(1/1)* | `$0.0000` | `$0.000000` | `$0.000000` |
| Routed (`heuristic-v1`: `nemotron-3.5-super-vl:free` ↔ `gemini-3.8-flash`) | `[PENDING]` | `[PENDING]` | `[PENDING]` | `$0.0000` | `[PENDING]` | `[PENDING]` |
| Routed (`llm-advisor-v1`, optional) | `[PENDING]` | `[PENDING]` | `[PENDING]` | `$0.0000` | `[PENDING]` | `[PENDING]` |
