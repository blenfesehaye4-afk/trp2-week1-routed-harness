# Model Recommendation (Week 1 Final)

**Date:** 2026-12-11  
**Branch:** `week1-final`  
**Policy:** [policy.json](../policy.json) (`policy_version: "1.2.0"`, `actual_billing_mode: "free_tier_zero_usd"`)

---

## 1. Recommended Two-Provider `$0` Pair

We route across **two distinct providers**—**Requesty (`requesty`, `https://router.requesty.ai/v1`)** for routine exploration/tool turns (`200` RPD free tier) and **Google AI Studio direct (`google`, Gemini Developer API)** for escalated debugging, edit recovery, and long-context turns—both operating at **`$0` actual spend**, with OpenRouter `:free` kept as an optional backup:

| Role | Model ID | Provider | Context Window | Billing Mode | Ref Input / 1M (`2026-12-11`) | Ref Output / 1M (`2026-12-11`) | Spread vs Model B |
| :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: |
| **Model B (Lower / Primary)** | `requesty/nvidia/nemotron-3.5-lightning-30b-a3b` | `requesty` | `1,048,576` | `free_tier_zero_usd` (`$0`) | `$0.06` | `$0.24` | `1.00x` |
| **Backup B (Optional)** | `openrouter/nvidia/nemotron-3.5-super-vl:free` | `openrouter` | `1,000,000` | `free_tier_zero_usd` (`$0`) | `$0.15` | `$0.47` | — |
| **Model A (Higher / Escalation)** | `gemini/gemini-3.8-flash` | `google` | `1,048,576` | `free_tier_zero_usd` (`$0`) | **`$0.75`** | **`$3.75`** | **`12.50x` in / `15.63x` out** (`>= 3x`) |

- **Two distinct providers:** Requesty routes OpenAI-compatible chat completions via `https://router.requesty.ai/v1` (`REQUESTY_API_KEY` / `REQUESTY_API_KEYS`), whereas Google AI Studio routes directly to `generativelanguage.googleapis.com` (`GEMINI_API_KEY` / `GEMINI_API_KEYS`), isolating provider outages, gateway limits, and daily caps.
- **Verified live catalog & `>= 3x` published reference spread (`price_checked_date: "2026-12-11"`):** Live inspection of `https://router.requesty.ai/v1/models` confirmed `nvidia/nemotron-3.5-lightning-30b-a3b` is `$0/$0` (`1,048,576` ctx, `supports_tool_calling: true`, `supports_reasoning: true`) alongside published paid reference rates for the exact same model on Requesty (`nebius/nemotron-3.5-lightning-30b-a3b`: `$0.06` in / `$0.24` out; `fireworks/nemotron-lightning-3.5-30b-a3b`: `$0.05`/`$0.20`). Against `gemini-3.8-flash` (`$0.75`/`$3.75`), input spread is **`12.50x`** and output spread is **`15.63x`** (even vs OpenRouter backup `$0.15/$0.47`, spreads are `5.00x`/`7.98x`).

---

## 2. Empirical Evidence From Repo Runs

### Live Smoke Run (`jobs\week1-final-smoke\2026-12-11__18-08-10`, `swe-rebench/copier-org__copier-2646`)
Captured in [result.json](../jobs/week1-final-smoke/2026-12-11__18-08-10/dd5a7d3a1c330c52a906bc1e7567bf0e__gXnrtHJ/result.json), [decisions.jsonl](../jobs/week1-final-smoke/2026-12-11__18-08-10/dd5a7d3a1c330c52a906bc1e7567bf0e__gXnrtHJ/agent/router_traces/decisions.jsonl), and [receipt.json](../jobs/week1-final-smoke/2026-12-11__18-08-10/dd5a7d3a1c330c52a906bc1e7567bf0e__gXnrtHJ/agent/router_traces/receipt.json):

- **Execution & tool calls:** Across `44` successful turns, the agent completed **`44` tool calls** (`20 bash`, `17 read`, `7 edit` with **`5` real file edits**), achieving `947,522` total input (`145,250` uncached + `802,272` cache_read = **`84.67%` cache hit rate**), `12,103` output, **`$0` actual spend**, and **`$0.138325` published reference spend**.
- **Two empirical findings driving our final `$0` pair:**
  1. Google returned **`404 NOT_FOUND`** on deprecated `gemini-2.5-pro` (directing callers to `gemini-3.8-flash`), so Model A moved to live-verified `gemini/gemini-3.8-flash`.
  2. OpenRouter `:free` capped at **`50` requests/day** (`X-RateLimit-Remaining: 0` on Turns `47–49`), making 5 full held-out tasks fragile on OpenRouter alone—prompting our upgrade to **Requesty (`200` RPD free tier)** as primary Model B while retaining OpenRouter `:free` as an optional backup.
- **Oracle baseline verification:** `copier-org__copier-2646` and `nesquena__hermes-webui-330_interface` passed oracle (`reward = 1.0`, `0` exceptions).

---

## 3. Observed Rate Limits & Quota Pacing

| Provider / Tier | Observed / Documented Caps | Harness Mitigation |
| :--- | :--- | :--- |
| **Requesty Free (`nvidia/nemotron-3.5-lightning-30b-a3b`)** | **`200` RPD** free tier | `soft_max_requests_per_task_requesty: 30` (`5 * 30 = 150 <= 200`), `REQUESTY_API_KEYS` rotation |
| **Google AI Studio (`gemini-3.8-flash`)** | **`5` RPM**, **`20` RPD**, `250,000` TPM (per project) | `google_min_request_interval_ms: 12500` (`4.8` RPM), `soft_max_requests_per_task_google: 4`, `GEMINI_API_KEYS` rotation |
| **OpenRouter (`:free`, optional backup)** | **`50` RPD**, `20` RPM (`X-RateLimit-Remaining: 0` observed) | Selected only if `OPENROUTER_API_KEY(S)` exported |

---

## 4. Held-Out 5-Task Results

> **[PENDING 5-TASK RUNS (`baseline-a`, `baseline-b`, `best`)]**  
> Run `-Phase best`, `-Phase baseline-b`, `-Phase baseline-a`, and `-Phase report` via [scripts/run_week1_final.ps1](../scripts/run_week1_final.ps1) to populate from `runs/` and `traces/` using [scripts/summarize_harbor_runs.py](../scripts/summarize_harbor_runs.py).
