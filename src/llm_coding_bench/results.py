"""Dataset fingerprints, transparent scores, and atomic JSON results."""

import hashlib
import json
import os
import statistics
import tempfile
from contextlib import contextmanager
from pathlib import Path

from .scoring import UNRESOLVED, review_metrics, summarize


def dataset_hash(directory):
    """Hash sorted relative paths and file contents, including grading assets."""
    root = Path(directory)
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*"), key=lambda p: p.relative_to(root).as_posix()):
        if path.is_symlink():
            raise ValueError("dataset cannot contain symbolic links")
        if not path.is_file():
            continue
        name = path.relative_to(root).as_posix().encode("utf-8")
        digest.update(len(name).to_bytes(8, "big"))
        digest.update(name)
        digest.update(path.stat().st_size.to_bytes(8, "big"))
        with path.open("rb") as handle:
            while True:
                chunk = handle.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
    return "sha256:" + digest.hexdigest()


@contextmanager
def _atomic_report(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Atomic replacement requires the temporary file to be on the target filesystem.
    fd, temporary = tempfile.mkstemp(prefix=".report-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            yield handle
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def write_json(path, data):
    """Atomically replace a private result file."""
    with _atomic_report(path) as handle:
        json.dump(data, handle, ensure_ascii=True, indent=2, allow_nan=False)
        handle.write("\n")


def write_text(path, text):
    """Atomically replace a private UTF-8 report."""
    with _atomic_report(path) as handle:
        handle.write(text)


def score_groups(tasks):
    coding = [item for item in tasks if item["kind"] != "tool"]
    tool = [item for item in tasks if item["kind"] == "tool"]
    return {"coding": summarize(coding), "tool_calling": summarize(tool),
            "overall": summarize(tasks)}


def score_details(tasks):
    """Report independent breakdowns and review and tool metrics."""
    breakdowns = {}
    for field in ("language", "category", "difficulty"):
        names = sorted({item[field] for item in tasks if field in item})
        breakdowns[field] = {name: summarize([item for item in tasks if item.get(field) == name])
                             for name in names}
    reviews = [item for item in tasks if item.get("kind") == "review" and "tp" in item]
    review = review_metrics(reviews)
    review["evaluated"] = len(reviews)
    review["total"] = sum(item.get("kind") == "review" for item in tasks)
    tools = [item for item in tasks if item.get("kind") == "tool" and "tool_metrics" in item
             and item["status"] not in UNRESOLVED]
    keys = ("calls", "correct_tool", "correct_arguments", "successful_calls", "invalid_calls", "repeated_calls")
    tool = {key: sum(item["tool_metrics"][key] for item in tools) for key in keys}
    tool["completed_tasks"] = sum(item["tool_metrics"]["task_completed"] for item in tools)
    tool["evaluated"] = len(tools)
    tool["total"] = sum(item.get("kind") == "tool" for item in tasks)
    for name, key in (("selection_rate", "correct_tool"), ("argument_rate", "correct_arguments"),
                      ("call_success_rate", "successful_calls")):
        tool[name] = tool[key] / tool["calls"] if tool["calls"] else None
    return {"breakdowns": breakdowns, "review": review, "tool_calling": tool}


def reasoning_token_ratio(usage):
    """Fraction of generated tokens spent on reasoning, not a mean of task ratios."""
    reasoning = usage.get("reasoning_tokens")
    completion = usage.get("completion_tokens")
    if reasoning is None or not completion or reasoning > completion:
        return None
    return reasoning / completion


def performance_totals(tasks):
    """Sum only available measured usage; missing usage remains unknown."""
    metrics = [item.get("metrics", {}) for item in tasks]
    requested = [item for item in metrics if item.get("request_attempts", 0)]
    totals = {"request_attempts": sum(item.get("request_attempts", 0) or 0 for item in metrics),
              "request_count": sum(item.get("request_count", 0) or 0 for item in metrics),
              "tool_calls": sum(item.get("tool_metrics", {}).get("calls", len(item.get("tool_calls", [])))
                                for item in tasks)}
    totals["reasoning_requests_observed"] = sum(item.get("reasoning_requests_observed", 0) for item in metrics)
    for field in ("api_duration_seconds", "sandbox_duration_seconds", "reasoning_seconds_observed"):
        values = [item.get(field) for item in metrics if item.get(field) is not None]
        totals[field] = sum(values) if values else None
    for field in ("prompt_tokens", "completion_tokens", "reasoning_tokens", "total_tokens", "reasoning_seconds"):
        values = [item.get(field) for item in requested]
        if values and all(value is not None for value in values):
            totals[field] = sum(values)
        else:
            totals[field] = None
    totals["reasoning_token_ratio"] = reasoning_token_ratio(totals)
    for field in ("first_token_seconds", "first_content_seconds"):
        values = [value for item in metrics for value in item.get(field, []) if value is not None]
        totals[field + "_observed"] = len(values)
        if values:
            totals["mean_" + field] = statistics.fmean(values)
        else:
            totals["mean_" + field] = None
    for field in ("client_tokens_per_second", "server_tokens_per_second"):
        values = [item[field] for item in metrics if item.get(field) is not None]
        totals[field + "_observed"] = len(values)
        if values:
            totals["mean_" + field] = statistics.fmean(values)
        else:
            totals["mean_" + field] = None
    for field in ("compile_duration_seconds", "execution_duration_seconds"):
        values = [item.get("execution", {}).get(field) for item in tasks]
        values = [value for value in values if value is not None]
        if values:
            totals[field] = sum(values)
        else:
            totals[field] = None
    return totals


def _cell(value):
    if value is None:
        return "N/A"
    return str(value).replace("|", "\\|").replace("\n", " ").replace("\r", " ")


def _score_text(score):
    percent = score["percent"]
    if percent is None:
        return f"N/A ({score['passed']}/{score['total']}; unresolved {score['unresolved']})"
    return f"{percent:.2f}% ({score['passed']}/{score['total']})"


def _number(value):
    if value is None:
        return "N/A"
    if isinstance(value, float):
        return f"{value:.3f}"
    return str(value)


def _percent(value):
    if value is None:
        return "N/A"
    return f"{value:.2%}"


def report(result):
    """Summarize this run without embedding responses or comparing runs."""
    model = result["model"]
    dataset = result["dataset"]
    filters = result.get("filters", {})
    lines = ["# Benchmark result", "", f"Model: `{_cell(model['id'])}`",
             f"API: `{_cell(model.get('base_url'))}`",
             f"Dataset version: `{_cell(dataset.get('version'))}`",
             f"Dataset hash: `{_cell(dataset['sha256'])}`",
             f"Run mode: `{_cell(result.get('mode'))}`",
             f"Started at: `{_cell(result.get('started_at'))}`",
             f"Status: **{_cell(result.get('status'))}**",
             f"Language filter: `{_cell(filters.get('language'))}`",
             f"Task filter: `{_cell(filters.get('task'))}`"]
    if "agent" in result:
        lines.append(f"Agent: `{_cell(result['agent'])}`")
        lines.append(f"Context mode: `{_cell(result.get('context_mode'))}`")
    effort = result.get("request_policy", {}).get("reasoning_effort")
    if model.get("configured_id") and model["configured_id"] != model["id"]:
        lines.append(f"Configured model ID: `{_cell(model['configured_id'])}`")
    if effort:
        lines.append(f"Requested reasoning effort: `{_cell(effort)}`")
    if result.get("stop_reason"):
        lines.append(f"Stopped: {_cell(result['stop_reason'])}")
    if result.get("label"):
        lines.append(f"Label: `{_cell(result['label'])}`")
    environment = result.get("environment", {})
    lines.extend(["", "## Environment", "", "| Metric | Value |", "| --- | --- |"])
    if "native" in environment:
        runtime = environment["native"]
        lines.append("| Execution | Native (no isolation) |")
        lines.append(f"| Platform | {_cell(runtime['platform'])} |")
    elif environment.get("docker") is not None:
        runtime = environment["docker"]
        lines.append("| Execution | Docker |")
    else:
        runtime = {}
        lines.append("| Execution | N/A |")
    for name, version in sorted(runtime.get("toolchains", {}).items()):
        lines.append(f"| {_cell(name)} | {_cell(version)} |")
    lines.extend(["", "## Scores", "", "| Group | Score |", "| --- | ---: |"])
    for group, value in result["scores"].items():
        lines.append(f"| {_cell(group)} | {_score_text(value)} |")
    details = result.get("details", {})
    for field, groups in details.get("breakdowns", {}).items():
        lines.extend(["", f"## {field.title()}", "", "| Group | Score |", "| --- | ---: |"])
        for name, value in groups.items():
            lines.append(f"| {_cell(name)} | {_score_text(value)} |")
    totals = result.get("performance", {})
    lines.extend(["", "## Performance", "", "| Metric | Value |", "| --- | ---: |"])
    if "agent" in result:
        for key in ("suite_duration_seconds", "agent_turns", "tool_calls"):
            lines.append(f"| {key} | {_number(totals.get(key))} |")
        lines.extend(["", "## Tasks", "", "| Task | Status | Reason | Agent turns |",
                      "| --- | --- | --- | ---: |"])
        for task in result["tasks"]:
            lines.append(f"| {_cell(task['id'])} | {_cell(task['status'])} | {_cell(task.get('reason'))} | "
                         f"{task.get('agent_turns', 0)} |")
        return "\n".join(lines) + "\n"
    for key in ("suite_duration_seconds", "api_duration_seconds", "sandbox_duration_seconds", "compile_duration_seconds",
                "execution_duration_seconds", "request_count", "request_attempts", "mean_first_token_seconds",
                "first_token_seconds_observed", "mean_first_content_seconds", "first_content_seconds_observed",
                "prompt_tokens", "completion_tokens", "reasoning_seconds", "reasoning_seconds_observed",
                "reasoning_requests_observed", "reasoning_tokens", "total_tokens", "tool_calls",
                "mean_client_tokens_per_second", "client_tokens_per_second_observed", "mean_server_tokens_per_second",
                "server_tokens_per_second_observed"):
        lines.append(f"| {key} | {_number(totals.get(key))} |")
    lines.append(f"| reasoning_token_ratio | {_percent(totals.get('reasoning_token_ratio'))} |")
    lines.extend(["", "## Tasks", "", "| Task | Status | Reason | Duration (s) | Client tokens/s | "
                  "Reasoning (s) | Reasoning tokens | Reasoning share | Observed (s) | Timed requests |",
                  "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"])
    for task in result["tasks"]:
        metrics = task.get("metrics", {})
        lines.append(f"| {_cell(task['id'])} | {_cell(task['status'])} | {_cell(task.get('reason'))} | "
                     f"{_number(metrics.get('task_completion_seconds'))} | "
                     f"{_number(metrics.get('client_tokens_per_second'))} | "
                     f"{_number(metrics.get('reasoning_seconds'))} | {_number(metrics.get('reasoning_tokens'))} | "
                     f"{_percent(metrics.get('reasoning_token_ratio'))} | "
                     f"{_number(metrics.get('reasoning_seconds_observed'))} | "
                     f"{_number(metrics.get('reasoning_requests_observed'))} |")
    lines.extend(["", "Client throughput includes network and protocol overhead.", "",
                  "Reasoning time requires timing for every request. Observed time sums only requests with "
                  "explicit streamed reasoning spans. Reasoning share is the fraction "
                  "of completion tokens reported as reasoning by the server.", ""])
    return "\n".join(lines)
