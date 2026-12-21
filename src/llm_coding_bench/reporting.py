"""Render saved benchmark results or a synthetic Markdown preview offline."""

import glob
import json
import re
import sys
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path

from .results import performance_totals, report, score_details, score_groups, write_text

_PREVIEW_NOTICE = "> **PREVIEW ONLY** - Synthetic data, not a benchmark result."


def _slug(value, maximum):
    value = re.sub(r"[^A-Za-z0-9._-]+", "-", value).strip(".-_")
    if not value:
        value = "unnamed"
    return value[:maximum]


def result_stem(model, mode, label, started_at, reasoning, dataset_version):
    pieces = [_slug(model, 48), _slug(mode, 80)]
    if reasoning:
        pieces.append(_slug(reasoning, 16))
    if label:
        pieces.append(_slug(label, 32))
    pieces.append("v" + _slug(dataset_version, 32))
    pieces.append(started_at.strftime("%Y%m%d_%H%M%S"))
    return "_".join(pieces)


def _report_path(source, result):
    version = result.get("dataset", {}).get("version")
    if "agent" in result or not version:
        return source.with_suffix(".md")
    # Preserve the run's original timestamp and optional same-second collision suffix.
    stamp = re.search(r"_\d{8}_\d{6}(?:_\d+)?$", source.stem)
    if stamp:
        prefix = source.stem[:stamp.start()]
        tag = "_v" + _slug(version, 32)
        if not prefix.endswith(tag):
            prefix += tag
        return source.with_name(prefix + stamp.group() + ".md")
    if result.get("started_at") and result.get("mode") and result.get("model", {}).get("id"):
        started_at = datetime.fromisoformat(result["started_at"])
        reasoning = result.get("request_policy", {}).get("reasoning_effort")
        stem = result_stem(result["model"]["id"], result["mode"], result.get("label"), started_at, reasoning, version)
        return source.with_name(stem + ".md")
    return source.with_suffix(".md")


def _preview():
    tasks = [
        {"id": "demo-go", "kind": "coding", "language": "Go", "category": "bugfix",
         "difficulty": "easy", "status": "Passed", "execution": {"passed": 8, "total": 8}},
        {"id": "demo-c", "kind": "coding", "language": "C", "category": "implementation",
         "difficulty": "hard", "status": "Failed", "reason": "incorrect_output",
         "execution": {"passed": 7, "total": 8}},
        {"id": "demo-review", "kind": "review", "language": "Python", "category": "code_review",
         "difficulty": "medium", "status": "Passed", "tp": 2, "fp": 0, "fn": 0},
        {"id": "demo-tool", "kind": "tool", "language": "JSON", "category": "tool_calling",
         "difficulty": "medium", "status": "Passed",
         "tool_metrics": {"calls": 1, "correct_tool": 1, "correct_arguments": 1, "successful_calls": 1,
                          "invalid_calls": 0, "repeated_calls": 0, "task_completed": True}},
    ]
    for task, tokens in zip(tasks, (1200, 1800, 600, 300), strict=True):
        seconds = tokens / 60
        task["metrics"] = {
            "request_attempts": 1, "request_count": 1, "api_duration_seconds": seconds + 0.5,
            "task_completion_seconds": seconds + 0.5, "first_token_seconds": [0.5], "first_content_seconds": [1.5],
            "max_stream_idle_seconds": [tokens / 10000],
            "prompt_tokens": 500, "completion_tokens": tokens, "reasoning_tokens": 60, "total_tokens": tokens + 500,
            "reasoning_token_ratio": 60 / tokens, "reasoning_requests_observed": 1,
            "reasoning_seconds_observed": 1.0, "reasoning_seconds": 1.0,
            "client_tokens_per_second": 60, "server_tokens_per_second": 62,
        }
        if task["kind"] == "coding":
            task["execution"].update(compile_duration_seconds=0.7, execution_duration_seconds=0.3)
            task["metrics"]["sandbox_duration_seconds"] = 1.0
            task["metrics"]["task_completion_seconds"] += 1.0
    totals = performance_totals(tasks)
    totals["suite_duration_seconds"] = sum(task["metrics"]["task_completion_seconds"] for task in tasks)
    result = {"model": {"id": "demo-model"}, "request_policy": {"reasoning_effort": "high"},
              "label": "Preview", "dataset": {"version": "demo", "sha256": "synthetic"},
              "mode": "preview", "started_at": "2026-01-01T12:00:00+00:00", "status": "Complete",
              "environment": {"docker": {"toolchains": {"c": "gcc 14", "go": "go1.24", "python": "Python 3.13"}}},
              "tasks": tasks, "scores": score_groups(tasks), "details": score_details(tasks), "performance": totals}
    return _PREVIEW_NOTICE + "\n\n" + report(result)


def _render_saved(source):
    if source.suffix.lower() != ".json" or not source.is_file():
        raise ValueError("expected a JSON file")
    with source.open(encoding="utf-8-sig") as handle:
        result = json.load(handle)
    if not isinstance(result, dict) or not isinstance(result.get("tasks"), list) or not result.get("scores"):
        raise ValueError("not a benchmark result")
    return _report_path(source, result), report(result)


def _save_report(source, target, markdown):
    old_report = source.with_suffix(".md")
    if target == old_report:
        write_text(target, markdown)
        return source

    if source.is_symlink():
        raise ValueError("cannot rename a symlinked JSON result")
    renamed = target.with_suffix(".json")
    # Reserve both names without replacing another run. Keep the original pair
    # until the new report is durable, and never reserialize the saved JSON.
    with ExitStack() as rollback:
        renamed.hardlink_to(source)
        rollback.callback(renamed.unlink, missing_ok=True)
        target.touch(mode=0o600, exist_ok=False)
        rollback.callback(target.unlink, missing_ok=True)
        write_text(target, markdown)
        source.unlink()
        rollback.pop_all()
    old_report.unlink(missing_ok=True)
    return renamed


def render_reports(patterns):
    """Render each matched JSON once; one bad file does not block the rest."""
    if not patterns:
        target = Path("results/preview.md")
        if target.exists():
            with target.open(encoding="utf-8") as handle:
                first_line = handle.readline().rstrip()
                if first_line != _PREVIEW_NOTICE:
                    raise ValueError(f"Refusing to overwrite a non-preview report: {target}")
        write_text(target, _preview())
        print(f"Preview: {target}")
        return 0

    seen = set()
    status = 0
    for pattern in patterns:
        matches = [pattern]
        if glob.has_magic(pattern) and not Path(pattern).is_file():
            matches = sorted(glob.glob(pattern))
        if not matches:
            print(f"Error: no files matched {pattern}", file=sys.stderr)
            status = 2
        for name in matches:
            source = Path(name)
            if source in seen:
                continue
            seen.add(source)
            try:
                target, markdown = _render_saved(source)
                saved = _save_report(source, target, markdown)
                seen.add(saved)
                if saved != source:
                    print(f"Renamed: {source} -> {saved}", flush=True)
            except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError) as exc:
                print(f"Error: {source}: {exc}", file=sys.stderr)
                status = 2
                continue
            print(f"Report: {target}", flush=True)
    return status
