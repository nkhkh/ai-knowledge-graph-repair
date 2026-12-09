import unittest

from rdflib import Graph, Namespace
from rdflib.namespace import OWL, RDF, RDFS

from inspect_graph import MOVIE, validate_graph


class ValidateGraphTest(unittest.TestCase):
    def test_reports_explicit_conflicts_and_accepts_untyped_or_multiple_directors(self):
        entity = Namespace("http://kg.org/resource/")
        ontology = Graph()
        for left, right in ((MOVIE.Person, MOVIE.Company), (MOVIE.Film, MOVIE.Company)):
            ontology.add((left, OWL.disjointWith, right))
        ontology.add((MOVIE.director, RDF.type, OWL.ObjectProperty))
        ontology.add((MOVIE.director, RDFS.domain, MOVIE.Film))
        ontology.add((MOVIE.director, RDFS.range, MOVIE.Person))

        reference = Graph()
        person_type = (entity.director, RDF.type, MOVIE.Person)
        company_type = (entity.director, RDF.type, MOVIE.Company)
        film_credit = (entity.film, MOVIE.director, entity.director)
        bad_subject = (entity.studio, RDF.type, MOVIE.Company)
        bad_credit = (entity.studio, MOVIE.director, entity.second_director)
        for triple in (
            person_type, company_type, film_credit, bad_subject, bad_credit,
            (entity.film, RDF.type, MOVIE.Film),
            (entity.film, MOVIE.director, entity.second_director),
            (entity.second_director, RDF.type, MOVIE.Person),
            (entity.film, MOVIE.director, entity.unknown),
        ):
            reference.add(triple)

        types, credits = validate_graph(reference, ontology)
        self.assertEqual(types, {(company_type, person_type)})
        self.assertEqual(credits, {
            (film_credit, company_type, MOVIE.Person),
            (bad_credit, bad_subject, MOVIE.Film),
        })
