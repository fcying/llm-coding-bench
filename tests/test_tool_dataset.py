"""Exercise the versioned tool scenarios through the real conversation scorer."""

import json
import unittest
from itertools import permutations, product
from pathlib import Path

from llm_coding_bench.runner import SYSTEM_PROMPT, execute_task

TASKS = json.loads((Path(__file__).resolve().parents[1] / "benchmarks/tools/tasks.json").read_text(encoding="utf-8"))


def replay(task, rounds, finish, choices=None):
    fixtures = {step["id"]: step for step in task["tool"]["fixtures"]}
    if choices:
        fixtures.update(choices)
    replies = []
    expected = []
    for index, group in enumerate(rounds):
        calls = []
        for pos, step_id in enumerate(group):
            fixture = fixtures[step_id]
            call_id = f"{index}-{pos}"
            function = {"name": fixture["name"], "arguments": json.dumps(fixture["arguments"])}
            calls.append({"id": call_id, "type": "function", "function": function})
            expected.append((call_id, fixture["result"]))
        replies.append({"role": "assistant", "content": None, "tool_calls": calls})
    replies.append({"role": "assistant", "content": json.dumps(finish)})
    messages = iter(replies)

    def request(base_url, key, payload, timeout, retries):
        return {"response": {"choices": [{"message": next(messages)}]}, "duration_seconds": 0.1,
                "first_content_seconds": None, "attempts": 1}

    result = execute_task(task, {"model": "test", "api_key": "", "base_url": ""}, request=request)
    return result, expected


def schedules(steps, done=frozenset(), *, goals=None, budget=None):
    """Enumerate ordered batches. Dependencies must finish in an earlier batch."""
    if goals is None:
        goals = steps.keys()
    if budget is None:
        budget = len(steps)
    if done.issuperset(goals):
        yield []
    ready = [key for key, step in steps.items() if key not in done and done.issuperset(step["requires"])
             and (not step.get("requires_any") or done.intersection(step["requires_any"]))]
    for size in range(1, min(len(ready), budget - len(done)) + 1):
        for batch in permutations(ready, size):
            groups = {steps[key]["parallel"] for key in batch if "parallel" in steps[key]}
            if any(step.get("parallel") in groups and key not in batch for key, step in steps.items()):
                continue
            for rest in schedules(steps, done.union(batch), goals=goals, budget=budget):
                yield [list(batch), *rest]


def valid_paths(tool):
    steps = {step["id"]: step for step in tool["fixtures"]}
    return schedules(steps, goals=tool.get("goals"), budget=tool["max_calls"])


def path_to(tool, step_id):
    if "goals" not in tool:
        return tool["reference_transcript"]
    return next(path for path in valid_paths(tool) if any(step_id in batch for batch in path))


def closure(roots, dependencies):
    reached = set(roots)
    pending = list(reached)
    while pending:
        node = pending.pop()
        for target in dependencies.get(node, []):
            if target not in reached:
                reached.add(target)
                pending.append(target)
    return reached


class ToolDatasetTests(unittest.TestCase):
    def test_schemas_and_call_dependencies(self):
        scenarios = [task["tool"]["scenario"] for task in TASKS]
        self.assertCountEqual(scenarios, ["basic", "code_search", "dependencies", "recovery", "repair"] * 2)
        types = {"integer": int, "boolean": bool, "string": str, "object": dict, "array": list}
        for task in TASKS:
            with self.subTest(task=task["id"]):
                tool = task["tool"]
                schemas = {s["function"]["name"]: s["function"]["parameters"] for s in tool["schemas"]}
                self.assertEqual(len(schemas), len(tool["schemas"]))
                ids = {step["id"] for step in tool["fixtures"]}
                self.assertEqual(len(ids), len(tool["fixtures"]))
                if "goals" in tool:
                    self.assertTrue(set(tool["goals"]) <= ids)
                    self.assertTrue(tool["goals"])
                    routes = {frozenset(key for batch in path for key in batch) for path in valid_paths(tool)}
                    self.assertEqual(set().union(*routes), ids)
                    self.assertGreaterEqual(sum(not any(other < route for other in routes) for route in routes), 2)
                else:
                    self.assertEqual(len(ids), tool["max_calls"])
                    self.assertCountEqual([key for group in tool["reference_transcript"] for key in group], ids)
                for step in tool["fixtures"]:
                    self.assertTrue(set(step["requires"]) <= ids - {step["id"]})
                    self.assertTrue(set(step.get("requires_any", [])) <= ids - {step["id"]})
                    for option in [step, *step.get("alternatives", [])]:
                        schema = schemas[option["name"]]
                        args = option["arguments"]
                        self.assertTrue(set(schema["required"]) <= args.keys() <= schema["properties"].keys())
                        for key, value in args.items():
                            spec = schema["properties"][key]
                            self.assertIs(type(value), types[spec["type"]])
                            if "enum" in spec:
                                self.assertIn(value, spec["enum"])
                            if "minimum" in spec:
                                self.assertGreaterEqual(value, spec["minimum"])
                            if "maximum" in spec:
                                self.assertLessEqual(value, spec["maximum"])

    def assert_valid(self, task, rounds, choices=None):
        tool = task["tool"]
        result, expected = replay(task, rounds, tool["finish"], choices)
        self.assertEqual(result["status"], "Passed", result.get("reason"))
        self.assertTrue(result["tool_metrics"]["task_completed"])
        self.assertEqual(result["metrics"]["request_count"], len(rounds) + 1)
        self.assertEqual(result["conversation"][:2], [{"role": "system", "content": SYSTEM_PROMPT},
                                                       {"role": "user", "content": task["prompt"]}])
        returned = [(m["tool_call_id"], json.loads(m["content"])) for m in result["conversation"] if m["role"] == "tool"]
        self.assertEqual(returned, expected)
        errors = sum("error" in data for _, data in expected)
        self.assertEqual(result["tool_metrics"]["successful_calls"], len(expected) - errors)

    def test_all_reference_paths_and_equivalent_calls(self):
        flexible_batching = False
        for task in TASKS:
            with self.subTest(task=task["id"]):
                tool = task["tool"]
                steps = {step["id"]: step for step in tool["fixtures"]}
                variants = [[step, *step.get("alternatives", [])] for step in steps.values()]
                paths = list(valid_paths(tool))
                self.assertIn(tool["reference_transcript"], paths)
                if len({len(path) for path in paths}) > 1:
                    flexible_batching = True
                for path in paths:
                    for options in product(*variants):
                        self.assert_valid(task, path, dict(zip(steps, options)))
        self.assertTrue(flexible_batching, "No task exercises independent optional batching")

    def test_change_gate_propagates_required_and_advisory_paths_separately(self):
        task = next(t for t in TASKS if t["id"] == "tool-change-gate")
        tool = task["tool"]
        steps = {step["id"]: step for step in tool["fixtures"]}
        diff = steps["diff"]["result"]
        policy = steps["rules"]["result"]
        selected, required = set(), set()
        for change in diff["files"]:
            for path in {change["path"], change.get("old_path", change["path"])}:
                modes = {r["suite"]: r["mode"] for r in policy["rules"] if path.startswith(r["prefix"])}
                selected.update(s for s, mode in modes.items() if mode != "skip")
                required.update(s for s, mode in modes.items() if mode == "required")
        checks = steps["checks"]
        suites = closure(selected, policy["prerequisites"])
        mandatory = closure(required, policy["prerequisites"])
        self.assertEqual(checks["arguments"], {"commit": diff["head"], "suites": sorted(suites)})
        attempts = sorted(checks["result"]["attempts"], key=lambda row: row["attempt"])
        exits = {row["suite"]: row["exit_code"] for row in attempts}
        self.assertEqual(exits.keys(), suites)
        failed = {s for s in suites if exits[s] != 0}
        blocking = failed & mandatory
        self.assertEqual(tool["finish"], {"head": diff["head"], "failed": sorted(failed),
                                          "blocking": sorted(blocking), "mergeable": not blocking})
        # A direct-only batch and a batch without advisory prerequisites are both incomplete.
        for incomplete in (selected, selected | mandatory):
            args = dict(checks["arguments"], suites=sorted(incomplete))
            result, _ = replay(task, tool["reference_transcript"], tool["finish"],
                               {"checks": dict(checks, arguments=args)})
            self.assertEqual(result["reason"], "unexpected_tool_call")

    def test_rebase_uses_lexicographically_first_valid_order_at_each_snapshot(self):
        tool = next(t["tool"] for t in TASKS if t["id"] == "tool-rebase-ci")
        steps = {step["id"]: step for step in tool["fixtures"]}
        current = steps["conflict"]["result"]["error"]["current_snapshot"]
        for key in ("refresh", "regraph"):
            self.assertEqual(steps[key]["arguments"]["snapshot"], current)
        for file_id, graph_id, write_id in (("file", "graph", "conflict"), ("refresh", "regraph", "retry")):
            config = steps[file_id]["result"]
            graph = steps[graph_id]["result"]
            runtime = {p["name"]: p["runtime"] for p in graph["packages"]}
            roots = set(config["pinned"])
            for package in graph["packages"]:
                if not package["disabled"] and closure([package["name"]], runtime).intersection(graph["changed"]):
                    roots.add(package["job"])
            needs = config["needs"]
            jobs = closure(roots, needs)
            # Enumerate the small fixture instead of reproducing the ready-queue algorithm.
            order = next(seq for seq in permutations(sorted(jobs))
                         if all(seq.index(dep) < seq.index(job) for job in jobs for dep in needs.get(job, [])))
            write = steps[write_id]["arguments"]
            self.assertEqual(write["version"], config["version"])
            self.assertEqual(write["jobs"], list(order))
        replaced = set(steps["refresh"]["result"]["generated"])
        written = steps["retry"]["arguments"]["jobs"]
        self.assertEqual(tool["finish"]["jobs"], written)
        self.assertEqual(tool["finish"]["added"], sorted(set(written) - replaced))
        self.assertEqual(tool["finish"]["removed"], sorted(replaced - set(written)))

    def test_invalid_calls_and_missing_dependencies(self):
        for task in TASKS:
            tool = task["tool"]
            for step in tool["fixtures"]:
                key = step["id"]
                rounds = path_to(tool, key)
                with self.subTest(task=task["id"], step=key):
                    bad_args = dict(step["arguments"])
                    field = next(iter(bad_args))
                    bad_args[field] = "unknown-value"
                    for invalid in (dict(step, name="unknown_tool"), dict(step, arguments=bad_args)):
                        result, _ = replay(task, rounds, tool["finish"], {key: invalid})
                        self.assertEqual(result["reason"], "unexpected_tool_call")
                    for dependency in step["requires"]:
                        incomplete = [[k for k in batch if k != dependency] for batch in rounds]
                        result, _ = replay(task, [batch for batch in incomplete if batch], tool["finish"])
                        self.assertIn(result["reason"], {"unexpected_tool_call", "invalid_tool_sequence"})

    def test_dependent_calls_cannot_consume_sibling_results(self):
        for task in TASKS:
            tool = task["tool"]
            for step in tool["fixtures"]:
                rounds = path_to(tool, step["id"])
                for dependency in step["requires"]:
                    with self.subTest(task=task["id"], step=step["id"], dependency=dependency):
                        moved = []
                        for batch in rounds:
                            group = [key for key in batch if key != step["id"]]
                            if dependency in group:
                                group.append(step["id"])
                            if group:
                                moved.append(group)
                        result, _ = replay(task, moved, tool["finish"])
                        self.assertIn(result["reason"], {"unexpected_tool_call", "invalid_tool_sequence"})

    def test_investigation_requires_prior_evidence_not_a_sibling_or_guessed_finish(self):
        for task in TASKS:
            tool = task["tool"]
            if "goals" not in tool:
                continue
            for step in tool["fixtures"]:
                if not step.get("requires_any"):
                    continue
                rounds = path_to(tool, step["id"])
                first = next(i for i, batch in enumerate(rounds) if set(batch).intersection(step["requires_any"]))
                result, _ = replay(task, rounds[:first], tool["finish"])
                self.assertEqual(result["reason"], "incorrect_tool_result")
                premature = rounds[:first] + [rounds[first] + [step["id"]]]
                result, _ = replay(task, premature, tool["finish"])
                self.assertEqual(result["reason"], "unexpected_tool_call")

    def test_required_parallel_groups_cannot_be_split(self):
        for task in TASKS:
            tool = task["tool"]
            rounds = tool["reference_transcript"]
            for step in tool["fixtures"]:
                if "parallel" not in step:
                    continue
                with self.subTest(task=task["id"], step=step["id"]):
                    split = []
                    for batch in rounds:
                        if step["id"] in batch:
                            split.append([step["id"]])
                            batch = [key for key in batch if key != step["id"]]
                        split.append(batch)
                    result, _ = replay(task, split, tool["finish"])
                    self.assertEqual(result["reason"], "invalid_tool_sequence")

    def test_faulty_paths_and_inconsistent_or_premature_answers(self):
        for task in TASKS:
            with self.subTest(task=task["id"]):
                tool = task["tool"]
                self.assertGreaterEqual(len(tool["faulty_transcripts"]), 2)
                for faulty in tool["faulty_transcripts"]:
                    result, _ = replay(task, faulty["rounds"], faulty["finish"])
                    self.assertEqual(result["status"], "Failed", faulty["description"])
                wrong = dict(tool["finish"])
                field = next(key for key, value in wrong.items() if isinstance(value, str))
                wrong[field] += "-wrong"
                for rounds, finish in ((tool["reference_transcript"][:-1], tool["finish"]),
                                       (tool["reference_transcript"], wrong),
                                       (tool["reference_transcript"], {})):
                    result, _ = replay(task, rounds, finish)
                    self.assertEqual(result["reason"], "incorrect_tool_result")
