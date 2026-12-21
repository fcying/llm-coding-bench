"""Exercise the skill's local turn protocol without requesting model completions."""

import contextlib
import io
import json
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from llm_coding_bench.cli import load_dataset

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".agents/skills/agent-bench/scripts/bench.py"


class AgentSkillTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _, tasks = load_dataset(ROOT / "benchmarks")
        cls.tasks = {t["id"]: t for t in tasks}
        helper = runpy.run_path(str(SCRIPT))
        cls.step = staticmethod(helper["step"])
        cls.helper_main = staticmethod(helper["main"])

    def setUp(self):
        work = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(contextlib.chdir(work))
        Path("config.toml").write_text("invalid API config", encoding="utf-8")

    def start_command(self, *args):
        with patch("llm_coding_bench.cli.check_docker"), patch.object(sys, "argv", [str(SCRIPT), *args]), \
                contextlib.redirect_stdout(io.StringIO()) as stdout:
            self.helper_main()
        return json.loads(stdout.getvalue())

    def start_sample(self, *ids, native=False):
        self.dataset = Path("benchmarks").resolve()
        self.dataset.mkdir()
        tasks = [self.tasks[key] for key in ids]
        for task in tasks:
            if task["kind"] == "coding":
                path = Path(task["vectors"])
            elif task["kind"] == "test_generation":
                path = Path(task["test_generation"]["harness"])
            else:
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes((ROOT / path).read_bytes())
        (self.dataset / "manifest.json").write_text(json.dumps({"version": "sample", "tasks": tasks}), encoding="utf-8")
        return self.step(dataset=self.dataset, native=native)

    def submit(self, turn, text):
        path = Path(turn["answer_file"])
        path.write_text(text, encoding="utf-8")
        response = self.step(turn["session"], dataset=self.dataset)
        self.assertFalse(path.exists())
        return response

    def test_start_has_one_public_prompt_and_no_export(self):
        command = [sys.executable, str(SCRIPT)]
        turn = self.start_command()
        self.assertEqual(turn["progress"], "1/40")
        self.assertIn(self.tasks[turn["task"]]["prompt"], turn["prompt"])
        self.assertNotIn('"mutations"', turn["prompt"])
        self.assertFalse(Path("out").exists())
        Path(turn["answer_file"]).write_text("```unclosed", encoding="utf-8")
        following = json.loads(subprocess.check_output([*command, turn["session"]], timeout=10))
        self.assertEqual(following["progress"], "2/40")
        self.assertNotEqual(turn["task"], following["task"])
        self.assertEqual(turn["session"], following["session"])

    def test_solver_metadata_survives_submissions_and_cannot_be_replaced(self):
        command = [sys.executable, str(SCRIPT)]
        for mode in ("isolated", "shared"):
            with self.subTest(mode=mode):
                args = ["--agent", "example-agent", "--model", "org/solver", "--context-mode", mode]
                turn = self.start_command(*args)
                answer = Path(turn["answer_file"])
                answer.write_text("```unclosed", encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "only be set when starting"):
                    self.step(turn["session"], model="different")
                subprocess.check_output([*command, turn["session"]], timeout=10)
                folder = Path("results/agent") / turn["session"]
                saved = json.loads((folder / "report.json").read_text(encoding="utf-8"))
                self.assertEqual(saved["agent"], "example-agent")
                self.assertEqual(saved["model"]["id"], "org/solver")
                self.assertEqual(saved["context_mode"], mode)
                text = (folder / "report.md").read_text(encoding="utf-8")
                self.assertIn("Agent: `example-agent`", text)
                self.assertIn("Model: `org/solver`", text)
                self.assertIn(f"Context mode: `{mode}`", text)

    def test_tool_turn_then_review_and_diagnosis_generate_one_report(self):
        turn = self.start_sample("tool-build-status", "python-review-overlay", "python-batch-recovery")
        self.assertNotIn("00ea19c", turn["prompt"])
        self.assertNotIn('"fixtures":', turn["prompt"])
        checkpoint = Path("results/agent") / turn["session"] / "report.json"
        saved = json.loads(checkpoint.read_text(encoding="utf-8"))
        saved["started_at"] = "2000-01-01T00:00:00+00:00"
        checkpoint.write_text(json.dumps(saved), encoding="utf-8")
        followup = self.submit(turn, '[{"name":"build_status","arguments":{"build":"B-0042"}}]')
        self.assertEqual(followup["progress"], "1/3")
        self.assertIn("00ea19c", followup["prompt"])
        self.assertNotIn('"finish":', followup["prompt"])
        review = self.submit(followup, '{"build":"B-0042","commit":"00ea19c","exit_code":2,"passed":false}')
        self.assertEqual(review["progress"], "2/3")
        self.assertNotIn("00ea19c", review["prompt"])
        self.assertNotIn("answer_ids", review["prompt"])
        correct = self.tasks[review["task"]]["review"]["answer_ids"]
        diagnosis = self.submit(review, json.dumps({"selected_ids": correct}))
        self.assertEqual(diagnosis["progress"], "3/3")
        summary = self.submit(diagnosis, '{}')
        self.assertTrue(summary["done"])
        self.assertEqual(summary["status"], "Complete")
        self.assertEqual(summary["scores"]["overall"]["passed"], 2)
        self.assertIsNone(summary["agent"])
        self.assertIsNone(summary["model"]["id"])
        self.assertIsNone(summary["context_mode"])
        result = json.loads(Path(summary["json"]).read_text(encoding="utf-8"))
        self.assertEqual(result["performance"]["agent_turns"], 4)
        self.assertEqual(result["performance"]["tool_calls"], 1)
        self.assertEqual([t["status"] for t in result["tasks"]], ["Passed", "Passed", "Failed"])
        text = Path(summary["markdown"]).read_text(encoding="utf-8")
        self.assertIn("66.67% (2/3)", text)
        self.assertIn("Agent: `N/A`", text)
        self.assertIn("Model: `N/A`", text)
        self.assertIn("Context mode: `N/A`", text)
        self.assertNotIn("API duration", text)
        self.assertIn("| Agent turns | 4 |", text)
        self.assertIn("| tool-build-status | Passed | - | 2 |", text)
        with self.assertRaisesRegex(ValueError, "finished"):
            self.step(turn["session"], dataset=self.dataset)

    def test_agent_start_cleans_scratch_but_followups_do_not(self):
        root = Path.cwd() / "tmp"
        root.mkdir()
        marker = root / "leftover"
        marker.write_text("old")
        with patch("llm_coding_bench.workspace._ROOT", root):
            turn = self.start_sample("tool-build-status")
            self.assertFalse(marker.exists())
            self.assertEqual(Path(turn["answer_file"]).parent, root)
            marker.write_text("active")
            response = self.submit(turn, '[{"name":"build_status","arguments":{"build":"B-0042"}}]')
            self.assertEqual(marker.read_text(), "active")
            self.assertEqual(Path(response["answer_file"]).parent, root)

    def test_wrong_call_is_final_without_leaking_a_tool_result(self):
        turn = self.start_sample("tool-build-status")
        summary = self.submit(turn, '[{"name":"build_status","arguments":{"build":"other"}}]')
        self.assertTrue(summary["done"])
        self.assertEqual(summary["scores"]["overall"]["percent"], 0)
        self.assertNotIn("00ea19c", json.dumps(summary))
        self.assertIn("Unexpected tool call", Path(summary["markdown"]).read_text(encoding="utf-8"))

    def test_parallel_and_sequential_tools(self):
        tools = [t for t in self.tasks.values() if t["kind"] == "tool"]
        turn = self.start_sample(*(task["id"] for task in tools))
        for task in tools:
            tool = task["tool"]
            fixtures = {node["id"]: node for node in tool["fixtures"]}
            for group in tool["reference_transcript"]:
                batch = [{"name": fixtures[key]["name"], "arguments": fixtures[key]["arguments"]}
                         for key in reversed(group)]
                turn = self.submit(turn, json.dumps(batch))
                self.assertEqual(turn["task"], task["id"])
            turn = self.submit(turn, json.dumps(tool["finish"]))
        self.assertTrue(turn["done"])
        self.assertEqual(turn["scores"]["tool_calling"]["percent"], 100)

    def test_missing_answer_or_changed_dataset_does_not_advance(self):
        turn = self.start_sample("python-review-overlay")
        with self.assertRaisesRegex(ValueError, "Expected answer file"):
            self.step(turn["session"], dataset=self.dataset)
        (self.dataset / "change").touch()
        with self.assertRaisesRegex(ValueError, "Dataset changed"):
            self.step(turn["session"], dataset=self.dataset)
        with self.assertRaisesRegex(ValueError, "Invalid session"):
            self.step("../outside", dataset=self.dataset)

    def test_native_session_grades_without_docker_and_rejects_mode_changes(self):
        turn = self.start_sample("python-log-level", native=True)
        with self.assertRaisesRegex(ValueError, "only be set when starting"):
            self.step(turn["session"], dataset=self.dataset, native=True)
        summary = self.submit(turn, (ROOT / "benchmarks/python/log-level/reference.py").read_text(encoding="utf-8"))
        result = json.loads(Path(summary["json"]).read_text(encoding="utf-8"))
        self.assertEqual(result["tasks"][0]["status"], "Passed")
        self.assertIn("python", result["environment"]["native"]["toolchains"])
        self.assertIsNone(result["environment"]["docker"])

    def test_native_project_and_generated_regressions(self):
        python = [task for task in self.tasks.values() if task["language"] == "Python"]
        project = next(task for task in python if "project" in task)
        design = next(task for task in python if task["kind"] == "test_generation")
        turn = self.start_sample(project["id"], design["id"], native=True)
        fixed = json.loads((ROOT / project["reference"]).read_text(encoding="utf-8"))
        turn = self.submit(turn, json.dumps(dict(reversed(fixed.items()))))
        self.assertNotIn("\"mutants\":", turn["prompt"])
        answer = design["test_generation"]["answer"]
        summary = self.submit(turn, json.dumps(answer))
        self.assertEqual(summary["scores"]["overall"]["passed"], 2)
        report = Path(summary["markdown"]).read_text(encoding="utf-8")
        self.assertIn("Test mutants detected | 100.00% (6/6)", report)

    def test_unavailable_tools_stop_before_session(self):
        # Windows can find docker.exe in system directories even with an empty PATH.
        with (patch("llm_coding_bench.native.shutil.which", return_value=None),
              patch("llm_coding_bench.sandbox.subprocess.run", side_effect=FileNotFoundError),
              patch("llm_coding_bench.workspace._ROOT", Path.cwd() / "tmp")):
            for args, missing in ((["-n"], ["gcc", "go"]), (["--native"], ["gcc", "go"]), ([], ["Docker CLI not found"])):
                with self.subTest(args=args), patch.object(sys, "argv", [str(SCRIPT), *args]):
                    with self.assertRaisesRegex(SystemExit, "Agent benchmark error:") as error:
                        self.helper_main()
                    for name in missing:
                        self.assertIn(name, str(error.exception))
                    self.assertFalse(Path("results").exists())

    @unittest.skipUnless(os.environ.get("LCB_DOCKER_INTEGRATION") == "1", "Requires real Docker")
    def test_coding_answers_run_through_docker(self):
        turn = self.start_sample("python-log-level")
        src = ROOT / "benchmarks/python/log-level/reference.py"
        summary = self.submit(turn, src.read_text(encoding="utf-8"))
        result = json.loads(Path(summary["json"]).read_text(encoding="utf-8"))
        self.assertTrue(result["environment"]["docker"]["image_id"].startswith("sha256:"))
        self.assertEqual(result["tasks"][0]["status"], "Passed")
