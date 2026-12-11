"""Summarize Harbor trial results across the 5 official Week 1 held-out tasks."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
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
    haystack = " ".join((task_name, trial_name, task_path))
    for slug in HELD_OUT_TASKS:
        if slug in haystack:
            return slug
    # Handle truncated trial_name or digest-only path by checking config.task.path
    cfg_path = str(((result.get("config") or {}).get("task") or {}).get("path") or "")
    for slug in HELD_OUT_TASKS:
        if slug in cfg_path:
            return slug
    return None


def compute_reference_cost(
    policy: dict[str, Any],
    model_name: str,
    in_tok: int,
    cache_tok: int,
    out_tok: int,
) -> float:
    models = policy.get("allowed_models", {})
    cfg = models.get(model_name)
    if not cfg and model_name:
        # Match by suffix / model_id
        for candidate in models.values():
            if candidate.get("model_id") == model_name:
                cfg = candidate
                break
    if not cfg:
        return 0.0
    prices = cfg.get("prices_per_1m_tokens", {})
    in_rate = float(cfg.get("reference_input_per_1m_usd", prices.get("input", 0.0)))
    out_rate = float(cfg.get("reference_output_per_1m_usd", prices.get("output", 0.0)))
    cache_rate = float(prices.get("cache_read", 0.0))
    return (
        (in_tok / 1_000_000.0) * in_rate
        + (cache_tok / 1_000_000.0) * cache_rate
        + (out_tok / 1_000_000.0) * out_rate
    )


def extract_trial_metrics(
    trial_dir: Path,
    jobs_dir: Path,
    result: dict[str, Any],
    policy: dict[str, Any],
) -> dict[str, Any]:
    agent_cfg = (result.get("config") or {}).get("agent") or {}
    agent_info = result.get("agent_info") or {}
    agent_name = str(agent_cfg.get("name") or agent_info.get("name") or "unknown")
    model_name = str(agent_cfg.get("model_name") or "")

    agent_res = result.get("agent_result") or {}
    in_tok = int(agent_res.get("n_input_tokens") or 0)
    cache_tok = int(agent_res.get("n_cache_tokens") or 0)
    out_tok = int(agent_res.get("n_output_tokens") or 0)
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

    # Prefer router receipt if RoutedPiAgent generated one
    receipt_path = trial_dir / "agent" / "router_traces" / "receipt.json"
    ref_cost = 0.0
    actual_cost = 0.0
    engine_tag = ""
    if receipt_path.exists():
        receipt = json.loads(receipt_path.read_text(encoding="utf-8-sig"))
        engine_tag = str(receipt.get("engine_name") or "")
        actual_cost = float(receipt.get("actual_cost_usd") or 0.0)
        ref_cost = float(receipt.get("reference_cost_usd") or 0.0)
        tokens = receipt.get("tokens") or {}
        if in_tok == 0 and out_tok == 0:
            in_tok = int(tokens.get("uncached_input") or 0)
            cache_tok = int(tokens.get("cache_read") or 0)
            out_tok = int(tokens.get("output") or 0)
    else:
        if policy.get("actual_billing_mode") == "free_tier_zero_usd":
            actual_cost = 0.0
        elif reported_cost is not None:
            actual_cost = float(reported_cost)
        ref_cost = compute_reference_cost(policy, model_name, in_tok, cache_tok, out_tok)

    if trial_dir.parent.parent.resolve() == jobs_dir.resolve():
        batch_label = trial_dir.parent.name
    else:
        batch_label = trial_dir.parent.parent.name
    config_label = batch_label
    if engine_tag:
        config_label = f"{batch_label} ({engine_tag})"
    elif model_name:
        config_label = f"{batch_label} [{model_name}]"

    return {
        "config": config_label,
        "batch": batch_label,
        "agent": agent_name,
        "model": model_name,
        "task_slug": match_held_out_slug(result),
        "reward": reward_val,
        "passed": reward_val >= 1.0 and exc_type is None,
        "in_tokens": in_tok,
        "cache_tokens": cache_tok,
        "out_tokens": out_tok,
        "actual_cost_usd": actual_cost,
        "reference_cost_usd": ref_cost,
        "exception": exc_type,
        "started_at": str(result.get("started_at") or ""),
        "trial_dir": str(trial_dir),
    }


def summarize_jobs(jobs_dir: Path, policy: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    trials: list[dict[str, Any]] = []
    for result_file in sorted(jobs_dir.rglob("result.json")):
        try:
            data = json.loads(result_file.read_text(encoding="utf-8-sig"))
        except Exception:
            continue
        if "trial_name" not in data:
            continue
        slug = match_held_out_slug(data)
        if not slug:
            continue
        trials.append(extract_trial_metrics(result_file.parent, jobs_dir, data, policy))

    # Deduplicate to latest trial per (batch, task_slug)
    latest_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for row in sorted(trials, key=lambda r: r["started_at"]):
        latest_by_key[(row["batch"], row["task_slug"])] = row

    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in latest_by_key.values():
        grouped.setdefault(row["config"], []).append(row)

    summary_rows: list[dict[str, Any]] = []
    for cfg, rows in sorted(grouped.items()):
        n_total = len(rows)
        n_passed = sum(1 for r in rows if r["passed"])
        n_exc = sum(1 for r in rows if r["exception"])
        actual_sum = sum(r["actual_cost_usd"] for r in rows)
        ref_sum = sum(r["reference_cost_usd"] for r in rows)
        resolved_pct = (n_passed / n_total * 100.0) if n_total else 0.0
        ref_per_pass = f"${(ref_sum / n_passed):.6f}" if n_passed > 0 else "N/A"
        summary_rows.append(
            {
                "config": cfg,
                "tasks_run": f"{n_total}/{len(HELD_OUT_TASKS)}",
                "passed": n_passed,
                "resolved_rate": f"{resolved_pct:.1f}%",
                "actual_spend": f"${actual_sum:.4f}",
                "reference_spend": f"${ref_sum:.6f}",
                "ref_cost_per_pass": ref_per_pass,
                "exceptions": n_exc,
            }
        )
    return summary_rows, sorted(latest_by_key.values(), key=lambda r: (r["batch"], r["task_slug"]))


def main() -> None:
    parser = argparse.ArgumentParser(description="Summarize Harbor runs across the 5 Week 1 held-out tasks.")
    parser.add_argument("--jobs-dir", type=Path, default=Path("jobs"), help="Root jobs directory to scan.")
    parser.add_argument("--output", type=Path, default=None, help="Optional Markdown file path to write.")
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parent.parent
    policy = load_policy(repo_root)
    summary_rows, trial_rows = summarize_jobs(args.jobs_dir, policy)

    lines: list[str] = ["## Harbor Held-Out Summary (5 Official Tasks)\n"]
    if not summary_rows:
        lines.append("No completed held-out trial `result.json` files found under `jobs/`.")
    else:
        lines.append("| Configuration | Tasks | Passed | Resolved Rate | Actual Spend | Reference Spend | Ref Cost / Passed Task | Exceptions |")
        lines.append("| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |")
        for row in summary_rows:
            lines.append(
                f"| {row['config']} | {row['tasks_run']} | {row['passed']} | {row['resolved_rate']} | "
                f"{row['actual_spend']} | {row['reference_spend']} | {row['ref_cost_per_pass']} | {row['exceptions']} |"
            )

        lines.append("\n### Per-Task Breakdown (Latest Trial per Batch & Task)\n")
        lines.append("| Batch | Task | Reward | In / Cache / Out Tokens | Actual ($) | Reference ($) | Exception |")
        lines.append("| :--- | :--- | :---: | :---: | :---: | :---: | :--- |")
        for r in trial_rows:
            exc_str = r["exception"] or "none"
            tok_str = f"{r['in_tokens']} / {r['cache_tokens']} / {r['out_tokens']}"
            lines.append(
                f"| {r['batch']} | `{r['task_slug']}` | {r['reward']:.1f} | {tok_str} | "
                f"${r['actual_cost_usd']:.4f} | ${r['reference_cost_usd']:.6f} | {exc_str} |"
            )

    report_text = "\n".join(lines)
    print(report_text)
    if args.output is not None:
        args.output.write_text(report_text + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
