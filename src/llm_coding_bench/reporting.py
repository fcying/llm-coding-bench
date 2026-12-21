"""Render saved benchmark results or a synthetic Markdown preview offline."""

import glob
import json
import sys
from pathlib import Path

from .results import performance_totals, report, score_details, score_groups, write_text

_PREVIEW_NOTICE = "> **PREVIEW ONLY** - Synthetic data, not a benchmark result."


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
    return report(result)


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
                markdown = _render_saved(source)
                target = source.with_suffix(".md")
                write_text(target, markdown)
            except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError) as exc:
                print(f"Error: {source}: {exc}", file=sys.stderr)
                status = 2
                continue
            print(f"Report: {target}", flush=True)
    return status
