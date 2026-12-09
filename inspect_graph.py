"""Inspect examples and validate a KGI-Bench-Movie reference graph."""

import argparse
from collections import defaultdict
from pathlib import Path

from rdflib import Graph, Literal, Namespace
from rdflib.exceptions import ParserError
from rdflib.namespace import OWL, RDF, RDFS


DATA_DIR = Path(__file__).resolve().parent / "data"
DATASETS = ("film_100", "film_1k")
MOVIE = Namespace("http://kg.org/ontology/")


def disjoint_types(ontology: Graph):
    disjoint = defaultdict(set)
    for left, right in ontology.subject_objects(OWL.disjointWith):
        disjoint[left].add(right)
        disjoint[right].add(left)
    return disjoint


def validate_graph(reference: Graph, ontology: Graph):
    """Return disjoint type pairs and incompatible credit endpoints with evidence."""
    disjoint = disjoint_types(ontology)
    type_conflicts = set()
    for entity, declared in reference.subject_objects(RDF.type):
        for other in disjoint.get(declared, ()):
            if (entity, RDF.type, other) in reference:
                first, second = sorted((declared, other))
                type_conflicts.add(((entity, RDF.type, first), (entity, RDF.type, second)))

    credit_conflicts = set()
    for predicate in ontology.subjects(RDF.type, OWL.ObjectProperty):
        if (predicate, RDFS.domain, MOVIE.Film) not in ontology:
            continue
        for subject, obj in reference.subject_objects(predicate):
            credit = (subject, predicate, obj)
            for endpoint, rule in ((subject, RDFS.domain), (obj, RDFS.range)):
                for expected in ontology.objects(predicate, rule):
                    for declared in reference.objects(endpoint, RDF.type):
                        if declared in disjoint.get(expected, ()):
                            credit_conflicts.add((credit, (endpoint, RDF.type, declared), expected))
    return type_conflicts, credit_conflicts


def show_examples(reference: Graph, format_triple) -> None:
    print("\nEach RDF triple is a subject -- predicate --> object assertion.")
    print("Subjects and linked entities use IRIs. Labels give them readable names.")
    print("A literal stores a value, such as a number with an RDF datatype.")
    films = set(reference.subjects(RDF.type, MOVIE.Film))
    if not films:
        print("No explicitly typed films to show.")
        return
    featured = set(reference.subjects(RDFS.label, Literal("House Party 2", lang="en")))
    film = min(films & featured or films)
    print(f"Example film IRI: {film}")
    for predicate, limit in ((RDF.type, 1), (MOVIE.director, 2), (MOVIE.starring, 1), (MOVIE.runtime, 1)):
        examples = sorted(format_triple(triple) for triple in reference.triples((film, predicate, None)))
        for example in examples[:limit]:
            print(f"  {example}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", choices=DATASETS, nargs="?", default="film_100")
    parser.add_argument("--explain", action="store_true", help="show examples from the graph")
    parser.add_argument("--validate", action="store_true", help="report explicit type and credit conflicts")
    args = parser.parse_args()

    reference_path = DATA_DIR / "raw" / args.dataset / "data_agg.nt"
    ontology_path = DATA_DIR / "schema" / "movie-ontology.ttl"
    try:
        reference = Graph().parse(reference_path, format="nt")
        ontology = Graph().parse(ontology_path, format="turtle")
    except FileNotFoundError as error:
        parser.exit(1, f"Missing data file: {error.filename}. See README.md for import instructions.\n")
    except (OSError, ParserError, SyntaxError) as error:
        parser.exit(1, f"Could not load RDF: {error}\n")

    predicate_count = len(set(reference.predicates()))
    class_count = len(set(ontology.subjects(RDF.type, OWL.Class)))
    print(f"{args.dataset}: {len(reference):,} distinct triples, {predicate_count} predicates")
    print(f"Ontology: {len(ontology):,} triples, {class_count} declared OWL classes")

    def display(term):
        if term == RDF.type:
            return "rdf:type"
        if str(term).startswith(str(MOVIE)):
            return str(term)[len(str(MOVIE)):]
        label = min(reference.objects(term, RDFS.label), key=str, default=None)
        return f"{label} [{term}]" if label is not None else term.n3()

    def format_triple(triple):
        subject, predicate, obj = map(display, triple)
        return f"{subject} -- {predicate} --> {obj}"

    if args.explain:
        show_examples(reference, format_triple)

    if args.validate:
        type_conflicts, credit_conflicts = validate_graph(reference, ontology)
        print(f"\nDisjoint type pairs: {len(type_conflicts)}")
        for first, second in sorted(type_conflicts):
            print(f"  {format_triple(first)} conflicts with {format_triple(second)}")
        print(f"Incompatible credit endpoint assertions: {len(credit_conflicts)}")
        for credit, assertion, expected in sorted(credit_conflicts):
            print(f"  {format_triple(credit)} expects {display(expected)} at the endpoint "
                  f"typed by {format_triple(assertion)}")


if __name__ == "__main__":
    main()
