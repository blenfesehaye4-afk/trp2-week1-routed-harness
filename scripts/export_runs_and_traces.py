"""Export sanitized Harbor trial outputs into runs/ and traces/ for held-out tasks."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

HELD_OUT_TASKS = (
    "copier-org__copier-2646",
    "nesquena__hermes-webui-330_interface",
    "pyinfra-dev__pyinfra-1679_interface",
    "olofk__fusesoc-776_interface",
    "sigma67__ytmusicapi-909_interface",
)

BATCH_TO_CONFIG = {
    "week1-final-best": "best",
    "week1-final-routed": "best",
    "week1-final-baseline-a": "baseline-a",
    "week1-final-baseline-b": "baseline-b",
    "week1-final-oracle": "oracle",
    "oracle-copier-retry": "oracle",
}

_SECRET_PATTERNS = (
    re.compile("sk" + r"-or-[A-Za-z0-9_-]{8,}"),
    re.compile("AI" + r"za[0-9A-Za-z_-]{16,}"),
    re.compile("A" + r"Q\.[A-Za-z0-9_-]{8,}"),
    re.compile("r" + r"q-[A-Za-z0-9_-]{8,}"),
    re.compile(r"(Bearer\s+)[A-Za-z0-9._-]{8,}", re.IGNORECASE),
    re.compile(r"([?&]key=)[A-Za-z0-9._-]{8,}", re.IGNORECASE),
)


def sanitize_text(text: str) -> str:
    cleaned = text
    for pat in _SECRET_PATTERNS:
        if pat.groups >= 1:
            cleaned = pat.sub(r"\1[REDACTED]", cleaned)
        else:
            cleaned = pat.sub("[REDACTED]", cleaned)
    return cleaned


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


def resolve_batch_name(trial_dir: Path, jobs_dir: Path) -> str:
    if trial_dir.parent.parent.resolve() == jobs_dir.resolve():
        return trial_dir.parent.name
    return trial_dir.parent.parent.name


def export_from_jobs(
    jobs_dir: Path,
    runs_dir: Path,
    traces_dir: Path,
    include_smoke: bool = False,
) -> dict[str, int]:
    latest: dict[tuple[str, str], tuple[int, str, Path, dict[str, Any]]] = {}

    if not jobs_dir.exists():
        return {"runs_exported": 0, "traces_exported": 0}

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

        trial_dir = result_file.parent
        batch_name = resolve_batch_name(trial_dir, jobs_dir)
        config_name = BATCH_TO_CONFIG.get(batch_name)
        if config_name is None:
            if include_smoke and batch_name == "week1-final-smoke":
                config_name = "smoke"
            else:
                continue

        # Prefer clean runs (no exception) and newest started_at
        has_no_exc = 1 if data.get("exception_info") is None else 0
        started_at = str(data.get("started_at") or "")
        rank_key = (has_no_exc, started_at)
        key = (config_name, slug)
        prev = latest.get(key)
        if prev is None or rank_key >= (prev[0], prev[1]):
            latest[key] = (has_no_exc, started_at, trial_dir, data)

    runs_exported = 0
    traces_exported = 0
    for (config_name, slug), (_, _, trial_dir, _) in sorted(latest.items()):
        dest_dir = runs_dir / config_name / slug
        dest_dir.mkdir(parents=True, exist_ok=True)

        # Copy sanitized result.json
        res_src = trial_dir / "result.json"
        if res_src.exists():
            sanitized_res = sanitize_text(res_src.read_text(encoding="utf-8-sig"))
            (dest_dir / "result.json").write_text(sanitized_res, encoding="utf-8")

        # Copy sanitized receipt.json if present
        receipt_src = trial_dir / "agent" / "router_traces" / "receipt.json"
        if receipt_src.exists():
            sanitized_rec = sanitize_text(receipt_src.read_text(encoding="utf-8-sig"))
            (dest_dir / "receipt.json").write_text(sanitized_rec, encoding="utf-8")

        # Copy sanitized verifier test output if present
        test_src = trial_dir / "verifier" / "test-stdout.txt"
        if test_src.exists():
            sanitized_test = sanitize_text(
                test_src.read_text(encoding="utf-8-sig", errors="replace")
            )
            (dest_dir / "test_stdout.txt").write_text(sanitized_test, encoding="utf-8")

        runs_exported += 1

        # Copy Best decision traces directly to traces/<task_id>.jsonl
        decisions_src = trial_dir / "agent" / "router_traces" / "decisions.jsonl"
        if config_name == "best" and decisions_src.exists():
            traces_dir.mkdir(parents=True, exist_ok=True)
            sanitized_jsonl = sanitize_text(decisions_src.read_text(encoding="utf-8-sig"))
            (traces_dir / f"{slug}.jsonl").write_text(sanitized_jsonl, encoding="utf-8")
            traces_exported += 1

    return {"runs_exported": runs_exported, "traces_exported": traces_exported}


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Export sanitized Harbor results into runs/ and Best logs into traces/."
    )
    parser.add_argument("--jobs-dir", type=Path, default=Path("jobs"))
    parser.add_argument("--runs-dir", type=Path, default=Path("runs"))
    parser.add_argument("--traces-dir", type=Path, default=Path("traces"))
    parser.add_argument("--include-smoke", action="store_true")
    args = parser.parse_args()

    counts = export_from_jobs(
        args.jobs_dir,
        args.runs_dir,
        args.traces_dir,
        include_smoke=args.include_smoke,
    )
    print(
        f"Exported {counts['runs_exported']} sanitized run(s) to {args.runs_dir}/ "
        f"and {counts['traces_exported']} trace(s) to {args.traces_dir}/."
    )


if __name__ == "__main__":
    main()
