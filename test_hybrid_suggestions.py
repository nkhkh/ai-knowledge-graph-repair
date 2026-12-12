import unittest

from rdflib import Graph, Namespace
from rdflib.namespace import OWL, RDF, RDFS

import hybrid_suggestions as hs
from hybrid_suggestions import Proposal, analyze, calibrate_proposals, select_repairs
from inspect_graph import MOVIE
from predicted_repairs import run_predicted_repairs


# Invented Film roles show nothing depends on the movie ontology's relationship names.
EX = Namespace("urn:test:")
ROLES = {EX.helmer: EX.Human, EX.cast: EX.Human, EX.studio: EX.Org}


def ontology():
    schema = Graph()
    for left, right in ((EX.Human, EX.Org), (MOVIE.Film, EX.Human), (MOVIE.Film, EX.Org)):
        schema.add((left, OWL.disjointWith, right))
    for role, kind in ROLES.items():
        schema.add((role, RDF.type, OWL.ObjectProperty))
        schema.add((role, RDFS.domain, MOVIE.Film))
        schema.add((role, RDFS.range, kind))
    return schema


def world():
    """Six films: one helmer each (h1 or h2), a recurring cast pair (a, b), one studio each."""
    graph = Graph()
    for entity, kind in ((EX.h1, EX.Human), (EX.h2, EX.Human), (EX.a, EX.Human), (EX.b, EX.Human),
                         (EX.s1, EX.Org), (EX.s2, EX.Org)):
        graph.add((entity, RDF.type, kind))
    for index in range(1, 7):
        film = EX[f"f{index}"]
        graph.add((film, RDF.type, MOVIE.Film))
        graph.add((film, EX.helmer, EX.h1 if index <= 4 else EX.h2))
        graph.add((film, EX.cast, EX.a))
        graph.add((film, EX.cast, EX.b))
        graph.add((film, EX.studio, EX.s1 if index % 2 else EX.s2))
    return graph


def by_observed(proposals):
    return {(p.kind, p.observed): p for p in proposals}


class AnalyzeTest(unittest.TestCase):
    def test_contradicted_role_moves_to_the_objects_usual_role(self):
        graph = world()
        wrong, right = (EX.f6, EX.studio, EX.h2), (EX.f6, EX.helmer, EX.h2)
        graph.remove(right)
        graph.add(wrong)
        proposals, queries = analyze(graph, ontology(), None)
        found = by_observed(proposals)[("wrong_predicate", wrong)]
        self.assertEqual(found.candidate, right)
        self.assertTrue(found.flagged)
        self.assertGreaterEqual(found.against, hs.CONTRADICTION)
        self.assertEqual(queries["wrong_predicate", wrong][0], right)

        thresholds = {"flagged_wrong_predicate": 0.0}
        replacements, additions = select_repairs(proposals, thresholds)
        self.assertEqual(replacements, {wrong: {right: -1}})
        results = {m: set(g) for m, g, _ in run_predicted_repairs(graph, ontology(), replacements, additions)}
        self.assertIn(right, results["csp"])
        self.assertNotIn(wrong, results["csp"])

    def test_missing_slot_recovered_from_graph_alone(self):
        graph = world()
        removed = (EX.f3, EX.helmer, EX.h1)
        graph.remove(removed)
        proposals, queries = analyze(graph, ontology(), None)
        self.assertEqual(queries["missing", (EX.f3, EX.helmer)][0], removed)
        missing = [p for p in proposals if p.kind == "missing" and p.candidate == removed]
        self.assertEqual(len(missing), 1)
        # Degree suspicion (a film with no helmer) adds to, but never replaces, candidate support.
        self.assertGreater(missing[0].support, 0)
        self.assertGreater(missing[0].score, missing[0].support)

    def test_queries_exclude_observed_and_present_triples_and_ignore_seed(self):
        graph = world()
        proposals, queries = analyze(graph, ontology(), None, seed=0)
        self.assertEqual((proposals, queries), analyze(graph, ontology(), None, seed=7))
        for (kind, key), ranked in queries.items():
            self.assertIn(kind, hs.KINDS)
            self.assertFalse(set(ranked) & set(graph), (kind, key))
            if kind != "missing":
                self.assertIn(key, graph)
        for proposal in proposals:
            self.assertNotIn(proposal.candidate, graph)

    def test_co_credits_are_protected_and_retained_as_candidates(self):
        graph = world()
        decoy = (EX.f1, EX.cast, EX.z)  # a cast credit nothing else in the graph supports
        graph.add((EX.z, RDF.type, EX.Human))
        graph.add(decoy)
        proposals, queries = analyze(graph, ontology(), None)
        suspects = {p.observed for p in proposals if p.kind == "wrong_object"}
        self.assertIn(decoy, suspects)
        # The recurring pair a, b is well supported: no evidence against either credit.
        self.assertFalse({t for t in suspects if t[2] in {EX.a, EX.b}})
        # A film's own credit in another legal role is a viable addition candidate.
        self.assertIn((EX.f1, EX.helmer, EX.a), queries["missing", (EX.f1, EX.helmer)])
        # A type-illegal role never enters a list.
        self.assertNotIn((EX.f1, EX.studio, EX.a), queries["missing", (EX.f1, EX.studio)])
        self.assertNotIn((EX.f1, EX.studio, EX.a), queries["wrong_predicate", (EX.f1, EX.cast, EX.a)])


def proposal(kind, observed, candidate, score, flagged=False, source="graph"):
    return Proposal(kind, observed, candidate, score, flagged, source)


class DecisionTest(unittest.TestCase):
    def test_tied_best_candidates_abstain(self):
        self.assertEqual(hs._best([("x", 1.0), ("y", 1.0)]), (None, 0.0))
        self.assertEqual(hs._best([("x", 2.0), ("y", 1.0)]), ("x", 1.0))

    def test_calibration_is_per_action_and_abstains_on_few_positives(self):
        observed, candidate = (EX.f, EX.helmer, EX.x), (EX.f, EX.cast, EX.x)
        labeled = [(proposal("wrong_predicate", observed, candidate, s, flagged=True), ok)
                   for s, ok in ((5, True), (4, True), (3, True), (2, False), (1, False))]
        labeled += [(proposal("wrong_predicate", observed, candidate, s), ok)
                    for s, ok in ((9, True), (8, False), (7, True))]
        labeled += [(proposal("missing", None, candidate, s, source="lookup"), ok)
                    for s, ok in ((3, True), (3, True), (3, True), (3, False), (3, False), (3, False), (3, False))]
        thresholds = calibrate_proposals(labeled)
        self.assertEqual(thresholds["flagged_wrong_predicate"], 3)
        self.assertIsNone(thresholds["wrong_predicate"])        # two positives only
        self.assertIsNone(thresholds["lookup:missing"])         # a tie may not be split

    def test_select_orders_by_margin_and_bounds_rewards(self):
        observed = (EX.f, EX.studio, EX.x)
        to_cast, to_helmer = (EX.f, EX.cast, EX.x), (EX.f, EX.helmer, EX.x)
        add = (EX.g, EX.helmer, EX.y)
        proposals = [
            proposal("wrong_predicate", observed, to_cast, 2.5),
            proposal("wrong_predicate", observed, to_helmer, 9.0, flagged=True),
            proposal("missing", None, to_helmer, 20.0, source="lookup"),   # disabled source
            proposal("missing", None, add, 0.4),                          # below threshold
            proposal("missing", None, (EX.g, EX.cast, EX.y), 1.0),
        ]
        thresholds = {"wrong_predicate": 2.0, "flagged_wrong_predicate": 1.0, "missing": 0.5}
        replacements, additions = select_repairs(proposals, thresholds, delete_cost=4)
        # Margin 8 wins, and its reward is capped below the cost of a deletion.
        self.assertEqual(replacements, {observed: {to_helmer: -3}})
        self.assertEqual(additions, {(EX.g, EX.cast, EX.y): -1})
        replacements, _ = select_repairs(proposals, thresholds)
        self.assertEqual(replacements, {observed: {to_helmer: -1}})
        with self.assertRaises(ValueError):
            select_repairs(proposals, thresholds, delete_cost=1)

    def test_addition_and_replacement_never_claim_the_same_triple(self):
        observed, target = (EX.f, EX.studio, EX.x), (EX.f, EX.helmer, EX.x)
        proposals = [proposal("missing", None, target, 5.0), proposal("wrong_predicate", observed, target, 3.0)]
        replacements, additions = select_repairs(proposals, {"missing": 0.0, "wrong_predicate": 0.0})
        # Stronger evidence for the new fact than against the old keeps both credits.
        self.assertEqual((replacements, additions), ({}, {target: -1}))


if __name__ == "__main__":
    unittest.main()
