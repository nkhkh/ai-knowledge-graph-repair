"""Write the clean and damaged film_100 pilot graphs and evaluation manifest."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from rdflib import Graph, Literal
from rdflib.exceptions import ParserError
from rdflib.namespace import RDF, RDFS

from inspect_graph import DATA_DIR, MOVIE, validate_graph


def triple_line(triple):
    return " ".join(term.n3() for term in triple) + " ."


def write_graph(graph, path):
    lines = graph.serialize(format="nt").rstrip("\n").split("\n")
    path.write_text("\n".join(sorted(lines)) + "\n", encoding="utf-8")


def prepare_pilot(output):
    if output.exists():
        raise FileExistsError(f"{output} already exists. Choose a new --output directory.")

    source_path = DATA_DIR / "raw/film_100/data_agg.nt"
    reference = Graph().parse(source_path, format="nt")
    ontology = Graph().parse(DATA_DIR / "schema/movie-ontology.ttl", format="turtle")
    type_conflicts, credit_conflicts = validate_graph(reference, ontology)
    excluded_types = {triple for pair in type_conflicts for triple in pair}
    excluded_credits = {credit for credit, _, _ in credit_conflicts}
    for triple in excluded_types | excluded_credits:
        reference.remove(triple)
    if any(validate_graph(reference, ontology)):
        raise ValueError("The reference subset still violates a pilot rule.")

    def entity(label):
        node = reference.value(predicate=RDFS.label, object=Literal(label, lang="en"), any=False)
        if node is None:
            raise ValueError(f"Missing pilot entity: {label}")
        return node

    film = entity("12 Monkeys")
    producer = entity("Charles Roven")
    actor = entity("Bruce Willis")
    actor_type = (actor, RDF.type, MOVIE.Person)
    if (film, MOVIE.starring, actor) not in reference or actor_type not in reference:
        raise ValueError("The pilot requires Bruce Willis's cast credit and Person type.")

    # shortcut: fixed examples for the three-case pilot, add sampling when testing budgets.
    edits = (
        ("wrong_relationship", (film, MOVIE.producer, producer),
         (film, MOVIE.production, producer), (0, 1)),
        ("wrong_person", (film, MOVIE.director, entity("Terry Gilliam")),
         (film, MOVIE.director, entity("Doug McHenry")), (0, 0)),
        ("conflicting_type", None, (actor, RDF.type, MOVIE.Company), (1, 2)),
    )

    damaged = Graph()
    damaged += reference
    records = []
    previous = (set(), set())
    for family, removed, added, expected in edits:
        if added in reference or added in damaged or (removed is not None and removed not in damaged):
            raise ValueError(f"The source no longer supports the {family} pilot edit.")
        if removed is not None:
            damaged.remove(removed)
        damaged.add(added)
        current = validate_graph(damaged, ontology)
        new_types = len(current[0] - previous[0])
        new_endpoints = len(current[1] - previous[1])
        if (new_types, new_endpoints) != expected or any(
            before - after for before, after in zip(previous, current)
        ):
            raise ValueError(f"Unexpected validation result after {family}.")
        records.append({
            "family": family,
            "removed": triple_line(removed) if removed is not None else None,
            "added": triple_line(added),
            "new_disjoint_type_pairs": new_types,
            "new_credit_endpoint_conflicts": new_endpoints,
        })
        previous = current
    records[-1]["retained"] = triple_line(actor_type)

    manifest = {
        "source": str(source_path.relative_to(DATA_DIR.parent)),
        "reference_exclusions": {
            "disjoint_type_assertions": sorted(map(triple_line, excluded_types)),
            "incompatible_credits": sorted(map(triple_line, excluded_credits)),
        },
        "injections": records,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temporary:
        staging = Path(temporary) / "pilot"
        staging.mkdir()
        write_graph(reference, staging / "reference.nt")
        write_graph(damaged, staging / "damaged.nt")
        (staging / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        staging.rename(output)

    print(f"Reference: {len(reference):,} triples; {len(excluded_types | excluded_credits)} excluded; "
          "zero pilot-rule violations")
    print(f"Damaged: {len(damaged):,} triples; {len(previous[0])} disjoint type pair; "
          f"{len(previous[1])} incompatible credit endpoints")
    print(f"Wrote reference.nt, damaged.nt, and manifest.json to {output}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DATA_DIR / "pilot/film_100",
                        help="new directory for the three pilot files")
    args = parser.parse_args()
    try:
        prepare_pilot(args.output)
    except (OSError, ValueError, ParserError) as error:
        parser.exit(1, f"Could not prepare pilot: {error}\n")
