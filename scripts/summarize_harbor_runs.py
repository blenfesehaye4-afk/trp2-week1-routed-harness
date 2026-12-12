"""Summarize held-out Harbor results directly from sanitized runs/ and traces/."""

from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import statistics
from typing import Any

HELD_OUT_TASKS = [
    "copier-org__copier-2646",
    "nesquena__hermes-webui-330_interface",
    "pyinfra-dev__pyinfra-1679_interface",
    "olofk__fusesoc-776_interface",
    "sigma67__ytmusicapi-909_interface",
]


def load_policy(repo_root: Path) -> dict[str, Any]:
    policy_path = repo_root / "policy.json"
    if not policy_path.exists():
        return {}
    return json.loads(policy_path.read_text(encoding="utf-8-sig"))


def match_held_out_slug(result: dict[str, Any]) -> str | None:
    task_name = str(result.get("task_name") or "")
    trial_name = str(result.get("trial_name") or "")
    task_path = str((result.get("task_id") or {}).get("path") or "")
    cfg_path = str(((result.get("config") or {}).get("task") or {}).get("path") or "")
    haystack = " ".join((task_name, trial_name, task_path, cfg_path))
    for slug in HELD_OUT_TASKS:
        if slug in haystack:
            return slug
    return None


def resolve_model_cfg(policy: dict[str, Any], model_name: str) -> dict[str, Any] | None:
    models = policy.get("allowed_models", {})
    if model_name in models:
        return models[model_name]
    if model_name:
        normalized = model_name
        for prefix in ("openai/", "harbor-endpoint/", "kilo/", "google/"):
            if normalized.startswith(prefix):
                normalized = normalized[len(prefix):]
        for key, candidate in models.items():
            if candidate.get("model_id") in (model_name, normalized) or key.endswith(f"/{normalized}"):
                return candidate
    return None


def compute_reference_cost_split(
    policy: dict[str, Any],
    model_name: str,
    uncached_in_tok: int,
    cache_read_tok: int,
    out_tok: int,
    cache_write_tok: int = 0,
) -> dict[str, float]:
    cfg = resolve_model_cfg(policy, model_name)
    if not cfg:
        return {"uncached_in": 0.0, "cached_in": 0.0, "output": 0.0, "total": 0.0}
    prices = cfg.get("prices_per_1m_tokens", {})
    in_rate = float(cfg.get("reference_input_per_1m_usd", prices.get("input", 0.0)))
    out_rate = float(cfg.get("reference_output_per_1m_usd", prices.get("output", 0.0)))
    cache_read_rate = float(prices.get("cache_read", 0.0))
    cache_write_rate = float(prices.get("cache_write", in_rate))

    uncached_usd = (uncached_in_tok / 1_000_000.0) * in_rate + (
        cache_write_tok / 1_000_000.0
    ) * cache_write_rate
    cached_usd = (cache_read_tok / 1_000_000.0) * cache_read_rate
    output_usd = (out_tok / 1_000_000.0) * out_rate
    return {
        "uncached_in": uncached_usd,
        "cached_in": cached_usd,
        "output": output_usd,
        "total": uncached_usd + cached_usd + output_usd,
    }


def compute_reference_cost(
    policy: dict[str, Any],
    model_name: str,
    in_tok: int,
    cache_tok: int,
    out_tok: int,
) -> float:
    """Compute reference USD assuming in_tok is uncached input tokens."""
    return compute_reference_cost_split(policy, model_name, in_tok, cache_tok, out_tok)["total"]


def parse_wall_clock_seconds(result: dict[str, Any]) -> float | None:
    started = result.get("started_at")
    finished = result.get("finished_at")
    if not started or not finished:
        return None
    try:
        t0 = datetime.fromisoformat(str(started).replace("Z", "+00:00"))
        t1 = datetime.fromisoformat(str(finished).replace("Z", "+00:00"))
        delta = (t1 - t0).total_seconds()
        return delta if delta >= 0 else None
    except Exception:
        return None


def read_trace_metrics(trace_path: Path) -> dict[str, Any]:
    latencies: list[float] = []
    switches = 0
    uncached_in = 0
    cache_read = 0
    cache_write = 0
    out_tok = 0
    calls = 0

    if not trace_path.exists():
        return {
            "latencies": latencies,
            "switches": 0,
            "calls": 0,
            "split_ref": None,
        }

    for line in trace_path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except Exception:
            continue
        calls += 1
        if rec.get("switched") is True:
            switches += 1
        usage = rec.get("reported_usage") or {}
        lat = float(usage.get("latency_ms") or 0)
        if lat > 0:
            latencies.append(lat)
        uncached_in += int(usage.get("input_tokens") or 0)
        cache_read += int(usage.get("cache_read_tokens") or 0)
        cache_write += int(usage.get("cache_write_tokens") or 0)
        out_tok += int(usage.get("output_tokens") or 0)

    return {
        "latencies": latencies,
        "switches": switches,
        "calls": calls,
        "tokens": {
            "uncached_in": uncached_in,
            "cache_read": cache_read,
            "cache_write": cache_write,
            "output": out_tok,
        },
    }


def extract_run_metrics(
    config_name: str,
    task_slug: str,
    task_dir: Path,
    traces_dir: Path,
    policy: dict[str, Any],
) -> dict[str, Any] | None:
    result_path = task_dir / "result.json"
    if not result_path.exists():
        return None
    result = json.loads(result_path.read_text(encoding="utf-8-sig"))

    agent_cfg = (result.get("config") or {}).get("agent") or {}
    model_name = str(agent_cfg.get("model_name") or "")
    agent_res = result.get("agent_result") or {}
    raw_in_tok = int(agent_res.get("n_input_tokens") or 0)
    raw_cache_tok = int(agent_res.get("n_cache_tokens") or 0)
    raw_out_tok = int(agent_res.get("n_output_tokens") or 0)
    reported_cost = agent_res.get("cost_usd")

    verifier_res = result.get("verifier_result") or {}
    rewards = verifier_res.get("rewards") or {}
    reward_val = float(rewards.get("reward", 0.0) or 0.0)
    exc = result.get("exception_info")
    exc_type = (
        str(exc.get("exception_type") or exc.get("type") or "Exception")
        if isinstance(exc, dict)
        else (str(exc) if exc else None)
    )

    trace_path = traces_dir / f"{task_slug}.jsonl" if config_name == "best" else task_dir / "decisions.jsonl"
    trace_info = read_trace_metrics(trace_path)
    receipt_path = task_dir / "receipt.json"
    receipt = (
        json.loads(receipt_path.read_text(encoding="utf-8-sig"))
        if receipt_path.exists()
        else None
    )

    uncached_in = max(0, raw_in_tok - raw_cache_tok)
    cache_read = raw_cache_tok
    cache_write = 0
    out_tok = raw_out_tok

    ref_split = {"uncached_in": 0.0, "cached_in": 0.0, "output": 0.0, "total": 0.0}
    actual_cost = 0.0 if policy.get("actual_billing_mode") == "free_tier_zero_usd" else float(reported_cost or 0.0)
    switch_count = trace_info["switches"]

    if receipt:
        tokens = receipt.get("tokens") or {}
        uncached_in = int(tokens.get("uncached_input") or uncached_in)
        cache_read = int(tokens.get("cache_read") or cache_read)
        cache_write = int(tokens.get("cache_write") or 0)
        out_tok = int(tokens.get("output") or out_tok)
        actual_cost = float(receipt.get("actual_cost_usd") or 0.0)
        if receipt.get("switch_count") is not None:
            switch_count = int(receipt["switch_count"])

    # Compute accurate split reference cost from trace if available, else per-model result.json
    if trace_path.exists() and trace_info["calls"] > 0:
        for line in trace_path.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue
            usage = rec.get("reported_usage") or {}
            m_name = str(rec.get("selected_model") or rec.get("model") or model_name)
            part = compute_reference_cost_split(
                policy,
                m_name,
                int(usage.get("input_tokens") or 0),
                int(usage.get("cache_read_tokens") or 0),
                int(usage.get("output_tokens") or 0),
                int(usage.get("cache_write_tokens") or 0),
            )
            for k in ref_split:
                ref_split[k] += part[k]
    elif isinstance(agent_res.get("model_usage"), dict) and agent_res["model_usage"]:
        for m_name, m_usage in agent_res["model_usage"].items():
            m_in = int(m_usage.get("n_input_tokens") or 0)
            m_cache = int(m_usage.get("n_cache_tokens") or 0)
            m_out = int(m_usage.get("n_output_tokens") or 0)
            part = compute_reference_cost_split(
                policy, m_name, max(0, m_in - m_cache), m_cache, m_out
            )
            for k in ref_split:
                ref_split[k] += part[k]
    else:
        ref_split = compute_reference_cost_split(
            policy, model_name, uncached_in, cache_read, out_tok, cache_write
        )

    total_prompt = uncached_in + cache_read + cache_write
    cache_hit_pct = (cache_read / total_prompt * 100.0) if total_prompt > 0 else 0.0
    wall_sec = parse_wall_clock_seconds(result)

    return {
        "config": config_name,
        "task_slug": task_slug,
        "reward": reward_val,
        "passed": reward_val >= 1.0 and exc_type is None,
        "uncached_in_tokens": uncached_in,
        "cache_read_tokens": cache_read,
        "cache_write_tokens": cache_write,
        "out_tokens": out_tok,
        "cache_hit_pct": cache_hit_pct,
        "actual_cost_usd": actual_cost,
        "ref_uncached_usd": ref_split["uncached_in"],
        "ref_cached_usd": ref_split["cached_in"],
        "ref_output_usd": ref_split["output"],
        "ref_total_usd": ref_split["total"],
        "latencies_ms": (
            trace_info["latencies"]
            if trace_info["latencies"]
            else (
                [float(x) for x in json.loads((task_dir / "latencies.json").read_text(encoding="utf-8-sig")).get("latencies_ms", []) if float(x) > 0]
                if (task_dir / "latencies.json").exists()
                else []
            )
        ),
        "wall_clock_sec": wall_sec,
        "switch_count": switch_count,
        "exception": exc_type,
    }


def summarize_runs(
    runs_dir: Path, traces_dir: Path, policy: dict[str, Any]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    rows: list[dict[str, Any]] = []
    if runs_dir.exists():
        for cfg_dir in sorted(d for d in runs_dir.iterdir() if d.is_dir()):
            cfg_name = cfg_dir.name
            for task_dir in sorted(d for d in cfg_dir.iterdir() if d.is_dir()):
                if task_dir.name not in HELD_OUT_TASKS:
                    continue
                row = extract_run_metrics(cfg_name, task_dir.name, task_dir, traces_dir, policy)
                if row:
                    rows.append(row)

    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(row["config"], []).append(row)

    summary_rows: list[dict[str, Any]] = []
    for cfg_name in sorted(grouped.keys()):
        cfg_rows = grouped[cfg_name]
        n_run = len(cfg_rows)
        n_pass = sum(1 for r in cfg_rows if r["passed"])
        actual_sum = sum(r["actual_cost_usd"] for r in cfg_rows)
        ref_uncached = sum(r["ref_uncached_usd"] for r in cfg_rows)
        ref_cached = sum(r["ref_cached_usd"] for r in cfg_rows)
        ref_out = sum(r["ref_output_usd"] for r in cfg_rows)
        ref_total = sum(r["ref_total_usd"] for r in cfg_rows)

        tot_uncached = sum(r["uncached_in_tokens"] for r in cfg_rows)
        tot_cache = sum(r["cache_read_tokens"] for r in cfg_rows)
        tot_write = sum(r["cache_write_tokens"] for r in cfg_rows)
        prompt_sum = tot_uncached + tot_cache + tot_write
        cache_hit_pct = (tot_cache / prompt_sum * 100.0) if prompt_sum > 0 else 0.0

        all_latencies = [ms for r in cfg_rows for ms in r["latencies_ms"]]
        med_lat = f"{statistics.median(all_latencies):.0f} ms" if all_latencies else "N/A"
        wall_vals = [r["wall_clock_sec"] for r in cfg_rows if r["wall_clock_sec"] is not None]
        mean_wall = f"{(sum(wall_vals) / len(wall_vals)):.1f}s" if wall_vals else "N/A"
        switches = sum(r["switch_count"] for r in cfg_rows)

        pass_denom = n_pass if n_pass > 0 else None
        summary_rows.append(
            {
                "config": cfg_name,
                "passed_total": f"{n_pass}/{len(HELD_OUT_TASKS)} ({n_run} run)",
                "resolved_pct": f"{(n_pass / n_run * 100.0):.1f}%" if n_run else "0.0%",
                "actual_spend": f"${actual_sum:.4f}",
                "ref_total": f"${ref_total:.6f}",
                "ref_uncached_per_pass": f"${(ref_uncached / pass_denom):.6f}" if pass_denom else "N/A",
                "ref_cached_per_pass": f"${(ref_cached / pass_denom):.6f}" if pass_denom else "N/A",
                "ref_out_per_pass": f"${(ref_out / pass_denom):.6f}" if pass_denom else "N/A",
                "ref_total_per_pass": f"${(ref_total / pass_denom):.6f}" if pass_denom else "N/A",
                "cache_hit_pct": f"{cache_hit_pct:.2f}%",
                "median_latency": med_lat,
                "wall_clock_avg": mean_wall,
                "switches": switches,
            }
        )

    return summary_rows, rows


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Compute Week 1 Final RESULTS.md metrics directly from runs/ and traces/."
    )
    parser.add_argument("--runs-dir", type=Path, default=Path("runs"))
    parser.add_argument("--traces-dir", type=Path, default=Path("traces"))
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parent.parent
    policy = load_policy(repo_root)
    summary_rows, task_rows = summarize_runs(args.runs_dir, args.traces_dir, policy)

    lines: list[str] = ["## Held-Out 5-Task Summary (from `runs/` & `traces/`)\n"]
    if not summary_rows:
        lines.append(
            "No exported held-out runs found in `runs/` yet (0/5 completed for `baseline-a`, `baseline-b`, `best`)."
        )
    else:
        lines.append(
            "| Config | Passed | Resolved | Actual ($) | Ref Total ($) | Ref Uncached/Pass | Ref Cached/Pass | Ref Out/Pass | Ref Cost/Pass | Cache Hit | Median Latency/Call | Avg Wall Clock | Switches |"
        )
        lines.append(
            "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |"
        )
        for s in summary_rows:
            lines.append(
                f"| {s['config']} | {s['passed_total']} | {s['resolved_pct']} | {s['actual_spend']} | "
                f"{s['ref_total']} | {s['ref_uncached_per_pass']} | {s['ref_cached_per_pass']} | "
                f"{s['ref_out_per_pass']} | {s['ref_total_per_pass']} | {s['cache_hit_pct']} | "
                f"{s['median_latency']} | {s['wall_clock_avg']} | {s['switches']} |"
            )

        lines.append("\n### Per-Task Breakdown (`runs/`)\n")
        lines.append(
            "| Config | Task | Reward | Uncached / Cache / Out | Cache Hit | Actual ($) | Ref Cost ($) | Median Call Lat | Wall Clock | Switches |"
        )
        lines.append(
            "| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |"
        )
        for r in task_rows:
            tok_s = f"{r['uncached_in_tokens']} / {r['cache_read_tokens']} / {r['out_tokens']}"
            lat_s = f"{statistics.median(r['latencies_ms']):.0f}ms" if r["latencies_ms"] else "N/A"
            wall_s = f"{r['wall_clock_sec']:.1f}s" if r["wall_clock_sec"] is not None else "N/A"
            lines.append(
                f"| {r['config']} | `{r['task_slug']}` | {r['reward']:.1f} | {tok_s} | "
                f"{r['cache_hit_pct']:.2f}% | ${r['actual_cost_usd']:.4f} | ${r['ref_total_usd']:.6f} | "
                f"{lat_s} | {wall_s} | {r['switch_count']} |"
            )

    report = "\n".join(lines)
    print(report)
    if args.output is not None:
        args.output.write_text(report + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
