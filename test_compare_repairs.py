from itertools import product
import unittest

from rdflib import Graph, Literal, Namespace
from rdflib.namespace import OWL, RDF, RDFS, XSD

from compare_repairs import delete_only, exact_repair, greedy_repair, incompatible_values, run_repairs
from inspect_graph import MOVIE, validate_graph
from validate_ontology import parse_nt, validate_ontology


class ExactRepairTest(unittest.TestCase):
    def test_matches_exhaustive_search_and_can_beat_greedy(self):
        entity = Namespace("http://kg.org/resource/")
        ontology = Graph()
        ontology.add((MOVIE.Company, OWL.disjointWith, MOVIE.Person))
        ontology.add((MOVIE.starring, RDF.type, OWL.ObjectProperty))
        ontology.add((MOVIE.starring, RDFS.domain, MOVIE.Film))
        ontology.add((MOVIE.starring, RDFS.range, MOVIE.Person))

        company = (entity.a, RDF.type, MOVIE.Company)
        first = (entity.b, MOVIE.starring, entity.a)
        second = (entity.c, MOVIE.starring, entity.a)
        domains = {triple: {triple: 0, None: 2} for triple in (company, first, second)}
        incompatible = incompatible_values(set(), domains, ontology)

        valid_costs = []
        for values in product(*domains.values()):
            graph = Graph()
            for triple in values:
                if triple is not None:
                    graph.add(triple)
            if not any(validate_graph(graph, ontology)):
                valid_costs.append(sum(domains[key][value] for key, value in zip(domains, values)))

        exact, optimum_count = exact_repair(domains, set(), incompatible)
        greedy = greedy_repair(domains, set(), incompatible)
        optimum = min(valid_costs)
        self.assertEqual(sum(domains[key][value] for key, value in exact.items()), optimum)
        self.assertEqual(optimum_count, valid_costs.count(optimum))
        self.assertEqual(exact, {company: None, first: first, second: second})
        self.assertEqual(greedy, {company: company, first: None, second: None})
        self.assertEqual(greedy_repair(domains, set(), incompatible, conflict_aware=True), exact)
        self.assertEqual(delete_only(domains, {(company, first), (company, second)}), exact)

    def test_independent_components_multiply_optimal_assignment_counts(self):
        entity = Namespace("urn:components:")
        domains = {}
        incompatible = {}
        for index in range(30):
            first = (entity[f"a{index}"], MOVIE.starring, entity.person)
            second = (entity[f"b{index}"], MOVIE.starring, entity.person)
            domains[first] = {first: 0, None: 2}
            domains[second] = {second: 0, None: 2}
            incompatible[first] = {second}
            incompatible[second] = {first}
        incompatible[None] = set()

        assignment, count = exact_repair(domains, set(), incompatible)
        self.assertEqual(sum(value is None for value in assignment.values()), 30)
        self.assertEqual(count, 2 ** 30)
        for value in assignment.values():
            if value is not None:
                self.assertTrue(all(assignment[other] is None for other in incompatible[value]))

    def test_repair_restores_distinct_credits_and_preserves_unlisted_co_producers(self):
        entity = Namespace("urn:shared-credit:")
        ontology = Graph()
        ontology.add((MOVIE.Company, OWL.disjointWith, MOVIE.Person))
        for role, endpoint in ((MOVIE.director, MOVIE.Person), (MOVIE.producer, MOVIE.Person),
                               (MOVIE.production, MOVIE.Company), (MOVIE.starring, MOVIE.Person),
                               (MOVIE.writer, MOVIE.Person)):
            ontology.add((role, RDF.type, OWL.ObjectProperty))
            ontology.add((role, RDFS.domain, MOVIE.Film))
            ontology.add((role, RDFS.range, endpoint))

        producer = (entity.film, MOVIE.producer, entity.person)
        director = (entity.film, MOVIE.director, entity.person)
        graph = Graph().add((entity.person, RDF.type, MOVIE.Person))
        graph.add((entity.film, MOVIE.production, entity.person))
        graph.add((entity.film, MOVIE.director, entity.substitute))
        cast = (entity.film, MOVIE.starring, entity.person)
        writer = (entity.film, MOVIE.writer, entity.person)
        co_producers = {
            (entity.film, MOVIE.producer, entity.co_producer_a),
            (entity.film, MOVIE.producer, entity.co_producer_b),
        }
        graph.add(cast).add(writer)
        for credit in co_producers:
            graph.add(credit)
        evidence = Graph().add(producer).add(director)

        for method, repaired, details in run_repairs(graph, ontology, evidence, expanded=True):
            if method in {"greedy", "csp"}:
                self.assertIn(producer, repaired, method)
                self.assertIn(director, repaired, method)
                self.assertIn(cast, repaired, method)
                self.assertIn(writer, repaired, method)
                self.assertTrue(co_producers <= set(repaired), method)
                self.assertEqual(details["cost"], 2)

    def test_expanded_validation_applies_to_observed_and_candidate_triples(self):
        entity = Namespace("urn:movie-test:")
        ontology = Graph()
        ontology.add((MOVIE.Company, OWL.disjointWith, MOVIE.Person))
        for relation, endpoint in ((MOVIE.director, MOVIE.Person), (MOVIE.production, MOVIE.Company)):
            ontology.add((relation, RDF.type, OWL.ObjectProperty))
            ontology.add((relation, RDFS.domain, MOVIE.Film))
            ontology.add((relation, RDFS.range, endpoint))
        ontology.add((MOVIE.runtime, RDF.type, OWL.DatatypeProperty))
        ontology.add((MOVIE.runtime, RDF.type, OWL.FunctionalProperty))
        ontology.add((MOVIE.runtime, RDFS.range, XSD.double))

        graph = parse_nt(data=f'<{entity.film}> <{MOVIE.runtime}> "1_0"^^<{XSD.double}> .')
        malformed, = graph
        self.assertEqual(str(malformed[2]), "1_0")
        runtimes = {
            (entity.film, MOVIE.runtime, Literal(minutes, datatype=XSD.double))
            for minutes in (90, 120)
        }
        original = (entity.film, MOVIE.director, entity.person)
        fixed = (entity.other_film, MOVIE.production, entity.company)
        for triple in runtimes | {original, fixed}:
            graph.add(triple)
        candidate = (entity.film, MOVIE.director, entity.company)
        evidence = Graph().add(candidate)

        results = {method: (repaired, report) for method, repaired, report in
                   run_repairs(graph, ontology, evidence, expanded=True)}
        for repaired, report in results.values():
            self.assertFalse(any(validate_ontology(repaired, ontology).values()))
            self.assertNotIn(malformed, repaired)
            self.assertNotIn(candidate, repaired)
            self.assertIn(fixed, repaired)
            self.assertEqual(len(runtimes & set(repaired)), 1)
            self.assertEqual(report["remaining_violations"], 0)
        deleted, deletion_report = results["deletion_only"]
        self.assertLessEqual(set(deleted), set(graph))
        self.assertIn(original, deleted)
        self.assertEqual(deletion_report["cost"], 8)
        greedy, greedy_report = results["greedy"]
        self.assertNotIn(original, greedy)
        self.assertEqual(greedy_report["cost"], 6)

        repaired, report = results["csp"]
        self.assertNotIn(original, repaired)
        self.assertEqual(report["cost"], 6)
        self.assertEqual(report["optimal_assignments"], 2)
