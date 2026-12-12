from collections import defaultdict
from importlib.util import find_spec
import unittest

from rdflib import Namespace

from benchmark_repairs import Injection
from benchmark_solvers import cp_sat_repair, supplied_actions
from compare_repairs import greedy_repair, repair_components, solve_components
from stress_solver_search import connected_repairs, valid_cost


EX = Namespace("urn:test:")


class SolverBenchmarkTest(unittest.TestCase):
    def test_synthetic_pairs_certify_the_cost_and_defeat_greedy(self):
        domains, incompatible, witness = connected_repairs(8, 3, seed=0)
        components = repair_components(domains, set(), incompatible)
        self.assertEqual(len(components), 1)
        exact, _ = solve_components(components, incompatible, count_optima=False)
        self.assertEqual(valid_cost(domains, incompatible, witness), 4)
        self.assertEqual(valid_cost(domains, incompatible, exact), 4)
        greedy = greedy_repair(domains, set(), incompatible, conflict_aware=True)
        self.assertGreater(valid_cost(domains, incompatible, greedy), 4)

    def test_correct_actions_distinguish_removal_from_replacement(self):
        stale, current = (EX.film, EX.runtime, EX.old), (EX.film, EX.runtime, EX.new)
        wrong, correct = (EX.film, EX.writer, EX.a), (EX.film, EX.writer, EX.b)
        domains = supplied_actions({stale, current, wrong}, [
            Injection("conflicting_runtime", current, stale), Injection("wrong_person", correct, wrong),
        ], {(stale, current)}, set())
        self.assertEqual(domains[stale], {stale: 4, None: 2})
        self.assertEqual(domains[current], {current: 0, None: 2})
        self.assertEqual(domains[wrong], {wrong: 4, correct: 1, None: 2})

    @unittest.skipUnless(find_spec("ortools"), "install requirements-solvers.txt for CP-SAT")
    def test_cp_sat_agrees_with_csp_on_fixed_conflicts_and_shared_outputs(self):
        a, b, c, shared, fixed = [(EX.film, EX.role, value) for value in (EX.a, EX.b, EX.c, EX.s, EX.f)]
        domains = {a: {shared: 0, None: 2}, b: {shared: 0, c: 1, None: 2}, c: {c: 0, None: 2}}
        incompatible = defaultdict(set, {c: {fixed}, fixed: {c}})
        components = repair_components(domains, {fixed}, incompatible)
        custom, _ = solve_components(components, incompatible, count_optima=False)
        cp, status, bound, _ = cp_sat_repair(components, incompatible)
        cp_cost = sum(domains[key][value] for key, value in cp.items())
        self.assertEqual((status, bound, cp_cost), ("OPTIMAL", 4, 4))
        self.assertEqual(sum(domains[key][value] for key, value in custom.items()), cp_cost)
        self.assertEqual(list(cp.values()).count(shared), 1)
        self.assertNotIn(c, cp.values())

    @unittest.skipUnless(find_spec("ortools"), "install requirements-solvers.txt for CP-SAT")
    def test_cp_sat_can_beat_conflict_aware_greedy(self):
        a, b = [(EX.film, EX.role, value) for value in (EX.a, EX.b)]
        domains = {a: {a: 0, None: 1}, b: {b: 0, None: 3}}
        incompatible = defaultdict(set, {a: {b}, b: {a}})
        greedy = greedy_repair(domains, set(), incompatible, conflict_aware=True)
        cp, status, bound, _ = cp_sat_repair(repair_components(domains, set(), incompatible), incompatible)
        self.assertEqual(sum(domains[key][value] for key, value in greedy.items()), 3)
        self.assertEqual((status, bound, cp), ("OPTIMAL", 1, {a: None, b: b}))
