"""Linux benchmark CLI with isolated execution and atomic results."""

import argparse
import hashlib
import json
import math
import os
import re
import sys
import time
import tomllib
import urllib.parse
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .results import dataset_hash, performance_totals, report, score_details, score_groups, write_json, write_text
from .runner import SYSTEM_PROMPT, execute_task
from .sandbox import SandboxError, ensure_image, run_candidate
from .scoring import MODEL_FAILURES, output_matches


def _sandbox(task, source, dataset, image_id):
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
                            image_id=image_id, memory_mib=task["limits"]["memory_mb"],
                            case_timeout_seconds=task["limits"]["time_seconds"])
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
    """Resolve only the three documented keys, without general expansion."""
    values = {}
    if path.exists():
        values = tomllib.loads(path.read_text(encoding="utf-8"))
    names = {"BENCH_MODEL", "BENCH_BASE_URL", "BENCH_API_KEY"}
    if not isinstance(values, dict) or set(values) - names:
        raise ValueError("config.toml contains unsupported keys")
    defaults = {"BENCH_MODEL": "", "BENCH_BASE_URL": "http://127.0.0.1:8000/v1", "BENCH_API_KEY": ""}
    result = {}
    for name, default in defaults.items():
        value = values.get(name)
        if value is None or value == "$" + name:
            value = os.environ.get(name, default)
        if not isinstance(value, str):
            raise ValueError("config.toml values must be strings")
        result[name] = value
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


def select_tasks(manifest, tasks, suite, language=None, category=None, difficulty=None, task_ids=None):
    if suite != "full":
        selected = manifest.get("suites", {}).get(suite)
        if selected is None:
            raise ValueError("suite is not defined in the dataset")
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


def _slug(value, maximum):
    value = re.sub(r"[^A-Za-z0-9._-]+", "-", value).strip(".-_")
    if not value:
        value = "unnamed"
    return value[:maximum]


def _new_result_paths(directory, model, suite, label):
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    pieces = [stamp, _slug(model, 48), _slug(suite, 16)]
    if label:
        pieces.append(_slug(label, 32))
    for _ in range(100):
        run_id = uuid.uuid4().hex[:12]
        stem = "-".join([*pieces, run_id])
        output = directory / (stem + ".json")
        markdown = directory / (stem + ".md")
        lock = output.with_suffix(".json.lock")
        try:
            fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            continue
        os.close(fd)
        try:
            fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            lock.unlink()
            continue
        except OSError:
            lock.unlink()
            raise
        os.close(fd)
        try:
            fd = os.open(markdown, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            output.unlink()
            lock.unlink()
            continue
        except OSError:
            output.unlink()
            lock.unlink()
            raise
        os.close(fd)
        return output, markdown, run_id, lock
    raise ValueError("could not reserve a unique result name")


def _model_identity(model, base_url, salt):
    payload = json.dumps([model, base_url], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256((salt + "\0" + payload).encode("utf-8")).hexdigest()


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


def main(argv=None):
    parser = argparse.ArgumentParser(prog="llm-coding-bench")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="Run the benchmark")
    run.add_argument("--suite", choices=["smoke", "quick", "full"], default="full")
    run.add_argument("--language")
    run.add_argument("--category")
    run.add_argument("--difficulty", choices=["easy", "medium", "hard"])
    run.add_argument("--task", action="append", dest="task_ids")
    run.add_argument("--repeat", type=int, default=1)
    run.add_argument("--label")
    run.add_argument("--resume", metavar="RESULT_JSON")
    run.add_argument("--dataset", default="benchmarks")
    run.add_argument("--timeout", type=float, default=300)
    run.add_argument("--connect-timeout", type=float, default=10)
    run.add_argument("--read-timeout", type=float, default=30)
    run.add_argument("--retries", type=int, default=2)
    args = parser.parse_args(argv)
    key = os.environ.get("BENCH_API_KEY", "")
    lock = None
    try:
        config = _configuration()
        key = config["BENCH_API_KEY"]
        if "\r" in key or "\n" in key:
            raise ValueError("BENCH_API_KEY must be a valid HTTP header value")
        model = config["BENCH_MODEL"].strip()
        if not model:
            raise ValueError("BENCH_MODEL must be set")
        base_url = config["BENCH_BASE_URL"]
        url = urllib.parse.urlsplit(base_url)
        if url.scheme not in ("http", "https") or not url.hostname or url.username or url.password or url.query or url.fragment:
            raise ValueError("BENCH_BASE_URL must be HTTP(S) without credentials, query, or fragment")
        for value in (args.timeout, args.connect_timeout, args.read_timeout):
            if not math.isfinite(value) or value <= 0:
                raise ValueError("timeouts must be positive finite numbers")
        if args.repeat < 1 or args.retries < 0:
            raise ValueError("repeat must be positive and retries non-negative")
        dataset = Path(args.dataset).resolve()
        manifest, all_tasks = load_dataset(dataset)
        tasks = select_tasks(manifest, all_tasks, args.suite, args.language, args.category,
                             args.difficulty, args.task_ids)
        if not tasks:
            raise ValueError("no tasks match the selected filters")
        fingerprint = dataset_hash(dataset)
        connection = {"model": model, "base_url": base_url, "api_key": key, "timeout": args.timeout,
                      "connect_timeout": args.connect_timeout, "read_timeout": args.read_timeout,
                      "retries": args.retries}
        label = _redact(args.label, key, True)
        safe_model = _redact(model, key, True)
        safe_url = _redact(base_url, key, True)
        directory = Path("results")
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        if args.resume:
            output = Path(args.resume).resolve()
            if output.parent != directory.resolve() or output.suffix != ".json" or not output.is_file():
                raise ValueError("resume must name a JSON result inside results/")
            markdown = output.with_suffix(".md")
            lock_path = output.with_suffix(".json.lock")
            try:
                fd = os.open(lock_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                raise ValueError("another resume is active or its lock requires cleanup") from None
            os.close(fd)
            lock = lock_path
            previous = json.loads(output.read_text(encoding="utf-8"))
            run_id = previous["run_id"]
        else:
            previous = None
        salt = uuid.uuid4().hex
        if previous is not None:
            salt = previous["model"]["identity_salt"]
        identity = _model_identity(model, base_url, salt)
        if previous is None:
            output, markdown, run_id, lock = _new_result_paths(directory, safe_model, args.suite, label)
        policy = {"stream": True, "timeout": args.timeout, "connect_timeout": args.connect_timeout,
                  "read_timeout": args.read_timeout, "retries": args.retries}
        result = {"schema_version": "2.0", "benchmark_version": __version__, "run_id": run_id,
                  "dataset": {"version": manifest["version"], "sha256": fingerprint,
                              "suite": args.suite, "task_ids": [task["id"] for task in tasks]},
                  "repeat": args.repeat, "label": label,
                  "started_at": datetime.now(timezone.utc).isoformat(),
                  "model": {"id": safe_model, "base_url": safe_url, "identity_salt": salt,
                            "identity_sha256": identity, "request_parameters": {"stream": True}},
                  "request_policy": policy, "system_prompt": SYSTEM_PROMPT,
                  "environment": {"docker": None}, "tasks": []}
        runs = [(task, index) for index in range(args.repeat) for task in tasks]
        records = []
        previous_duration = 0.0
        if previous is not None:
            for field in ("schema_version", "benchmark_version", "dataset", "repeat", "request_policy", "system_prompt"):
                if previous.get(field) != result[field]:
                    raise ValueError(f"resume configuration mismatch: {field}")
            if previous.get("model", {}).get("identity_sha256") != identity:
                raise ValueError("resume configuration mismatch: model or API address")
            result["model"] = previous["model"]
            if label is not None and label != previous.get("label"):
                raise ValueError("resume configuration mismatch: label")
            result["label"] = previous.get("label")
            saved = previous["tasks"]
            if len(saved) != len(runs):
                raise ValueError("resume task count mismatch")
            pending_seen = False
            for saved_task, (expected, index) in zip(saved, runs):
                if (saved_task.get("id") != expected["id"] or saved_task.get("version") != expected["version"]
                        or saved_task.get("repeat_index") != index):
                    raise ValueError("resume task identity mismatch")
                if saved_task.get("status") == "Skipped" and saved_task.get("reason") == "not_started":
                    pending_seen = True
                elif pending_seen or saved_task.get("status") not in MODEL_FAILURES | {"Passed", "Unsupported", "Infrastructure Error", "API Error"}:
                    raise ValueError("invalid resume task sequence")
                else:
                    records.append(saved_task)
            result["started_at"] = previous["started_at"]
            previous_duration = previous.get("performance", {}).get("suite_duration_seconds", 0) or 0
            previous_image = previous.get("environment", {}).get("docker")
            if previous_image is not None:
                try:
                    image = ensure_image()
                except SandboxError as exc:
                    raise ValueError("cannot verify resume Docker environment") from exc
                if image != previous_image:
                    raise ValueError("resume Docker environment mismatch")
                result["environment"]["docker"] = image
        started = time.monotonic()

        def sandbox_runner(task, source):
            image = result["environment"]["docker"]
            if image is None:
                try:
                    image = ensure_image()
                except SandboxError as exc:
                    return {"status": "Infrastructure Error", "reason": "docker_unavailable", "error": str(exc)}
                result["environment"]["docker"] = image
            return _sandbox(task, source, dataset, image["image_id"])

        def save():
            pending = [{"id": task["id"], "version": task["version"], "kind": task["kind"],
                        "language": task["language"], "category": task["category"], "difficulty": task["difficulty"],
                        "repeat_index": index, "status": "Skipped", "reason": "not_started"}
                       for task, index in runs[len(records):]]
            result["tasks"] = records + pending
            result["scores"] = score_groups(result["tasks"])
            result["details"] = score_details(result["tasks"], args.repeat)
            result["performance"] = performance_totals(result["tasks"])
            result["performance"]["suite_duration_seconds"] = previous_duration + time.monotonic() - started
            safe = _redact(result, key)
            write_json(output, safe)
            write_text(markdown, report(safe))

        save()
        try:
            for task, index in runs[len(records):]:
                display_id = _redact(task["id"], key, True)
                print(f"[{len(records) + 1}/{len(runs)}] {display_id} running", flush=True)
                record = execute_task(task, connection, sandbox_runner)
                record["repeat_index"] = index
                records.append(record)
                save()
                _progress(len(records), len(runs), _redact(record, key), records)
        except KeyboardInterrupt:
            save()
            print("Interrupted; completed tasks were saved.", file=sys.stderr)
            return 130
        summary = result["scores"]
        for name in ("coding", "tool_calling", "overall"):
            score = summary[name]
            value = "N/A"
            if score["percent"] is not None:
                value = f"{score['percent']:.2f}%"
            print(f"{name}: {value} ({score['passed']}/{score['total']}, unresolved {score['unresolved']})")
        if any(record["status"] in {"Unsupported", "Infrastructure Error", "API Error"} for record in records):
            return 2
        return 0
    except (OSError, ValueError, KeyError, TypeError, tomllib.TOMLDecodeError) as exc:
        print(f"Error: {_redact(str(exc), key, True)}", file=sys.stderr)
        return 2
    finally:
        if lock is not None:
            lock.unlink(missing_ok=True)
