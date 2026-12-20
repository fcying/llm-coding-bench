"""Private turn handler for the agent-bench skill. No model API or exported dataset."""

import argparse
import json
import re
import sys
import tempfile
from datetime import datetime
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(_ROOT / "src"))

from llm_coding_bench import __version__
from llm_coding_bench.cli import _sandbox, load_dataset, prepare_environment
from llm_coding_bench.results import (
    dataset_hash,
    report,
    score_details,
    score_groups,
    write_json,
    write_text,
)
from llm_coding_bench.runner import SYSTEM_PROMPT, _json_value, execute_task
from llm_coding_bench.sandbox import SandboxError, ensure_image
from llm_coding_bench.scoring import UNRESOLVED
from llm_coding_bench.workspace import project_tmp

_RESULTS = Path("results/agent")


def _public_prompt(task, history):
    # Only the question, public schemas and previously earned results go to the agent.
    prompt = SYSTEM_PROMPT + "\n\n" + task["prompt"]
    if task["kind"] != "tool":
        return prompt
    context = {"tools": task["tool"]["schemas"], "history": history}
    return (prompt + '\n\nTo request simulated tools, return a nonempty JSON array of '
            '{"name":"tool_name","arguments":{...}} objects. One array is one parallel batch. '
            'For the final answer return only the JSON object requested by the task.\n'
            + json.dumps(context, ensure_ascii=False))


def _message(text, turn, tools):
    message = {"role": "assistant", "content": text}
    if not tools or not text.lstrip().startswith("["):
        return message
    try:
        batch = _json_value(text)
    except (ValueError, RecursionError):
        return message
    if not isinstance(batch, list) or not batch:
        return message
    calls = []
    for pos, item in enumerate(batch):
        if not isinstance(item, dict) or set(item) != {"name", "arguments"} or not isinstance(item["arguments"], dict):
            return message
        function = {"name": item["name"], "arguments": json.dumps(item["arguments"])}
        calls.append({"type": "function", "id": f"{turn}-{pos}", "function": function})
    return {"role": "assistant", "content": None, "tool_calls": calls}


class _NextTurn(Exception):
    def __init__(self, history):
        self.history = history


def _grade(task, answers, dataset, environment):
    # Replay only this task. The agent works between invocations, outside all request deadlines.
    replies = iter(enumerate(answers, 1))

    def answer(_url, _key, payload, _timeout, _retries):
        try:
            turn, text = next(replies)
        except StopIteration:
            raise _NextTurn(payload["messages"][2:]) from None
        message = _message(text, turn, task["kind"] == "tool")
        return {"response": {"choices": [{"message": message}]}, "duration_seconds": 0, "attempts": 1}

    def sandbox(question, source):
        if "native" in environment:
            return _sandbox(question, source, dataset, native=True)
        if environment["docker"] is None:
            try:
                environment["docker"] = ensure_image()
            except SandboxError as exc:
                return {"status": "Infrastructure Error", "reason": "docker_unavailable", "error": str(exc)}
        return _sandbox(question, source, dataset, environment["docker"]["image_id"])

    local = {"model": "agent", "base_url": "", "api_key": ""}
    record = execute_task(task, local, sandbox, request=answer)
    # Local replay is not a measurement of model usage or latency.
    del record["requests"], record["responses"], record["metrics"]
    record["agent_turns"] = len(answers)
    return record


def _start(tasks, dataset_info, agent, model, context_mode, native):
    environment = prepare_environment(tasks, native)
    now = datetime.now().astimezone()
    prefix = now.strftime("%Y%m%d_%H%M%S_")
    if native:
        prefix = "native_" + prefix
    _RESULTS.mkdir(parents=True, exist_ok=True, mode=0o700)
    folder = Path(tempfile.mkdtemp(prefix=prefix, dir=_RESULTS))
    records = []
    for task in tasks:
        pending = {k: task[k] for k in ("id", "version", "kind", "language", "category", "difficulty")}
        pending.update(status="Skipped", reason="not_started")
        records.append(pending)
    result = {"benchmark_version": __version__, "agent": agent, "model": {"id": model},
              "context_mode": context_mode, "mode": "full", "started_at": now.isoformat(), "dataset": dataset_info,
              "environment": environment, "status": "Incomplete", "tasks": records,
              "completed": 0, "pending_answers": []}
    return folder, result


def _save(folder, result):
    records = result["tasks"]
    result["scores"] = score_groups(records)
    result["details"] = score_details(records)
    elapsed = datetime.now().astimezone() - datetime.fromisoformat(result["started_at"])
    result["performance"] = {"suite_duration_seconds": elapsed.total_seconds(),
                             "agent_turns": sum(t.get("agent_turns", 0) for t in records) + len(result["pending_answers"]),
                             "tool_calls": sum(len(t.get("tool_calls", [])) for t in records)}
    write_json(folder / "report.json", result)
    write_text(folder / "report.md", report(result))


def _answer_file(folder, result):
    return project_tmp() / f"answer-{folder.name}-{result['completed'] + 1}-{len(result['pending_answers']) + 1}.txt"


def step(session=None, *, dataset=_ROOT / "benchmarks", agent=None, model=None, context_mode=None, native=False):
    if session is not None and (native or any(value is not None for value in (agent, model, context_mode))):
        raise ValueError("Execution mode and agent metadata can only be set when starting a session")
    manifest, tasks = load_dataset(dataset)
    dataset_info = {"version": manifest["version"], "sha256": dataset_hash(dataset),
                    "task_ids": [task["id"] for task in tasks]}
    history = []
    answer_file = None
    if session is None:
        folder, result = _start(tasks, dataset_info, agent, model, context_mode, native)
    else:
        if not re.fullmatch(r"(?:native_)?[0-9]{8}_[0-9]{6}_[A-Za-z0-9_-]+", session):
            raise ValueError("Invalid session ID")
        folder = _RESULTS / session
        if folder.is_symlink():
            raise ValueError("Invalid session folder")
        result = json.loads((folder / "report.json").read_text(encoding="utf-8"))
        if session.startswith("native_") != ("native" in result["environment"]):
            raise ValueError("Execution mode changed during the run")
        if result["dataset"] != dataset_info:
            raise ValueError("Dataset changed during the run")
        if result["status"] == "Complete" or "stop_reason" in result:
            raise ValueError("Session already finished")
        index = result["completed"]
        answer_file = _answer_file(folder, result)
        if answer_file.is_symlink() or not answer_file.is_file():
            raise ValueError(f"Expected answer file: {answer_file}")
        answers = result["pending_answers"]
        answers.append(answer_file.read_text(encoding="utf-8-sig"))
        try:
            record = _grade(tasks[index], answers, dataset, result["environment"])
        except _NextTurn as turn:
            history = turn.history
        else:
            result["tasks"][index] = record
            result["pending_answers"] = []
            result["completed"] += 1
            if record["status"] in UNRESOLVED:
                result["stop_reason"] = f"{record['id']}: {record['reason']}"
            elif result["completed"] == len(tasks):
                result["status"] = "Complete"

    _save(folder, result)
    if answer_file is not None:
        answer_file.unlink(missing_ok=True)
    if result["status"] == "Complete" or "stop_reason" in result:
        return {"done": True, "status": result["status"], "scores": result["scores"],
                "agent": result["agent"], "model": result["model"], "context_mode": result.get("context_mode"),
                "stop_reason": result.get("stop_reason"), "json": str(folder / "report.json"),
                "markdown": str(folder / "report.md")}
    task = tasks[result["completed"]]
    return {"done": False, "session": folder.name, "task": task["id"],
            "progress": f"{result['completed'] + 1}/{len(tasks)}", "prompt": _public_prompt(task, history),
            "answer_file": str(_answer_file(folder, result))}


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("session", nargs="?")
    parser.add_argument("--agent")
    parser.add_argument("-n", "--native", action="store_true", help="Execute answers on the host without Docker isolation")
    parser.add_argument("--model")
    parser.add_argument("--context-mode", choices=("shared", "isolated"))
    args = parser.parse_args()
    try:
        response = step(args.session, agent=args.agent, model=args.model, context_mode=args.context_mode,
                        native=args.native)
    except (SandboxError, OSError, ValueError, KeyError, TypeError) as exc:
        raise SystemExit(f"Agent benchmark error: {exc}") from None
    print(json.dumps(response))
    if response.get("status") == "Incomplete":
        raise SystemExit(2)


if __name__ == "__main__":
    main()
