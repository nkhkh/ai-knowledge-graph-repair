import unittest

from replay_costs import SCALE, combined_rows, fit_logistic, soft_repairs

A, B, C, D = (("f", "p", x) for x in "abcd")


class SoftCostTest(unittest.TestCase):
    def test_logistic_is_monotone_and_abstains_without_positives(self):
        predict = fit_logistic([[x] for x in range(10)], [x >= 6 for x in range(10)])
        p = predict([[0], [5], [9]])
        self.assertLess(p[0], p[1])
        self.assertLess(p[1], p[2])
        self.assertGreater(p[2], 0.5)
        self.assertEqual(list(fit_logistic([[1], [2]], [False, False])([[3]])), [0.0])

    def test_costs_follow_expected_gain_against_each_alternative(self):
        fixed = {"object": lambda rows: [r[0] for r in rows], "flagged_object": lambda rows: [r[0] for r in rows],
                 "missing": lambda rows: [r[0] for r in rows]}
        replacements, additions = soft_repairs([
            ("object", A, B, [0.9]),          # keep costs 0, so taking it costs -(2p - 1)
            ("flagged_object", C, D, [0.6]),  # the alternative is deletion at 2*SCALE
            ("object", D, A, [0.4]),          # p <= 0.5 never reaches the solver
            ("missing", None, B, [0.7]),      # also a replacement value, so not added twice
            ("missing", None, D, [0.75]),
        ], fixed)
        self.assertEqual(replacements, {A: {B: -80}, C: {D: 2 * SCALE - 20}})
        self.assertEqual(additions, {})  # D is C's replacement value, B is A's

    def test_combined_rows_mark_agreement(self):
        rows = {(k, o, c): f for k, o, c, f in combined_rows(
            {"anyburl": [("object", A, B, 2.0)], "graph_baseline": [("object", A, B, 3.0), ("object", A, C, 1.0)]})}
        self.assertEqual(rows["object", A, B], [2.0, 3.0, 1.0, 1.0, 1.0])
        self.assertEqual(rows["object", A, C], [0.0, 1.0, 0.0, 1.0, 0.0])


if __name__ == "__main__":
    unittest.main()
