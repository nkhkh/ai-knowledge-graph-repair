import unittest

from rdflib import Graph, Literal, Namespace
from rdflib.namespace import OWL, RDF, RDFS, XSD

from inspect_graph import MOVIE
from validate_ontology import validate_ontology


class ValidateOntologyTest(unittest.TestCase):
    def test_ontology_rules_report_support_and_allow_open_world_cases(self):
        e = Namespace("urn:test:")
        ontology = Graph()
        ontology.add((MOVIE.Person, OWL.disjointWith, MOVIE.Company))
        for predicate, domain, range_, kind in (
            (MOVIE.director, MOVIE.Film, MOVIE.Person, OWL.ObjectProperty),
            (MOVIE.production, MOVIE.Film, MOVIE.Company, OWL.ObjectProperty),
            (MOVIE.birthDate, MOVIE.Person, XSD.date, OWL.DatatypeProperty),
            (MOVIE.runtime, MOVIE.Film, XSD.double, OWL.DatatypeProperty),
            (MOVIE.employees, MOVIE.Company, XSD.nonNegativeInteger, OWL.DatatypeProperty),
        ):
            ontology.add((predicate, RDF.type, kind))
            ontology.add((predicate, RDFS.domain, domain))
            ontology.add((predicate, RDFS.range, range_))
        ontology.add((MOVIE.runtime, RDF.type, OWL.FunctionalProperty))

        director = (e.film, MOVIE.director, e.untyped)
        production = (e.film, MOVIE.production, e.untyped)
        bad_double = Literal("1_00", datatype=XSD.double, normalize=False)
        graph = Graph()
        for triple in (
            director, production, (e.film, MOVIE.director, e.another),
            (e.other_film, MOVIE.production, e.person), (e.person, RDF.type, MOVIE.Person),
            (e.studio, RDF.type, MOVIE.Company),
            (e.studio, MOVIE.birthDate, Literal("2020-02-29Z", datatype=XSD.date, normalize=False)),
            (e.film, MOVIE.runtime, bad_double),
            (e.film, MOVIE.runtime, Literal("100", datatype=XSD.double, normalize=False)),
            (e.film, MOVIE.runtime, Literal("1E2", datatype=XSD.double, normalize=False)),
            (e.film, MOVIE.runtime, Literal("200", datatype=XSD.double, normalize=False)),
            (e.other_studio, MOVIE.employees, Literal("-1", datatype=XSD.nonNegativeInteger, normalize=False)),
            (e.bad_film, MOVIE.director, Literal("Anonymous")),
            (e.explicit, RDF.type, MOVIE.Company), (e.explicit, RDF.type, MOVIE.Person),
        ):
            graph.add(triple)

        findings = validate_ontology(graph, ontology)
        self.assertEqual({rule: len(rows) for rule, rows in findings.items()}, {
            "disjoint_types": 1, "domain_conflict": 1, "range_conflict": 1,
            "inferred_type_conflict": 1, "object_property_value": 1,
            "datatype_range": 2, "functional_property": 2,
        })
        witness, = findings["inferred_type_conflict"]
        self.assertEqual(witness["via"], ["range", "range"])
        self.assertEqual(witness["evidence"], [
            [term.n3() for term in triple] for triple in (production, director)
        ])
