"""Dataset fingerprints and durable benchmark result files."""

import hashlib
import json
import os
import statistics
import tempfile
from pathlib import Path

from .scoring import UNRESOLVED, review_metrics, summarize


def dataset_hash(directory):
    """Hash names and bytes, including test and scoring assets, in sorted order."""
    root = Path(directory)
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*"), key=lambda p: p.relative_to(root).as_posix()):
        if path.is_symlink():
            raise ValueError("dataset cannot contain symbolic links")
        if not path.is_file():
            continue
        name = path.relative_to(root).as_posix().encode("utf-8")
        content = path.read_bytes()
        digest.update(len(name).to_bytes(8, "big"))
        digest.update(name)
        digest.update(len(content).to_bytes(8, "big"))
        digest.update(content)
    return "sha256:" + digest.hexdigest()


def write_json(path, data):
    """Atomically replace a private JSON result file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix=".result-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def score_groups(tasks):
    coding = [item for item in tasks if item["kind"] != "tool"]
    tool = [item for item in tasks if item["kind"] == "tool"]
    return {"coding": summarize(coding), "tool_calling": summarize(tool),
            "overall": summarize(tasks)}


def score_details(tasks, repeat):
    """Report independent breakdowns and per-repeat scores, never best-of-N."""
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
    by_task = {}
    for task_id in sorted({item["id"] for item in tasks}):
        items = [item for item in tasks if item["id"] == task_id]
        summary = summarize(items)
        if summary["unresolved"]:
            summary["all_passed"] = None
        else:
            summary["all_passed"] = summary["passed"] == summary["total"]
        by_task[task_id] = summary
    rounds = [score_groups([item for item in tasks if item.get("repeat_index") == index])
              for index in range(repeat)]
    aggregates = {}
    for group in ("coding", "tool_calling", "overall"):
        values = [item[group]["percent"] for item in rounds]
        if not values or any(value is None for value in values):
            aggregates[group] = None
        else:
            aggregates[group] = {"mean": statistics.fmean(values), "stddev": statistics.pstdev(values),
                                 "min": min(values), "max": max(values)}
    return {"breakdowns": breakdowns, "review": review, "tool_calling": tool,
            "repeats": {"per_round": rounds, "statistics": aggregates, "per_task": by_task}}


def compare_results(results):
    """Rank only complete runs with identical dataset and evaluation conditions."""
    groups = {}
    for result in results:
        dataset = result["dataset"]
        model = result["model"]
        repeat = result.get("repeat", 1)
        tasks = result["tasks"]
        expected = {(task_id, index) for index in range(repeat) for task_id in dataset["task_ids"]}
        observed = [(task["id"], task.get("repeat_index", 0)) for task in tasks]
        if len(observed) != len(expected) or set(observed) != expected:
            raise ValueError("result does not cover its declared task set")
        key = json.dumps({"benchmark_version": result["benchmark_version"], "dataset": dataset["sha256"],
                          "task_ids": dataset["task_ids"], "repeat": repeat,
                          "prompt": result["system_prompt"], "environment": result["environment"],
                          "parameters": model["requested_parameters"],
                          "declared_capabilities": model.get("declared_capabilities", {}),
                          "request_timeout": model.get("request_timeout"),
                          "transport_retries": model.get("transport_retries")}, sort_keys=True)
        groups.setdefault(key, []).append((result, score_groups(tasks)))
    lines = ["# Benchmark comparison", "", "Only runs in the same group have matching evaluation conditions."]
    for number, (key, entries) in enumerate(sorted(groups.items()), 1):
        identity = json.loads(key)
        lines.extend(["", f"## Group {number}", "", f"Dataset: `{identity['dataset']}`; "
                      f"tasks: {len(identity['task_ids'])}; repeats: {identity['repeat']}.", "",
                      "| Model | Coding | Tool calling | Overall |", "| --- | ---: | ---: | ---: |"])
        entries.sort(key=lambda pair: (pair[1]["overall"]["percent"] is None,
                                      -(pair[1]["overall"]["percent"] or 0)))
        for result, scores in entries:
            model_id = str(result["model"]["id"]).replace("|", "\\|").replace("\n", " ")
            values = []
            for group in ("coding", "tool_calling", "overall"):
                score = scores[group]
                if score["percent"] is None:
                    values.append(f"Incomplete ({score['passed']}/{score['total']})")
                else:
                    values.append(f"{score['percent']:.2f}%")
            lines.append(f"| {model_id} | {' | '.join(values)} |")
    lines.append("")
    return "\n".join(lines)


def report(result):
    lines = ["# Benchmark result", "", f"Dataset: `{result['dataset']['sha256']}`",
             f"Model: `{result['model']['id']}`", "", "| Group | Passed | Total | Unresolved | Score |",
             "| --- | ---: | ---: | ---: | ---: |"]
    for name, score in result["scores"].items():
        value = "Incomplete" if score["percent"] is None else f"{score['percent']:.2f}%"
        lines.append(f"| {name} | {score['passed']} | {score['total']} | {score['unresolved']} | {value} |")
    details = result.get("details")
    if details:
        for dimension, groups in details["breakdowns"].items():
            lines.extend(["", f"## {dimension.title()}", "", "| Group | Passed | Total | Unresolved | Score |",
                          "| --- | ---: | ---: | ---: | ---: |"])
            for name, score in groups.items():
                value = "Incomplete" if score["percent"] is None else f"{score['percent']:.2f}%"
                lines.append(f"| {name} | {score['passed']} | {score['total']} | {score['unresolved']} | {value} |")
        review = details["review"]
        lines.extend(["", "## Review", "", f"TP: {review['tp']}; FP: {review['fp']}; FN: {review['fn']}; "
                      f"precision: {review['precision']}; recall: {review['recall']}; F1: {review['f1']}; "
                      f"evaluated: {review['evaluated']}/{review['total']}."])
        tool = details["tool_calling"]
        lines.extend(["", "## Tool calls", "", f"Calls: {tool['calls']}; invalid: {tool['invalid_calls']}; "
                      f"repeated: {tool['repeated_calls']}; completed: {tool['completed_tasks']}/{tool['total']}; "
                      f"selection rate: {tool['selection_rate']}; argument rate: {tool['argument_rate']}; "
                      f"call success rate: {tool['call_success_rate']}."])
        if result.get("repeat", 1) > 1:
            lines.extend(["", "## Repeat statistics", "", "| Group | Mean | Stddev | Min | Max |",
                          "| --- | ---: | ---: | ---: | ---: |"])
            for group, stats in details["repeats"]["statistics"].items():
                if stats is None:
                    lines.append(f"| {group} | Incomplete | - | - | - |")
                else:
                    lines.append(f"| {group} | {stats['mean']:.2f} | {stats['stddev']:.2f} | {stats['min']:.2f} | {stats['max']:.2f} |")
    lines.extend(["", "Scores apply only to the selected tasks, not the full benchmark.", ""])
    return "\n".join(lines)
