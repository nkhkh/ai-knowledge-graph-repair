import unittest

from rdflib import Graph, Literal, Namespace
from rdflib.namespace import OWL, RDF, RDFS, XSD

from compare_repairs import exact_repair, repair_components, solve_components
from predicted_repairs import METHODS, run_predicted_repairs
from prepare_pilot import triple_line
from validate_ontology import validate_ontology


# A non-movie vocabulary shows nothing depends on film role names.
EX = Namespace("urn:ex:")


def ontology():
    schema = Graph()
    schema.add((EX.Org, OWL.disjointWith, EX.Human))
    for relation, domain, endpoint in ((EX.leads, EX.Org, EX.Human), (EX.member, EX.Org, EX.Human),
                                       (EX.partner, EX.Org, EX.Org)):
        schema.add((relation, RDF.type, OWL.ObjectProperty))
        schema.add((relation, RDFS.domain, domain))
        schema.add((relation, RDFS.range, endpoint))
    schema.add((EX.founded, RDF.type, OWL.DatatypeProperty))
    schema.add((EX.founded, RDF.type, OWL.FunctionalProperty))
    schema.add((EX.founded, RDFS.range, XSD.double))
    return schema


def run(graph, replacements, additions, **options):
    results = {method: (repaired, report) for method, repaired, report in
               run_predicted_repairs(graph, ontology(), replacements, additions, **options)}
    assert tuple(results) == METHODS
    for repaired, report in results.values():
        if repaired is not None:
            assert not any(validate_ontology(repaired, ontology()).values())
            assert report["status"] == "ok" and report["remaining_violations"] == 0
    return results


class PredictedRepairTest(unittest.TestCase):
    def test_no_candidates_and_no_conflicts_change_nothing(self):
        graph = Graph().add((EX.acme, EX.leads, EX.ann)).add((EX.acme, EX.member, EX.bob))
        for repaired, report in run(graph, {}, {}).values():
            self.assertEqual(set(repaired), set(graph))
            self.assertEqual((report["cost"], report["edits"], report["variables"]), (0, [], 0))

    def test_replaces_observed_erroneous_triple(self):
        wrong = (EX.acme, EX.leads, EX.globex)
        right = (EX.acme, EX.leads, EX.ann)
        graph = Graph().add(wrong).add((EX.globex, RDF.type, EX.Org)).add((EX.ann, RDF.type, EX.Human))
        results = run(graph, {wrong: {right: -1}}, {})
        for method in ("greedy", "csp"):
            repaired, report = results[method]
            self.assertIn(right, repaired)
            self.assertNotIn(wrong, repaired)
            self.assertEqual(report["edits"][0]["kind"], "replace")
            self.assertEqual(report["cost"], -1)
        deleted, report = results["deletion_only"]
        self.assertLess(set(deleted), set(graph))
        self.assertNotIn(right, deleted)

    def test_strong_addition_cannot_make_an_intact_fact_editable(self):
        typed = (EX.globex, RDF.type, EX.Human)
        partner = (EX.acme, EX.partner, EX.globex)
        graph = Graph().add(typed)
        for repaired, report in run(graph, {}, {partner: -5}).values():
            self.assertEqual(set(repaired), {typed})
            self.assertEqual(report["edits"], [])

    def test_shared_candidate_is_selected_once(self):
        first = (EX.acme, EX.member, EX.ann)
        second = (EX.acme, EX.member, EX.bob)
        shared = (EX.acme, EX.member, EX.cid)
        graph = Graph().add(first).add(second)
        results = run(graph, {first: {shared: -3}, second: {shared: -3}}, {shared: -1})
        for method in ("greedy", "csp"):
            repaired, report = results[method]
            self.assertEqual([edit["selected"] for edit in report["edits"]].count(triple_line(shared)), 1)
            self.assertEqual(report["cost"], -3)
            self.assertEqual(len(repaired), 2)

    def test_functional_additions_exclude_each_other_and_multivalued_additions_coexist(self):
        founded = {(EX.acme, EX.founded, Literal(year, datatype=XSD.double)): cost
                   for year, cost in ((1990, -2), (1991, -1))}
        members = {(EX.acme, EX.member, person): -1 for person in (EX.ann, EX.bob)}
        repaired, report = run(Graph(), {}, {**founded, **members})["csp"]
        self.assertEqual(set(repaired), {min(founded, key=founded.get), *members})
        self.assertEqual(report["cost"], -4)
        self.assertEqual(report["largest_component"], 2)

    def test_already_observed_candidates_are_dropped_and_large_search_can_be_skipped(self):
        kept = (EX.acme, EX.member, EX.ann)
        other = (EX.acme, EX.member, EX.bob)
        graph = Graph().add(kept).add(other)
        results = run(graph, {kept: {other: -9}}, {other: -9}, max_component=0)
        self.assertEqual(results["greedy"][1]["dropped_candidates"], 2)
        self.assertEqual(set(results["greedy"][0]), set(graph))
        repaired, report = results["csp"]
        self.assertIsNone(repaired)
        self.assertEqual(report["status"], "skipped_large_component")

    def test_rejects_non_integer_costs_and_unknown_observed_triples(self):
        triple = (EX.acme, EX.member, EX.ann)
        with self.assertRaises(ValueError):
            list(run_predicted_repairs(Graph().add(triple), ontology(), {}, {(EX.a, EX.member, EX.b): 0.5}))
        with self.assertRaises(ValueError):
            list(run_predicted_repairs(Graph(), ontology(), {triple: {}}, {}))

    def test_skipping_optimum_counts_keeps_the_optimum(self):
        triples = [(EX[f"o{index}"], EX.member, EX.p) for index in range(12)]
        domains = {triple: {triple: 0, None: 0} for triple in triples}
        incompatible = {None: set()} | {triple: set() for triple in triples}
        counted, count = exact_repair(domains, set(), incompatible)
        self.assertEqual(count, 2 ** 12)
        components = repair_components(domains, set(), incompatible)
        fast, none = solve_components(components, incompatible, count_optima=False)
        self.assertIsNone(none)
        self.assertEqual(sum(domains[t][v] for t, v in fast.items()), 0)


if __name__ == "__main__":
    unittest.main()
