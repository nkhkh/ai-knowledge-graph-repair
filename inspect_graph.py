"""Load and summarize a KGI-Bench-Movie reference graph and its ontology."""

import argparse
from pathlib import Path

from rdflib import Graph
from rdflib.exceptions import ParserError
from rdflib.namespace import OWL, RDF


DATA_DIR = Path(__file__).resolve().parent / "data"
DATASETS = ("film_100", "film_1k")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", choices=DATASETS, nargs="?", default="film_100")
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


if __name__ == "__main__":
    main()
