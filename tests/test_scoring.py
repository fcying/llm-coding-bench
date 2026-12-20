import unittest

from llm_coding_bench.scoring import output_matches, review_metrics, score_diagnosis, score_review, summarize


class ScoringTests(unittest.TestCase):
    def test_fixed_denominator_for_infrastructure_error(self):
        result = summarize([{"status": "Passed"}, {"status": "Infrastructure Error"}])
        self.assertIsNone(result["percent"])
        self.assertEqual(result["bounds"], [50, 100])
        self.assertEqual(result["total"], 2)

    def test_review_duplicates_unknowns_and_missing(self):
        result = score_review('{"selected_ids":["a","a","z"]}', ["a", "b"], ["a", "b", "c"])
        self.assertEqual((result["status"], result["tp"], result["fp"], result["fn"]), ("Failed", 1, 2, 1))
        self.assertEqual(score_review('{"selected_ids":["a","b"]}', ["a", "b"], ["a", "b"])["status"], "Passed")
        self.assertEqual(score_review('oops', ["a"], ["a"])["status"], "Failed")

    def test_diagnosis_rejects_ambiguous_or_incomplete_answers(self):
        expected = {"root_cause": "A", "impact": "I", "evidence": ["X", "Y"]}
        for response in ('{"root_cause":"A","impact":"I","evidence":["X","Y","X"]}',
                         '{"root_cause":"A","impact":"I","evidence":["X","X"]}',
                         '{"root_cause":"A","impact":"I","evidence":["X",[]]}',
                         '{"root_cause":"B","root_cause":"A","impact":"I","evidence":["X","Y"]}',
                         '{"root_cause":"A","impact":"I","evidence":["X","Y"],"extra":true}',
                         '{"root_cause":"A","evidence":["X","Y"]}'):
            with self.subTest(response=response):
                self.assertEqual(score_diagnosis(response, expected)["status"], "Failed")

    def test_jsonl_semantics_and_compact_format(self):
        self.assertTrue(output_matches('{"b":2,"a":1}\n', '{"a":1,"b":2}\n', 'jsonl'))
        self.assertTrue(output_matches('1.0\n', '1\n', 'jsonl'))
        self.assertFalse(output_matches('{"a": 1,"b":2}\n', '{"a":1,"b":2}\n', 'jsonl'))
        self.assertFalse(output_matches('true\n', '1\n', 'jsonl'))
        self.assertFalse(output_matches('1', '1\n', 'jsonl'))
        self.assertTrue(output_matches('', '', 'jsonl'))
        self.assertFalse(output_matches('[' * 1100 + '0' + ']' * 1100 + '\n', '0\n', 'jsonl'))
        self.assertEqual(score_review('[' * 1100 + '0' + ']' * 1100, ['a'], ['a'])['status'], 'Failed')

    def test_conflicting_object_fields_are_not_overwritten(self):
        text = '{"selected_ids":["B"],"selected_ids":["A"]}'
        self.assertEqual(score_review(text, ["A"], ["A", "B"])["status"], "Failed")
        self.assertFalse(output_matches('{"n":2,"n":1}\n', '{"n":1}\n', 'jsonl'))

    def test_review_zero_denominator(self):
        self.assertIsNone(review_metrics([])["f1"])
        self.assertIsNone(summarize([])["percent"])
