"""Dataset contracts and opt-in Docker verification of each named mutation."""

import json
import os
import unittest
from collections import Counter
from pathlib import Path

from llm_coding_bench.cli import load_dataset, select_tasks
from llm_coding_bench.runner import execute_task
from llm_coding_bench.sandbox import ensure_image, run_candidate
from llm_coding_bench.scoring import output_matches

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "benchmarks"
LANGUAGES = {"Go", "C", "Python", "JSON"}


def asset(name):
    path = (ROOT / name).resolve()
    if not path.is_relative_to(DATASET):
        raise ValueError("asset outside dataset")
    return path.read_text(encoding="utf-8")


def program_cases(task):
    return json.loads(asset(task["vectors"]))["cases"]


class DatasetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest, cls.tasks = load_dataset(DATASET)

    def test_version_distribution_and_selection(self):
        self.assertEqual(self.manifest["version"], "7.1.0")
        full = select_tasks(self.manifest, self.tasks, "full")
        self.assertEqual(len({t["id"] for t in full}), 40)
        self.assertEqual({t["language"] for t in full}, LANGUAGES)
        for language in LANGUAGES:
            with self.subTest(language=language):
                tasks = select_tasks(self.manifest, full, language.lower(), language=language.lower())
                self.assertEqual({t["language"] for t in tasks}, {language})
                self.assertEqual(Counter(t["difficulty"] for t in tasks),
                                 {"easy": 1, "medium": 2, "hard": 3, "expert": 4})
                categories = {"code_generation": 2, "bugfix": 2, "review": 2, "instruction_following": 1,
                              "context_understanding": 1, "problem_diagnosis": 2}
                if language == "JSON":
                    categories = {"tool_use": 10}
                else:
                    diagnoses = [t["kind"] for t in tasks if t["category"] == "problem_diagnosis"]
                    self.assertCountEqual(diagnoses, ["coding", "diagnosis"])
                self.assertEqual(Counter(t["category"] for t in tasks), categories)
        smoke = select_tasks(self.manifest, full, "smoke")
        self.assertEqual([task["id"] for task in smoke],
                         ["go-health-gate", "c-port-field", "python-log-level", "tool-build-status"])
        self.assertEqual({t["language"] for t in smoke}, LANGUAGES)
        self.assertEqual(Counter(t["kind"] for t in smoke), {"coding": 3, "tool": 1})
        self.assertEqual({t["difficulty"] for t in smoke}, {"easy"})
        for task in full:
            self.assertEqual(select_tasks(self.manifest, full, task["id"], task_id=task["id"]), [task])

    def test_assets_and_mutation_targets(self):
        kinds = {"review": "review", "tool_use": "tool"}
        paths = {"benchmarks/manifest.json"}
        paths.update("benchmarks/" + name for name in self.manifest["includes"])
        for task in self.tasks:
            with self.subTest(task=task["id"]):
                self.assertRegex(task["id"], r"^[a-z][a-z0-9-]+$")
                self.assertTrue(task["version"] and task["prompt"].strip())
                if task["category"] != "problem_diagnosis":
                    self.assertEqual(task["kind"], kinds.get(task["category"], "coding"))
                for field in ("skills", "rationale", "risk"):
                    self.assertTrue(task["design"][field].strip())
                self.assertGreater(task["limits"]["output_bytes"], 0)
                if task["kind"] != "coding":
                    continue
                paths.update((task["reference"], task["vectors"]))
                self.assertTrue(task["run"])
                self.assertEqual(Path(task["source_file"]).name, task["source_file"])
                self.assertGreater(task["limits"]["memory_mb"], 0)
                self.assertGreater(task["limits"]["time_seconds"], 0)
                source = asset(task["reference"])
                self.assertNotIn(source.strip(), task["prompt"])
                self.assertLessEqual(len(source.encode()), task["limits"]["output_bytes"])
                cases = program_cases(task)
                self.assertIn("", [case["input"] for case in cases])
                self.assertEqual(len(cases), len({case["input"] for case in cases}))
                for case in cases:
                    self.assertIsInstance(case["input"], str)
                    self.assertIsInstance(case["expected"], str)
                    self.assertLessEqual(len(case["expected"].encode()), 16384)
                mutations = task["mutations"]
                self.assertGreaterEqual(len(mutations), 2)
                self.assertEqual(len(mutations), len({(m["find"], m["replace"]) for m in mutations}))
                for mutation in mutations:
                    self.assertTrue(mutation["description"].strip())
                    self.assertEqual(source.count(mutation["find"]), 1, mutation)
                    self.assertNotEqual(mutation["find"], mutation["replace"])
                    self.assertIs(type(mutation["case"]), int)
                    self.assertIn(mutation["case"], range(len(cases)))
        self.assertEqual(paths, {p.relative_to(ROOT).as_posix() for p in DATASET.rglob("*") if p.is_file()})

    def evaluate_answer(self, task, answer):
        def reply(*args):
            message = {"content": json.dumps(answer)}
            return {"response": {"choices": [{"message": message}]}, "duration_seconds": 0.1,
                    "first_content_seconds": None, "attempts": 1}

        return execute_task(task, {"model": "test", "api_key": "", "base_url": ""}, request=reply)

    def test_diagnosis_requires_all_three_parts_without_evidence_order(self):
        for task in self.tasks:
            if task["kind"] != "diagnosis":
                continue
            with self.subTest(task=task["id"]):
                diagnosis = task["diagnosis"]
                answer = diagnosis["answer"]
                self.assertEqual(set(answer), {"root_cause", "evidence", "impact"})
                self.assertTrue(answer["evidence"])
                self.assertEqual(len(set(answer["evidence"])), len(answer["evidence"]))
                for key in [answer["root_cause"], answer["impact"], *answer["evidence"]]:
                    self.assertRegex(task["prompt"], rf"\b{key}\b")
                reordered = dict(answer, evidence=list(reversed(answer["evidence"])))
                self.assertEqual(self.evaluate_answer(task, reordered)["status"], "Passed")
                for invalid in (dict(answer, evidence=answer["evidence"] * 2),
                                dict(answer, evidence=answer["evidence"] + ["unknown"]),
                                dict(answer, extra=True)):
                    self.assertEqual(self.evaluate_answer(task, invalid)["status"], "Failed")
                for evidence in answer["evidence"]:
                    remaining = [key for key in answer["evidence"] if key != evidence]
                    omitted = dict(answer, evidence=remaining)
                    self.assertEqual(self.evaluate_answer(task, omitted)["reason"], "incorrect_evidence")
                reasons = set()
                for faulty in diagnosis["faulty_answers"]:
                    result = self.evaluate_answer(task, faulty)
                    self.assertEqual(result["status"], "Failed")
                    reasons.add(result["reason"])
                self.assertTrue({"incorrect_root_cause", "incorrect_evidence", "incorrect_impact"} <= reasons)

    def test_review_answers_detect_both_omissions_and_false_positives(self):
        for task in self.tasks:
            if task["kind"] != "review":
                continue
            with self.subTest(task=task["id"]):
                review = task["review"]
                ids = [item["id"] for item in review["candidates"]]
                correct = review["answer_ids"]
                self.assertEqual(len(set(ids)), len(ids))
                for candidate in review["candidates"]:
                    self.assertIn(candidate["description"], task["prompt"])
                self.assertEqual(len(correct), len(set(correct)))
                self.assertGreaterEqual(len(set(correct)), 2)
                self.assertLess(set(correct), set(ids))
                self.assertGreaterEqual(len(set(ids) - set(correct)), 2)
                for invalid in ({"selected_ids": correct + [correct[0]]},
                                {"selected_ids": correct + ["unknown"]},
                                {"selected_ids": correct, "extra": True}):
                    self.assertEqual(self.evaluate_answer(task, invalid)["status"], "Failed")
                self.assertGreaterEqual(len(review["faulty_answers"]), 2)
                answers = [{"selected_ids": list(reversed(correct))}, *review["faulty_answers"]]
                results = [self.evaluate_answer(task, answer) for answer in answers]
                self.assertEqual(results[0]["status"], "Passed")
                self.assertTrue(all(r["status"] == "Failed" for r in results[1:]))
                self.assertTrue(any(r["fn"] for r in results[1:]))
                self.assertTrue(any(r["fp"] for r in results[1:]))
                for candidate in ids:
                    flipped = sorted(set(correct) ^ {candidate})
                    result = self.evaluate_answer(task, {"selected_ids": flipped})
                    self.assertEqual(result["status"], "Failed", candidate)

    @unittest.skipUnless(os.environ.get("LCB_DOCKER_FULL") == "1", "Full Docker fixture validation is opt-in")
    def test_all_references_and_mutants_in_docker(self):
        image = ensure_image()
        for task in self.tasks:
            if task["kind"] != "coding":
                continue
            print("Docker fixture:", task["id"], flush=True)
            cases = program_cases(task)
            language = task["language"].lower()
            options = {"image_id": image["image_id"], "memory_mib": task["limits"]["memory_mb"],
                       "case_timeout_seconds": task["limits"]["time_seconds"]}
            comparison = task.get("comparison", "exact")
            source = asset(task["reference"])
            with self.subTest(task=task["id"], implementation="reference"):
                reference = run_candidate(source, language, [case["input"] for case in cases], **options)
                self.assertEqual(reference.status, "ok", str(reference))
                self.assertEqual(len(reference.cases), len(cases))
                for index, (actual, expected) in enumerate(zip(reference.cases, cases)):
                    self.assertTrue(output_matches(actual.stdout, expected["expected"], comparison),
                                    (index, actual.stdout, expected["expected"]))
            for mutation in task["mutations"]:
                with self.subTest(task=task["id"], mutation=mutation["description"], case=mutation["case"]):
                    case = cases[mutation["case"]]
                    faulty = source.replace(mutation["find"], mutation["replace"], 1)
                    mutant = run_candidate(faulty, language, [case["input"]], **options)
                    self.assertEqual(mutant.status, "ok", str(mutant))
                    self.assertEqual(len(mutant.cases), 1)
                    self.assertFalse(output_matches(mutant.cases[0].stdout, case["expected"], comparison),
                                     "Mutation survived its designated test case")
