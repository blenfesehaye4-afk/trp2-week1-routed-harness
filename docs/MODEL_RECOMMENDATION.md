# Model Recommendation (Week 1 Final)

**Date:** 2026-12-11  
**Branch:** `week1-final`  
**Policy:** [policy.json](../policy.json) (`policy_version: "1.3.0"`, `actual_billing_mode: "free_tier_zero_usd"`)

---

## 1. Recommended Two-Provider `$0` Pair

We route across **two distinct providers**—**Kilo AI Gateway (`kilo`, `https://api.kilo.ai/api/gateway`)** public unauthenticated `:free` pool (`200` req/hr per IP, zero key required) for routine exploration/tool turns and **Google AI Studio direct (`google`, Gemini Developer API)** for escalated debugging, edit recovery, and long-context turns—both operating at **`$0` actual spend**, with OpenRouter `:free` kept only as an optional backup:

| Role | Model ID | Provider | Context Window | Billing Mode | Ref Input / 1M (`2026-12-11`) | Ref Output / 1M (`2026-12-11`) | Spread vs Model B |
| :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: |
| **Model B (Lower / Primary)** | `kilo/nvidia/nemotron-3.5-lightning:free` | `kilo` | `1,000,000` | `free_tier_zero_usd` (`$0`) | `$0.02` | `$0.096` | `1.00x` |
| **Backup B (Optional)** | `openrouter/nvidia/nemotron-3.5-super-vl:free` | `openrouter` | `1,000,000` | `free_tier_zero_usd` (`$0`) | `$0.15` | `$0.47` | — |
| **Model A (Higher / Escalation)** | `gemini/gemini-3.8-flash` | `google` | `1,048,576` | `free_tier_zero_usd` (`$0`) | **`$0.75`** | **`$3.75`** | **`37.50x` in / `39.06x` out** (`>= 3x`) *(vs Backup B: `5.00x` / `7.98x`)* |

- **Two distinct providers:** Kilo AI Gateway serves OpenAI-compatible completions at `https://api.kilo.ai/api/gateway` (no key needed when omitting `Authorization`), whereas Google AI Studio routes directly to `generativelanguage.googleapis.com` (`GEMINI_API_KEY` / `GEMINI_API_KEYS`), isolating provider outages, gateway limits, and daily caps.
- **Verified live catalog, probe & `>= 3x` published reference spread (`price_checked_date: "2026-12-11"`):** Live query of `https://api.kilo.ai/api/gateway/models` (`463` models, `7` `:free`) and live 1-token + tool-calling POST probes confirmed `nvidia/nemotron-3.5-lightning:free` responds with HTTP `200` (`875 ms` unauth ping, valid `get_weather` tool call, `cost: 0`, `1,000,000` ctx, `65,536` max output) while Kilo's paid serverless counterpart `nvidia/nemotron-3.5-lightning` publishes `$0.02` in / `$0.096` out (`input_cache_read: $0.01`). Against `gemini-3.8-flash` (`$0.75`/`$3.75`), input spread is **`37.50x`** and output spread is **`39.06x`**.

---

## 2. Empirical Evidence From Repo Runs

### Live Smoke Run (`jobs\week1-final-smoke\2026-12-11__18-08-10`, `swe-rebench/copier-org__copier-2646`)
Captured in [result.json](../jobs/week1-final-smoke/2026-12-11__18-08-10/dd5a7d3a1c330c52a906bc1e7567bf0e__gXnrtHJ/result.json), [decisions.jsonl](../jobs/week1-final-smoke/2026-12-11__18-08-10/dd5a7d3a1c330c52a906bc1e7567bf0e__gXnrtHJ/agent/router_traces/decisions.jsonl), and [receipt.json](../jobs/week1-final-smoke/2026-12-11__18-08-10/dd5a7d3a1c330c52a906bc1e7567bf0e__gXnrtHJ/agent/router_traces/receipt.json):

- **Execution & tool calls:** Across `44` successful turns, the agent completed **`44` tool calls** (`20 bash`, `17 read`, `7 edit` with **`5` real file edits**), achieving `947,522` total input (`145,250` uncached + `802,272` cache_read = **`84.67%` cache hit rate**), `12,103` output, **`$0` actual spend**, and **`$0.138325` published reference spend**.
- **Empirical findings driving our final `$0` pair:**
  1. Google returned **`404 NOT_FOUND`** on deprecated `gemini-2.5-pro` (directing callers to `gemini-3.8-flash`), so Model A moved to live-verified `gemini/gemini-3.8-flash`.
  2. OpenRouter `:free` capped at **`50` requests/day** (`X-RateLimit-Remaining: 0`), motivating Kilo AI Gateway's public `:free` pool (`200` req/hr per IP, unauthenticated, live-verified `nvidia/nemotron-3.5-lightning:free` at `$0.02/$0.096` ref = `37.50x`/`39.06x` below Model A).
- **Oracle baseline verification:** `copier-org__copier-2646` and `nesquena__hermes-webui-330_interface` passed oracle (`reward = 1.0`, `0` exceptions).

---

## 3. Observed Rate Limits & Quota Pacing

| Provider / Tier | Observed / Documented Caps | Harness Mitigation |
| :--- | :--- | :--- |
| **Kilo AI Gateway (`nvidia/nemotron-3.5-lightning:free`)** | **`200` req/hr per IP** unauthenticated; rejects `Bearer public` with `401 INVALID_TOKEN` | `authHeader: false` + `before_provider_headers` clears `Authorization: null` unless real `KILO_API_KEY` set; `soft_max_requests_per_task_kilo: 35` |
| **Google AI Studio (`gemini-3.8-flash`)** | **`5` RPM**, **`20` RPD**, `250,000` TPM (per project) | `google_min_request_interval_ms: 12500` (`4.8` RPM), `soft_max_requests_per_task_google: 4`, `GEMINI_API_KEYS` rotation |
| **OpenRouter (`:free`, optional backup)** | **`50` RPD**, `20` RPM (`X-RateLimit-Remaining: 0` observed) | Selected only if `OPENROUTER_API_KEY(S)` exported |

---

## 4. Held-Out 5-Task Results

> **[PENDING 5-TASK RUNS (`baseline-a`, `baseline-b`, `best`)]**  
> Run `-Phase best`, `-Phase baseline-b`, `-Phase baseline-a`, and `-Phase report` via [scripts/run_week1_final.ps1](../scripts/run_week1_final.ps1) to populate from `runs/` and `traces/` using [scripts/summarize_harbor_runs.py](../scripts/summarize_harbor_runs.py).
