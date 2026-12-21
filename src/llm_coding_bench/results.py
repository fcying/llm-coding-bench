"""Dataset fingerprints, transparent scores, and atomic JSON results."""

import hashlib
import html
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


def _engineering_metrics(tasks):
    """Keep auxiliary rates separate from all-or-nothing task scores."""
    counts = {}

    def add(key, passed, total):
        item = counts.setdefault(key, {"passed": 0, "total": 0})
        item["passed"] += passed
        item["total"] += total

    for task in tasks:
        if task["status"] in UNRESOLVED:
            continue
        execution = task.get("execution", {})
        if task["kind"] == "coding" and execution.get("total"):
            add("cases", execution["passed"], execution["total"])
            if task.get("language") in ("C", "Go"):
                add("compilation", bool(execution.get("cases")), 1)
            if execution.get("cases"):
                add("runtime", all(case.get("status") == "ok" for case in execution["cases"]), 1)
        if "mutation_metrics" in task:
            metrics = task["mutation_metrics"]
            add("mutants", metrics["killed"], metrics["total"])
        if "witnesses_correct" in task:
            add("witnesses", task["witnesses_correct"], task["tp"] + task["fn"])
        if task.get("tool_metrics", {}).get("encountered_error"):
            add("recovery", task["status"] == "Passed", 1)
    return counts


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
    return {"breakdowns": breakdowns, "review": review, "tool_calling": tool,
            "engineering": _engineering_metrics(tasks)}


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
    passed = sum(task.get("status") == "Passed" for task in tasks)
    if passed and totals["completion_tokens"] is not None and len(requested) == len(tasks):
        totals["completion_tokens_per_pass"] = totals["completion_tokens"] / passed
    for field in ("first_token_seconds", "first_content_seconds"):
        values = [value for item in metrics for value in item.get(field, []) if value is not None]
        totals[field + "_observed"] = len(values)
        if values:
            totals["mean_" + field] = statistics.fmean(values)
        else:
            totals["mean_" + field] = None
    idle = sorted(value for item in metrics for value in item.get("max_stream_idle_seconds", []) if value is not None)
    totals["stream_idle_seconds_observed"] = len(idle)
    if idle:
        totals["mean_stream_idle_seconds"] = statistics.fmean(idle)
        # Nearest rank: ceil(0.95 * n) = n - floor(n / 20).
        totals["p95_stream_idle_seconds"] = idle[-1 - len(idle) // 20]
        totals["max_stream_idle_seconds"] = idle[-1]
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


def _number(value, spec=","):
    if value is None:
        return "-"
    return format(value, spec)


def _percent(value):
    if value is None:
        return "N/A"
    return f"{value:.2%}"


def _duration(seconds):
    if seconds is None:
        return "N/A"
    minutes, seconds = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def _summary(result, execution):
    model = result["model"]
    fields = [f"Model: `{_cell(model['id'])}`"]
    if model.get("configured_id") and model["configured_id"] != model["id"]:
        fields.append(f"Configured model ID: `{_cell(model['configured_id'])}`")
    if "agent" in result:
        fields.append(f"Agent: `{_cell(result['agent'])}`")
        fields.append(f"Context mode: `{_cell(result.get('context_mode'))}`")
    else:
        effort = result.get("request_policy", {}).get("reasoning_effort", "server default")
        fields.append(f"Reasoning: `{_cell(effort)}`")
    if result.get("label"):
        fields.append(f"Label: `{_cell(result['label'])}`")
    fields.extend([f"Dataset version: `{_cell(result['dataset'].get('version'))}`",
                   f"Run mode: `{_cell(result.get('mode'))}`"])
    for name, value in result.get("filters", {}).items():
        if value and value != result.get("mode"):
            fields.append(f"{name.title()} filter: `{_cell(value)}`")
    duration = result.get("performance", {}).get("suite_duration_seconds")
    fields.extend([f"Execution: `{execution}`", f"Started at: `{_cell(result.get('started_at'))}`",
                   f"Duration: `{_duration(duration)}`", f"Status: **{_cell(result.get('status'))}**"])
    if result.get("stop_reason"):
        fields.append(f"Stopped: {_cell(result['stop_reason'])}")
    return "  \n".join(fields)


def _cases(task):
    execution = task.get("execution", {})
    if not execution.get("total"):
        return "-"
    return f"{execution['passed']}/{execution['total']}"


def _diagnostic(value):
    # Treat upstream diagnostics as text, not Markdown links, images or HTML.
    text = html.escape(str(value))
    return text.replace("\\", "&#92;").replace("[", "&#91;").replace("`", "&#96;")


def _failures(lines, tasks):
    failed = []
    unresolved = []
    skipped = 0
    for task in tasks:
        status = task["status"]
        if status == "Passed":
            continue
        if status == "Skipped":
            skipped += 1
            continue
        reason = task.get("reason")
        if reason:
            reason = reason.replace("_", " ").capitalize()
        elif status == "Failed" and task.get("kind") == "review":
            reason = "Review mismatch"
        else:
            reason = status
        name = _cell(task["id"])
        if status in UNRESOLVED:
            if status == "API Error" and task.get("requests"):
                failures = task["requests"][-1].get("failed_attempts", [])
                if failures:
                    last = failures[-1]
                    if last["http_status"] is not None:
                        reason += f" (HTTP {last['http_status']})"
                    reason += f"; {last['bytes_received']:,} bytes received"
                    for label, field in (("first token", "first_token_seconds"), ("last data", "last_data_seconds")):
                        if last[field] is not None:
                            reason += f"; {label} at {last[field]:.2f}s"
                    if "stream_events_received" in last:
                        reason += f"; SSE events: {last['stream_events_received']}"
                    for label, field in (("last event", "last_event_type"), ("request ID", "request_id")):
                        if last.get(field):
                            reason += f"; {label}: {_diagnostic(last[field])}"
                    details = last.get("upstream_error", {})
                    for key in ("type", "code", "param", "message"):
                        if details.get(key):
                            reason += f"; {key}: {_diagnostic(details[key])}"
            unresolved.append(f"| {name} | {_cell(status)} | {_cell(reason)} |")
        else:
            failed.append(f"| {name} | {_cell(reason)} | {_cases(task)} |")
    if failed:
        lines.extend(["", "## Failed Tasks", "", "| Task | Reason | Cases |", "| --- | --- | ---: |", *failed])
    if unresolved or skipped:
        lines.extend(["", "## Unresolved Tasks"])
        if unresolved:
            lines.extend(["", "| Task | Status | Reason |", "| --- | --- | --- |", *unresolved])
        if skipped:
            lines.extend(["", f"Not evaluated: {skipped} skipped or pending."])


def _metric_table(lines, title):
    lines.extend(["", f"## {title}", "", "| Metric | Value |", "| --- | ---: |"])


def _specialties(lines, details):
    engineering = details.get("engineering", {})
    if engineering:
        _metric_table(lines, "Engineering diagnostics")
        for key, label in (("cases", "Program cases passed"), ("compilation", "C/Go programs compiled"),
                           ("runtime", "Programs exiting cleanly on all cases"), ("mutants", "Test mutants detected"),
                           ("witnesses", "Review findings proved"), ("recovery", "Tasks recovered after tool errors")):
            metric = engineering.get(key)
            if metric and metric["total"]:
                rate = _percent(metric["passed"] / metric["total"])
                lines.append(f"| {label} | {rate} ({metric['passed']}/{metric['total']}) |")
    review = details.get("review", {})
    if review.get("evaluated"):
        _metric_table(lines, "Code Review")
        lines.append(f"| Tasks evaluated | {review['evaluated']}/{review['total']} |")
        for label, key in (("Precision", "precision"), ("Recall", "recall"), ("F1", "f1")):
            lines.append(f"| {label} | {_percent(review[key])} |")
    tool = details.get("tool_calling", {})
    if tool.get("evaluated"):
        _metric_table(lines, "Tool Calling")
        lines.append(f"| Tasks evaluated | {tool['evaluated']}/{tool['total']} |")
        lines.append(f"| Calls evaluated | {tool['calls']:,} |")
        for label, key in (("Tool selection accuracy", "selection_rate"), ("Argument accuracy", "argument_rate"),
                           ("Call success rate", "call_success_rate")):
            lines.append(f"| {label} | {_percent(tool[key])} |")
        lines.append(f"| Invalid calls | {tool['invalid_calls']:,} |")
        lines.append(f"| Repeated calls | {tool['repeated_calls']:,} |")


def _performance(lines, totals, task_count):
    _metric_table(lines, "Performance")
    if totals.get("completion_tokens_per_pass") is not None:
        lines.append(f"| Completion tokens per passed task | {totals['completion_tokens_per_pass']:,.1f} |")
    for label, key in (("Total duration", "suite_duration_seconds"), ("API duration", "api_duration_seconds"),
                       ("Sandbox duration", "sandbox_duration_seconds"), ("Compilation", "compile_duration_seconds"),
                       ("Program execution", "execution_duration_seconds")):
        seconds = totals.get(key)
        if seconds is not None:
            lines.append(f"| {label} | {seconds:,.3f} s |")
    for label, key in (("Prompt tokens", "prompt_tokens"), ("Completion tokens", "completion_tokens"),
                       ("Reasoning tokens", "reasoning_tokens"), ("Total tokens", "total_tokens")):
        if totals.get(key) is not None:
            lines.append(f"| {label} | {totals[key]:,} |")
    if totals.get("reasoning_token_ratio") is not None:
        lines.append(f"| Reasoning share | {_percent(totals['reasoning_token_ratio'])} |")

    requests = totals.get("request_count", 0)
    observed = totals.get("reasoning_seconds_observed")
    if observed is not None:
        timed = totals["reasoning_requests_observed"]
        lines.append(f"| Observed reasoning time | {observed:,.3f} s (requests: {timed}/{requests}) |")
    for label, key, unit, total, sample in (
        ("Avg. client throughput", "client_tokens_per_second", "tok/s", task_count, "tasks"),
        ("Avg. server throughput", "server_tokens_per_second", "tok/s", task_count, "tasks"),
        ("Avg. first token", "first_token_seconds", "s", requests, "requests"),
        ("Avg. first content", "first_content_seconds", "s", requests, "requests"),
    ):
        value = totals.get("mean_" + key)
        if value is not None:
            count = totals[key + "_observed"]
            lines.append(f"| {label} | {value:,.2f} {unit} ({sample}: {count}/{total}) |")
    count = totals.get("stream_idle_seconds_observed", 0)
    if count:
        for label, key in (("Avg.", "mean"), ("P95", "p95"), ("Max", "max")):
            value = totals[f"{key}_stream_idle_seconds"]
            lines.append(f"| {label} stream idle | {value:,.3f} s (requests: {count}/{requests}) |")
    if requests:
        lines.append(f"| API requests | {requests:,} |")
        if totals["request_attempts"] > requests:
            lines.append(f"| API attempts including retries | {totals['request_attempts']:,} |")
    for label, key in (("Agent turns", "agent_turns"), ("Tool calls", "tool_calls")):
        if key in totals:
            lines.append(f"| {label} | {totals[key]:,} |")


def _tasks(lines, tasks, agent):
    lines.extend(["", "## Tasks", ""])
    if agent:
        lines.extend(["| Task | Status | Cases | Agent turns |", "| --- | --- | ---: | ---: |"])
    else:
        lines.extend(["| Task | Status | Cases | Time (s) | Tok/s | Tokens | Reasoning |",
                      "| --- | --- | ---: | ---: | ---: | ---: | ---: |"])
    for task in tasks:
        row = f"| {_cell(task['id'])} | {_cell(task['status'])} | {_cases(task)} |"
        if agent:
            lines.append(f"{row} {_number(task.get('agent_turns'))} |")
            continue
        metrics = task.get("metrics", {})
        lines.append(f"{row} {_number(metrics.get('task_completion_seconds'), ',.2f')} | "
                     f"{_number(metrics.get('client_tokens_per_second'), ',.2f')} | "
                     f"{_number(metrics.get('completion_tokens'))} | {_percent(metrics.get('reasoning_token_ratio'))} |")
    if not agent:
        lines.extend(["", "Tok/s is client throughput including network and protocol overhead. "
                      "Tokens are completion tokens. Reasoning is their reported reasoning share."])


def report(result):
    """Summarize this run without embedding responses or comparing runs."""
    environment = result.get("environment", {})
    execution = "N/A"
    runtime = {}
    if "native" in environment:
        execution = "Native (no isolation)"
        runtime = environment["native"]
    elif environment.get("docker") is not None:
        execution = "Docker"
        runtime = environment["docker"]

    lines = ["# Benchmark result", "", _summary(result, execution), "", "## Scores", "",
             "| Group | Score |", "| --- | ---: |"]
    for key, label in (("overall", "Overall"), ("coding", "Coding"), ("tool_calling", "Tool Calling")):
        score = result["scores"].get(key)
        if not score or not score["total"]:
            continue
        value = _score_text(score)
        if key == "overall":
            lines.append(f"| **{label}** | **{value}** |")
        else:
            lines.append(f"| {label} | {value} |")
    tasks = result["tasks"]
    _failures(lines, tasks)
    details = result.get("details", {})
    for field, groups in details.get("breakdowns", {}).items():
        if not groups:
            continue
        lines.extend(["", f"## {field.title()}", "", "| Group | Score |", "| --- | ---: |"])
        for name, score in groups.items():
            lines.append(f"| {_cell(name).replace('_', ' ')} | {_score_text(score)} |")
    _specialties(lines, details)
    _performance(lines, result.get("performance", {}), len(tasks))
    _tasks(lines, tasks, "agent" in result)
    _metric_table(lines, "Environment")
    lines.append(f"| Execution | {execution} |")
    if "platform" in runtime:
        lines.append(f"| Platform | {_cell(runtime['platform'])} |")
    for name, version in sorted(runtime.get("toolchains", {}).items()):
        lines.append(f"| {_cell(name)} | {_cell(version)} |")
    lines.extend(["", f"Dataset hash: `{_cell(result['dataset']['sha256'])}`", ""])
    return "\n".join(lines)
