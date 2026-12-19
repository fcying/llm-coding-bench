"""Minimal smoke benchmark CLI. No host-side candidate execution."""

import argparse
import json
import os
import sys
import tomllib
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .results import compare_results, dataset_hash, report, score_details, score_groups, write_json
from .runner import SYSTEM_PROMPT, execute_task
from .scoring import output_matches


def _sandbox(task, source, dataset, config):
    if not config.get("image_path") or not config.get("image_sha256"):
        return {"status": "Infrastructure Error", "reason": "sandbox_image_not_configured"}
    try:
        from .sandbox import run_candidate
    except ImportError:
        return {"status": "Infrastructure Error", "reason": "sandbox_platform_unsupported"}
    try:
        relative = Path(task["vectors"])
        if relative.is_absolute() or not relative.parts or relative.parts[0] != "benchmarks":
            raise ValueError("invalid dataset asset path")
        dataset = Path(dataset).resolve()
        vector_path = dataset.joinpath(*relative.parts[1:]).resolve()
        if not vector_path.is_relative_to(dataset):
            raise ValueError("dataset asset escapes dataset")
        vectors = json.loads(vector_path.read_text(encoding="utf-8"))["cases"]
    except (OSError, KeyError, ValueError, TypeError):
        return {"status": "Infrastructure Error", "reason": "invalid_dataset_asset"}
    outcome = run_candidate(source, task["language"].lower(), [case["input"] for case in vectors],
                            image_path=config["image_path"], image_sha256=config["image_sha256"],
                            timeout_seconds=config.get("timeout_seconds", 120),
                            memory_mib=task["limits"]["memory_mb"],
                            case_timeout_seconds=task["limits"]["time_seconds"])
    details = {"compile_stdout": outcome.compile_stdout, "compile_stderr": outcome.compile_stderr,
               "cases": [{"status": case.status, "stdout": case.stdout, "stderr": case.stderr}
                         for case in outcome.cases], "sandbox_error": outcome.error}
    if outcome.status == "sandbox_error" or (outcome.status == "timeout" and not outcome.cases):
        return {"status": "Infrastructure Error", "reason": "sandbox_error", "execution": details}
    if outcome.status == "timeout":
        return {"status": "Timeout", "reason": "candidate_timeout", "execution": details}
    if outcome.status != "ok":
        return {"status": "Failed", "reason": outcome.status, "execution": details}
    if len(outcome.cases) != len(vectors):
        return {"status": "Infrastructure Error", "reason": "incomplete_sandbox_result", "execution": details}
    passed = sum(output_matches(case.stdout, vector["expected"], task.get("comparison", "exact"))
                 for case, vector in zip(outcome.cases, vectors))
    details["passed"] = passed
    details["total"] = len(vectors)
    if passed == len(vectors):
        return {"status": "Passed", "reason": None, "execution": details}
    return {"status": "Failed", "reason": "incorrect_output", "execution": details}


def _redact(value, secret):
    if isinstance(value, str):
        return value.replace(secret, "[REDACTED]") if secret else value
    if isinstance(value, list):
        return [_redact(item, secret) for item in value]
    if isinstance(value, dict):
        return {key: _redact(item, secret) for key, item in value.items()}
    return value


def load_dataset(directory):
    """Load explicitly listed task bundles; dataset hashes cover all of them."""
    directory = Path(directory).resolve()
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    tasks = list(manifest["tasks"])
    for relative in manifest.get("includes", []):
        path = (directory / relative).resolve()
        if not path.is_relative_to(directory):
            raise ValueError("task bundle escapes the dataset")
        bundle = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(bundle, list):
            raise ValueError("task bundle must be an array")
        tasks.extend(bundle)
    ids = [task["id"] for task in tasks]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate task ID")
    return manifest, tasks


def select_tasks(manifest, tasks, suite, language=None, category=None, difficulty=None, task_ids=None):
    if suite != "full":
        selected = manifest.get("suites", {}).get(suite)
        if selected is None:
            if suite != "smoke" or manifest.get("includes"):
                raise ValueError("suite is not defined in the dataset")
            selected = [task["id"] for task in tasks]
        if len(selected) != len(set(selected)):
            raise ValueError("duplicate task ID in suite")
        indexed = {task["id"]: task for task in tasks}
        if any(item not in indexed for item in selected):
            raise ValueError("suite references unknown task")
        tasks = [indexed[item] for item in selected]
    requested = set(task_ids or [])
    if requested and not requested <= {task["id"] for task in tasks}:
        raise ValueError("requested task is not in the selected suite")
    return [task for task in tasks
            if (not language or task["language"].casefold() == language.casefold())
            and (not category or task["category"] == category)
            and (not difficulty or task["difficulty"] == difficulty)
            and (not requested or task["id"] in requested)]


def main(argv=None):
    parser = argparse.ArgumentParser(prog="llm-coding-bench")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="Run a fixed benchmark suite")
    run.add_argument("--config", required=True)
    run.add_argument("--model", required=True)
    run.add_argument("--suite", choices=["smoke", "quick", "full"])
    run.add_argument("--language")
    run.add_argument("--category")
    run.add_argument("--difficulty", choices=["easy", "medium", "hard"])
    run.add_argument("--task", action="append", dest="task_ids")
    run.add_argument("--repeat", type=int, default=1)
    run.add_argument("--resume", action="store_true")
    run.add_argument("--dataset", default="benchmarks")
    run.add_argument("--output", required=True, help="New result JSON path")
    compare = sub.add_parser("compare", help="Compare compatible saved runs")
    compare.add_argument("directory")
    compare.add_argument("--output")
    args = parser.parse_args(argv)
    try:
        if args.command == "compare":
            results = []
            for path in sorted(Path(args.directory).glob("*.json")):
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and all(key in data for key in ("dataset", "model", "tasks", "scores")):
                    results.append(data)
            if not results:
                raise ValueError("no benchmark results found")
            text = compare_results(results)
            if args.output:
                target = Path(args.output)
                if target.exists():
                    raise ValueError("comparison output already exists")
                target.write_text(text, encoding="utf-8")
            else:
                print(text, end="")
            return 0
        config = tomllib.loads(Path(args.config).read_text(encoding="utf-8"))
        model = config["models"][args.model]
        key_name = model["api_key_env"]
        key = os.environ.get(key_name)
        if not key:
            raise ValueError(f"API key environment variable {key_name!r} is empty or missing")
        base_url = model["base_url"]
        url = urllib.parse.urlsplit(base_url)
        if url.scheme not in ("http", "https") or not url.hostname or url.username or url.password or url.query or url.fragment:
            raise ValueError("base URL must be HTTP(S) without credentials, query, or fragment")
        parameters = model.get("parameters", {})
        if not isinstance(parameters, dict) or set(parameters) & {"model", "messages", "tools", "api_key", "authorization"}:
            raise ValueError("invalid or reserved request parameters")
        capabilities = model.get("capabilities", {})
        if (not isinstance(capabilities, dict)
                or set(capabilities) - {"tool_calling", "parallel_tool_calls"}
                or any(type(value) is not bool for value in capabilities.values())):
            raise ValueError("invalid declared capabilities")
        dataset = Path(args.dataset).resolve()
        manifest, all_tasks = load_dataset(dataset)
        if args.repeat < 1:
            raise ValueError("repeat must be positive")
        suite = args.suite
        if suite is None:
            if args.language or args.category or args.difficulty or args.task_ids:
                suite = "full"
            else:
                suite = "smoke"
        tasks = select_tasks(manifest, all_tasks, suite, args.language, args.category,
                             args.difficulty, args.task_ids)
        if not tasks:
            raise ValueError("no tasks match the selected filters")
        connection = {"model": model["id"], "base_url": base_url, "api_key": key,
                      "parameters": parameters, "capabilities": capabilities, "timeout": model.get("timeout", 60),
                      "retries": model.get("retries", 2)}
        sandbox_config = config.get("sandbox", {})
        def sandbox_runner(task, source):
            return _sandbox(task, source, dataset, sandbox_config)
        output = Path(args.output)
        markdown = output.with_suffix(".md")
        if output == markdown:
            raise ValueError("output and report paths must differ")
        if args.resume and not output.exists():
            raise ValueError("resume requires an existing result")
        if not args.resume and (output.exists() or markdown.exists()):
            raise ValueError("output or report already exists; choose a new JSON path")
        records = []
        result = {"schema_version": "1.0", "benchmark_version": __version__,
                  "dataset": {"version": manifest["version"], "sha256": dataset_hash(dataset),
                              "suite": suite, "task_ids": [task["id"] for task in tasks]},
                  "repeat": args.repeat,
                  "started_at": datetime.now(timezone.utc).isoformat(),
                  "model": {"id": model["id"], "base_url": base_url,
                            "requested_parameters": parameters, "reported_parameters": None,
                            "declared_capabilities": capabilities,
                            "request_timeout": connection["timeout"], "transport_retries": connection["retries"]},
                  "system_prompt": SYSTEM_PROMPT,
                  "environment": {"sandbox_image_sha256": sandbox_config.get("image_sha256"),
                                  "sandbox_timeout_seconds": sandbox_config.get("timeout_seconds", 120)},
                  "tasks": records, "scores": score_groups(records)}
        runs = [(task, index) for index in range(args.repeat) for task in tasks]
        if args.resume:
            previous = json.loads(output.read_text(encoding="utf-8"))
            for field in ("schema_version", "benchmark_version", "dataset", "repeat", "model", "system_prompt", "environment"):
                if previous.get(field) != result[field]:
                    raise ValueError(f"resume configuration mismatch: {field}")
            saved = previous["tasks"]
            if len(saved) != len(runs):
                raise ValueError("resume task count mismatch")
            pending_seen = False
            for saved_task, (expected_task, repeat_index) in zip(saved, runs):
                if (saved_task.get("id") != expected_task["id"]
                        or saved_task.get("version") != expected_task["version"]
                        or saved_task.get("repeat_index") != repeat_index):
                    raise ValueError("resume task identity mismatch")
                if saved_task.get("status") == "Skipped" and saved_task.get("reason") == "not_started":
                    pending_seen = True
                elif pending_seen or saved_task.get("status") not in {"Passed", "Failed", "Timeout", "Unsupported", "Infrastructure Error"}:
                    raise ValueError("invalid resume task sequence")
                else:
                    records.append(saved_task)
            result["started_at"] = previous["started_at"]
        for task, index in runs[len(records):]:
            record = execute_task(task, connection, sandbox_runner)
            record["repeat_index"] = index
            records.append(record)
            # Persist unstarted tasks explicitly, keeping the selected denominator.
            pending = [{"id": t["id"], "version": t["version"], "kind": t["kind"],
                        "language": t["language"], "category": t["category"], "difficulty": t["difficulty"],
                        "repeat_index": repeat_index, "status": "Skipped", "reason": "not_started"}
                       for t, repeat_index in runs[len(records):]]
            result["tasks"] = records + pending
            result["scores"] = score_groups(result["tasks"])
            result["details"] = score_details(result["tasks"], args.repeat)
            write_json(output, _redact(result, key))
        if args.resume and len(records) == len(runs):
            result["tasks"] = records
            result["scores"] = score_groups(records)
            result["details"] = score_details(records, args.repeat)
            write_json(output, _redact(result, key))
        markdown.write_text(report(_redact(result, key)), encoding="utf-8")
        print(f"Results: {output}\nReport: {markdown}")
        return 0 if all(r["status"] in {"Passed", "Failed", "Timeout"} for r in records) else 2
    except (OSError, ValueError, KeyError, TypeError, tomllib.TOMLDecodeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
