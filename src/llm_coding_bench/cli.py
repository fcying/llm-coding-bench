"""Benchmark CLI with Docker or explicitly requested native execution."""

import argparse
import json
import os
import sys
import time
import tomllib
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .api import APIError, CONNECT_TIMEOUT, list_models
from .exercises import score_regressions
from .native import check_native, run_native
from .reporting import render_reports, result_stem
from .results import dataset_hash, performance_totals, report, score_details, score_groups, write_json, write_text
from .runner import SYSTEM_PROMPT, execute_task
from .sandbox import SandboxError, check_docker, ensure_image, run_candidate
from .scoring import output_matches
from .workspace import reset_workspace

_REASONING_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")


def prepare_environment(tasks, native):
    reset_workspace()
    languages = {task["language"].lower() for task in tasks if task["kind"] in ("coding", "test_generation")}
    environment = {"docker": None}
    if native:
        print("Warning: native mode runs generated code as your user without Docker isolation. "
              "Use a disposable test machine or VM.", file=sys.stderr)
        environment["native"] = check_native(languages)
    elif languages:
        check_docker()
    return environment


def _asset(dataset, name):
    relative = Path(name)
    if relative.is_absolute() or not relative.parts or relative.parts[0] != "benchmarks":
        raise ValueError("invalid dataset asset path")
    dataset = Path(dataset).resolve()
    path = dataset.joinpath(*relative.parts[1:]).resolve()
    if not path.is_relative_to(dataset):
        raise ValueError("dataset asset escapes dataset")
    return path.read_text(encoding="utf-8")


def _sandbox(task, submission, dataset, image_id=None, *, native=False):
    generation = task.get("test_generation")
    try:
        if generation is not None:
            source = _asset(dataset, generation["harness"])
            inputs = ["".join(" ".join(map(str, case["args"])) + "\n" for case in submission)]
        else:
            source = submission
            vectors = json.loads(_asset(dataset, task["vectors"]))["cases"]
            inputs = [case["input"] for case in vectors]
    except (OSError, KeyError, ValueError, TypeError):
        return {"status": "Infrastructure Error", "reason": "invalid_dataset_asset"}
    language = task["language"].lower()
    timeout = task["limits"]["time_seconds"]
    if native:
        outcome = run_native(source, language, inputs, case_timeout_seconds=timeout)
    else:
        outcome = run_candidate(source, language, inputs, image_id=image_id,
                                memory_mib=task["limits"]["memory_mb"], case_timeout_seconds=timeout)
    if generation is not None:
        return score_regressions(generation, submission, outcome)
    cases = []
    passed = 0
    for case, vector in zip(outcome.cases, vectors):
        match = case.status == "ok" and output_matches(case.stdout, vector["expected"], task.get("comparison", "exact"))
        item = {"status": case.status, "stdout": case.stdout, "stderr": case.stderr,
                "duration_seconds": case.duration_seconds, "exit_code": case.exit_code, "passed": match}
        if match:
            passed += 1
        else:
            item["input"] = vector["input"]
            item["expected"] = vector["expected"]
        cases.append(item)
    details = {"compile_stdout": outcome.compile_stdout, "compile_stderr": outcome.compile_stderr,
               "cases": cases, "sandbox_error": outcome.error, "passed": passed, "total": len(vectors),
               "duration_seconds": outcome.duration_seconds,
               "compile_duration_seconds": outcome.compile_duration_seconds,
               "execution_duration_seconds": sum(case.duration_seconds for case in outcome.cases)}
    if outcome.status in {"compile_error", "compile_timeout", "output_limit"} and len(outcome.cases) < len(vectors):
        details["failed_input"] = vectors[len(outcome.cases)]["input"]
        details["failed_expected"] = vectors[len(outcome.cases)]["expected"]
    statuses = {"compile_error": "Compile Error", "compile_timeout": "Compile Timeout",
                "runtime_error": "Runtime Error", "runtime_timeout": "Runtime Timeout",
                "output_limit": "Output Limit", "sandbox_error": "Infrastructure Error"}
    if outcome.status != "ok":
        status = statuses.get(outcome.status, "Infrastructure Error")
        return {"status": status, "reason": outcome.status, "execution": details}
    if len(outcome.cases) != len(vectors):
        return {"status": "Infrastructure Error", "reason": "incomplete_sandbox_result", "execution": details}
    if passed == len(vectors):
        return {"status": "Passed", "reason": None, "execution": details}
    return {"status": "Failed", "reason": "incorrect_output", "execution": details}


def _redact(value, secret, sensitive=False):
    if isinstance(value, str):
        if secret and sensitive:
            replacement = "\n"
            for character in "*#~!@%^&+=:;,.?_-":
                if character not in secret:
                    replacement = character
                    break
            return value.replace(secret, replacement)
        return value
    if isinstance(value, list):
        return [_redact(item, secret, sensitive) for item in value]
    if isinstance(value, dict):
        fields = {"raw", "raw_answer", "candidate_source", "content", "arguments", "stdout", "stderr",
                  "compile_stdout", "compile_stderr", "input", "expected", "failed_input", "failed_expected",
                  "error", "label", "reasoning", "reasoning_content", "refusal", "tool_call_id",
                  "conversation", "tool_calls"}
        protocol = {"role", "content", "tool_calls", "id", "type", "function", "name", "arguments",
                    "tool_call_id", "reasoning", "reasoning_content", "refusal"}
        result = {}
        for key, item in value.items():
            safe_key = key
            if sensitive and isinstance(key, str) and key not in protocol:
                safe_key = _redact(key, secret, True)
            result[safe_key] = _redact(item, secret, sensitive or key in fields)
        return result
    return value


def _configuration(path=Path("config.toml")):
    """Resolve the connection settings and request policy."""
    values = {}
    if path.exists():
        values = tomllib.loads(path.read_text(encoding="utf-8"))
    defaults = {"BENCH_MODEL": "", "BENCH_BASE_URL": "http://127.0.0.1:8000/v1", "BENCH_API_KEY": "",
                "BENCH_REASONING": "", "BENCH_LABEL": ""}
    if values.keys() - defaults.keys() - {"BENCH_TIMEOUT"}:
        raise ValueError("config.toml contains unsupported keys")
    result = {}
    for name, default in defaults.items():
        value = values.get(name)
        if value is None or value == "$" + name:
            value = os.environ.get(name, default)
        if not isinstance(value, str):
            raise ValueError(f"{name} must be a string")
        result[name] = value
    timeout = values.get("BENCH_TIMEOUT", 600)
    if type(timeout) is not int or timeout <= 0:
        raise ValueError("BENCH_TIMEOUT must be a positive integer")
    result["BENCH_TIMEOUT"] = timeout
    return result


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


def select_tasks(manifest, tasks, mode, language=None, task_id=None):
    if mode == "smoke" and language is None and task_id is None:
        selected = manifest["suites"]["smoke"]
        indexed = {task["id"]: task for task in tasks}
        if len(selected) != len(set(selected)) or any(item not in indexed for item in selected):
            raise ValueError("invalid smoke suite")
        return [indexed[item] for item in selected]
    if language:
        tasks = [task for task in tasks if task["language"].casefold() == language.casefold()]
    if task_id:
        tasks = [task for task in tasks if task["id"] == task_id]
    if not tasks:
        raise ValueError("unknown language or task ID")
    return tasks


def _new_result_paths(directory, model, mode, label, started_at, reasoning, dataset_version):
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    stem = result_stem(model, mode, label, started_at, reasoning, dataset_version)
    index = 1
    while True:
        suffix = ""
        if index > 1:
            suffix = f"_{index}"
        output = directory / (stem + suffix + ".json")
        markdown = directory / (stem + suffix + ".md")
        try:
            fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            index += 1
            continue
        os.close(fd)
        try:
            fd = os.open(markdown, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            output.unlink()
            index += 1
            continue
        except OSError:
            output.unlink()
            raise
        os.close(fd)
        return output, markdown


def _print_start(result):
    model = result["model"]
    identity = f"Model: {model['id']!r}"
    if model["configured_id"] and model["configured_id"] != model["id"]:
        identity += f" (configured: {model['configured_id']!r})"
    policy = result["request_policy"]
    effort = policy.get("reasoning_effort", "server default")
    label = "N/A"
    if result["label"]:
        label = repr(result["label"])
    backend = "Docker"
    if "native" in result["environment"]:
        backend = "Native"
    print(f"{identity} | Reasoning: {effort} | Label: {label}")
    print(f"Dataset: {result['dataset']['version']} | Mode: {result['mode']} | Tasks: {len(result['tasks'])} | "
          f"Backend: {backend} | Timeout: {policy['timeout']}s", flush=True)


def _progress(index, total, task, records):
    metrics = task.get("metrics", {})
    speed = metrics.get("client_tokens_per_second")
    speed_text = "N/A"
    if isinstance(speed, (int, float)):
        speed_text = f"{speed:.2f} tok/s"
    elapsed = metrics.get("task_completion_seconds")
    duration = "N/A"
    if isinstance(elapsed, (int, float)):
        duration = f"{elapsed:.2f}s"
    passed = sum(item["status"] == "Passed" for item in records)
    reason = task.get("reason")
    detail = ""
    if reason:
        detail = f" ({reason})"
    if task["status"] == "Infrastructure Error" and task.get("error"):
        detail = f" ({reason}: {task['error']})"
    print(f"[{index}/{total}] {task['id']} {task['status']}{detail} {duration} {speed_text} passed {passed}/{index}", flush=True)


def _check_model(base_url, key, timeout, model):
    """Prefer a server ID; fall back to the configured ID only without a usable listing."""
    problem = "/models returned no models"
    try:
        models = list_models(base_url, key, timeout)
    except APIError as exc:
        if exc.reason == "validation":
            raise
        models = []
        problem = f"/models failed ({exc.reason})"

    if len(models) == 1:
        if model and model != models[0]:
            warning = f"Warning: using the only available model {models[0]!r} instead of {model!r}."
            print(_redact(warning, key, True), file=sys.stderr)
        return models[0]
    if models and model not in models:
        available = "\n".join(models)
        raise ValueError(f"Select a listed ID with --model or BENCH_MODEL. Available models:\n{available}")
    if not model:
        raise ValueError(f"{problem}. Specify --model or BENCH_MODEL.")
    if not models:
        print(f"Warning: {problem}; using the configured model ID without verification.", file=sys.stderr)
    return model


def main(argv=None):
    parser = argparse.ArgumentParser(prog="llm-coding-bench", allow_abbrev=False)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--smoke", action="store_true",
                       help="Run four smoke tasks with --reasoning none unless explicitly overridden")
    modes.add_argument("--language")
    modes.add_argument("--task")
    modes.add_argument("--list-models", action="store_true", help="List available model IDs and exit")
    modes.add_argument("--report", nargs="*", metavar="JSON",
                       help="Rebuild Markdown and migrate legacy API result filenames (JSON and Markdown); "
                            "omit paths for a synthetic preview")
    parser.add_argument("--model", metavar="ID", help="Override BENCH_MODEL; optional for a single listed model")
    parser.add_argument("--reasoning", choices=_REASONING_EFFORTS,
                        help="Override BENCH_REASONING or the smoke test default")
    parser.add_argument("--label", help="Override BENCH_LABEL for this run (empty string disables it)")
    execution = parser.add_mutually_exclusive_group()
    execution.add_argument("--rebuild", action="store_true",
                           help="Rebuild the Docker image with live logs and exit unless run options are supplied")
    execution.add_argument("-n", "--native", action="store_true",
                           help="Run generated code directly on this host without Docker isolation")
    args = parser.parse_args(argv)
    run_options = (args.smoke or args.language is not None or args.task is not None or args.model is not None
                   or args.reasoning is not None or args.label is not None)
    if args.list_models and (run_options or args.rebuild or args.native):
        parser.error("--list-models cannot be combined with run options")
    if args.report is not None and (run_options or args.rebuild or args.native):
        parser.error("--report cannot be combined with run options")
    key = os.environ.get("BENCH_API_KEY", "")
    try:
        if args.report is not None:
            return render_reports(args.report)
        if args.rebuild and not run_options:
            print("Checking Docker...", file=sys.stderr, flush=True)
            check_docker()
            image = ensure_image(rebuild=True)
            print(f"Docker image ready: {image['image_name']}")
            for language, version in image["toolchains"].items():
                print(f"{language}: {version}")
            return 0
        config = _configuration()
        key = config["BENCH_API_KEY"]
        if "\r" in key or "\n" in key:
            raise ValueError("BENCH_API_KEY must be a valid HTTP header value")
        base_url = config["BENCH_BASE_URL"]
        url = urllib.parse.urlsplit(base_url)
        if url.scheme not in ("http", "https") or not url.hostname or url.username or url.password or url.query or url.fragment:
            raise ValueError("BENCH_BASE_URL must be HTTP(S) without credentials, query, or fragment")
        discovery_timeout = min(CONNECT_TIMEOUT, config["BENCH_TIMEOUT"])
        if args.list_models:
            models = list_models(base_url, key, discovery_timeout)
            if not models:
                raise ValueError("The API returned no available models")
            for model_id in models:
                print(_redact(model_id, key, True))
            return 0
        model = args.model
        if model is None:
            model = config["BENCH_MODEL"]
        model = model.strip()
        if args.model is not None and not model:
            raise ValueError("--model must not be empty")
        model.encode("utf-8")
        reasoning = args.reasoning
        if reasoning is None:
            if args.smoke:
                reasoning = "none"
            else:
                reasoning = config["BENCH_REASONING"].strip()
        if reasoning and reasoning not in _REASONING_EFFORTS:
            raise ValueError("BENCH_REASONING must be empty or one of: " + ", ".join(_REASONING_EFFORTS))
        dataset = Path(__file__).resolve().parents[2] / "benchmarks"
        manifest, all_tasks = load_dataset(dataset)
        if args.language is not None and not args.language:
            raise ValueError("unknown language")
        if args.task is not None and not args.task:
            raise ValueError("unknown task ID")
        mode = "full"
        if args.smoke:
            mode = "smoke"
        elif args.language:
            mode = args.language.lower()
        elif args.task:
            mode = args.task
        tasks = select_tasks(manifest, all_tasks, mode, args.language, args.task)
        environment = prepare_environment(tasks, args.native)
        request_model = _check_model(base_url, key, discovery_timeout, model)
        label = args.label
        if label is None:
            label = config["BENCH_LABEL"]
        label = _redact(label or None, key, True)
        safe_model = _redact(request_model, key, True)
        fingerprint = dataset_hash(dataset)
        started_at = datetime.now(timezone.utc).astimezone()
        output, markdown = _new_result_paths(Path("results"), safe_model, mode, label, started_at, reasoning,
                                             manifest["version"])
        connection = {"model": request_model, "base_url": base_url, "api_key": key,
                      "timeout": config["BENCH_TIMEOUT"]}
        result = {"schema_version": "3.0", "benchmark_version": __version__,
                  "dataset": {"version": manifest["version"], "sha256": fingerprint,
                              "task_ids": [task["id"] for task in tasks]},
                  "mode": mode, "filters": {"language": args.language, "task": args.task},
                  "status": "Incomplete", "label": label,
                  "started_at": started_at.isoformat(),
                  "model": {"id": safe_model, "configured_id": _redact(model or None, key, True),
                            "base_url": _redact(base_url, key, True)},
                  "request_policy": {"stream": True, "stream_options": {"include_usage": True},
                                     "timeout": config["BENCH_TIMEOUT"], "connect_timeout": 10, "retries": 2},
                  "system_prompt": SYSTEM_PROMPT, "environment": environment, "tasks": []}
        if reasoning:
            connection["reasoning_effort"] = reasoning
            result["request_policy"]["reasoning_effort"] = reasoning
        records = []
        started = time.monotonic()
        image_error = None

        def sandbox_runner(task, source):
            nonlocal image_error
            if args.native:
                return _sandbox(task, source, dataset, native=True)
            image = result["environment"]["docker"]
            if image_error is not None:
                return {"status": "Infrastructure Error", "reason": "docker_unavailable", "error": image_error}
            if image is None:
                try:
                    image = ensure_image(rebuild=args.rebuild)
                except SandboxError as exc:
                    image_error = str(exc)
                    return {"status": "Infrastructure Error", "reason": "docker_unavailable", "error": image_error}
                result["environment"]["docker"] = image
            return _sandbox(task, source, dataset, image["image_id"])

        def save():
            pending = [{"id": task["id"], "version": task["version"], "kind": task["kind"],
                        "language": task["language"], "category": task["category"], "difficulty": task["difficulty"],
                        "status": "Skipped", "reason": "not_started"}
                       for task in tasks[len(records):]]
            result["tasks"] = records + pending
            result["scores"] = score_groups(result["tasks"])
            result["details"] = score_details(result["tasks"])
            result["performance"] = performance_totals(result["tasks"])
            result["performance"]["suite_duration_seconds"] = time.monotonic() - started
            if not pending and not any(item["status"] in {"Unsupported", "Infrastructure Error", "API Error", "Skipped"} for item in records):
                result["status"] = "Complete"
            safe = _redact(result, key)
            write_json(output, safe)
            write_text(markdown, report(safe))

        save()
        _print_start(result)
        try:
            for task in tasks:
                display_id = _redact(task["id"], key, True)
                print(f"[{len(records) + 1}/{len(tasks)}] {display_id} running", flush=True)
                record = execute_task(task, connection, sandbox_runner)
                records.append(record)
                if record["status"] == "API Error":
                    if reasoning and record["reason"] == "reasoning_effort_rejected":
                        result["stop_reason"] = f"API rejected reasoning_effort={reasoning}"
                    else:
                        result["stop_reason"] = f"API Error on {display_id} ({record['reason']})"
                save()
                _progress(len(records), len(tasks), _redact(record, key), records)
                if "stop_reason" in result:
                    print(f"Stopped: {result['stop_reason']}. Results saved to {output}.", file=sys.stderr)
                    break
        except KeyboardInterrupt:
            save()
            print("Interrupted; completed tasks were saved.", file=sys.stderr)
            return 130
        for name in ("coding", "tool_calling", "overall"):
            score = result["scores"][name]
            value = "N/A"
            if score["percent"] is not None:
                value = f"{score['percent']:.2f}%"
            print(f"{name}: {value} ({score['passed']}/{score['total']}, unresolved {score['unresolved']})")
        performance = result["performance"]
        for name in ("suite_duration_seconds", "api_duration_seconds", "prompt_tokens", "completion_tokens",
                     "reasoning_seconds", "reasoning_seconds_observed", "reasoning_requests_observed",
                     "reasoning_tokens", "reasoning_token_ratio", "total_tokens",
                     "mean_client_tokens_per_second", "mean_server_tokens_per_second"):
            value = performance.get(name)
            if value is None:
                value = "N/A"
            print(f"{name}: {value}")
        if result["status"] != "Complete":
            return 2
        return 0
    except APIError as exc:
        print(f"Error querying /models: {_redact(str(exc), key, True)}", file=sys.stderr)
        return 2
    except (SandboxError, OSError, ValueError, KeyError, TypeError, tomllib.TOMLDecodeError) as exc:
        print(f"Error: {_redact(str(exc), key, True)}", file=sys.stderr)
        return 2
