import unittest

from rdflib import Graph, Namespace

from benchmark_oracle import evaluate_case
from benchmark_transe import Edit, damage


class OracleBenchmarkTest(unittest.TestCase):
    def test_gold_fact_and_gold_action_are_distinct(self):
        ex = Namespace("urn:test:")
        missing = (ex.film, ex.writer, ex.ann)
        correct = (ex.film, ex.director, ex.bob)
        wrong = (ex.film, ex.director, ex.cid)
        distractor = (ex.film, ex.director, ex.dan)
        intact = (ex.film, ex.director, ex.eli)
        reference = Graph().add(missing).add(correct).add(intact)
        edits = [Edit("missing", missing, None), Edit("wrong_object", correct, wrong)]
        damaged = damage(reference, edits)
        graph_choices = {wrong: {distractor: -1}}
        results = {row["arm"]: (row, audit) for row, audit in evaluate_case(
            {"case": "test"}, edits, reference, damaged, Graph(), graph_choices, {},
        )}
        self.assertEqual(graph_choices, {wrong: {distractor: -1}})
        self.assertEqual(results["improved_graph"][0]["recovered"], 0)
        self.assertEqual(results["gold_actions"][0]["recovered"], 2)
        self.assertEqual(results["gold_actions"][0]["intact_reference_lost"], 0)
        self.assertEqual(results["gold_actions"][0]["cost"], -2)
        mixed, audit = results["graph_plus_gold_actions"]
        self.assertEqual((mixed["recovered"], mixed["cost"]), (1, -2))
        self.assertTrue(audit[1]["gold_action_offered"])
        self.assertFalse(audit[1]["original_present"])
        self.assertEqual(audit[1]["replacement_alternatives"], 1)

        results = {row["arm"]: (row, audit) for row, audit in evaluate_case(
            {"case": "test"}, edits, reference, damaged, Graph(), {}, {},
        )}
        facts, audit = results["graph_plus_gold_facts"]
        self.assertEqual((facts["originals_present"], facts["recovered"]), (2, 1))
        self.assertTrue(audit[1]["gold_fact_offered"])
        self.assertFalse(audit[1]["gold_action_offered"])
        self.assertFalse(audit[1]["injected_removed"])
