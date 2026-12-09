"""Benchmark large repair batches after valid updates to film_1k."""

import argparse
from math import isfinite
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory

from rdflib import Graph, Literal
from rdflib.exceptions import ParserError
from rdflib.namespace import RDF, XSD

from benchmark_repairs import (
    FAMILIES, Injection, anchor_pools, damage, prepare_reference, sample_edits,
    save_case, summarize, write_csv, write_json,
)
from inspect_graph import DATA_DIR, MOVIE
from prepare_pilot import write_graph
from validate_ontology import parse_nt, validate_ontology


BUDGETS = (20, 100)
UPDATE_COUNT = 200
STRESS_FAMILIES = (*FAMILIES, "conflicting_runtime", "wrong_runtime_datatype")


def runtime_shift(triple, seconds):
    film, role, value = triple
    return film, role, Literal(float(value) + seconds, datatype=XSD.double)


def prepare_updates(reference, rng):
    runtimes = [
        triple for triple in sorted(reference.triples((None, MOVIE.runtime, None)))
        if isfinite(float(triple[2])) and len(list(reference.objects(triple[0], MOVIE.runtime))) == 1
    ]
    rng.shuffle(runtimes)
    updates = [
        Injection("valid_runtime_update", triple, runtime_shift(triple, 60))
        for triple in runtimes[:UPDATE_COUNT]
    ]
    return updates, runtimes[UPDATE_COUNT:]


def sample_pair(reference, pools, directors, updates, unmodified_runtimes, seed):
    rng = Random(seed)
    count = max(BUDGETS)
    eligible_hubs = sorted(set(directors) & {triple[0] for triple in pools[2]})
    hubs = rng.sample(eligible_hubs, 2)
    directors_pool = [
        triple for triple in pools[1]
        if any((triple[0], MOVIE.director, hub) not in reference for hub in hubs)
    ]
    cast_pool = [triple for triple in pools[2] if triple[0] not in hubs]
    relationships, dispersed, types = sample_edits(
        reference, (pools[0], directors_pool, cast_pool), directors, seed, count,
    )
    types = [
        Injection("conflicting_type", (p, RDF.type, MOVIE.Person), (p, RDF.type, MOVIE.Company))
        for p in hubs
    ] + types[:count - len(hubs)]

    concentrated = []
    for index, edit in enumerate(dispersed):
        film = edit.original[0]
        preferred = hubs[index % len(hubs)]
        other = hubs[(index + 1) % len(hubs)]
        substitute = preferred if (film, MOVIE.director, preferred) not in reference else other
        concentrated.append(Injection("wrong_person", edit.original, (film, MOVIE.director, substitute)))

    eligible_runtime_count = count // 2 + count
    ordinary = rng.sample(unmodified_runtimes, eligible_runtime_count)
    stale = rng.sample(updates, count // 2)
    competing = [
        conflict
        for update, existing in zip(stale, ordinary[:count // 2])
        for conflict in (
            Injection("conflicting_runtime", update.added, update.original),
            Injection("conflicting_runtime", existing, runtime_shift(existing, 120)),
        )
    ]
    wrong_datatypes = [
        Injection("wrong_runtime_datatype", existing,
                  (existing[0], MOVIE.runtime, Literal("unknown", datatype=XSD.string)))
        for existing in ordinary[count // 2:]
    ]
    pool_sizes = dict(zip(STRESS_FAMILIES, (
        len(pools[0]), len(directors_pool), len(pools[2]),
        len(updates) + len(unmodified_runtimes), len(unmodified_runtimes) - count // 2,
    )))
    return (
        {"dispersed": (relationships, dispersed, types, competing, wrong_datatypes),
         "concentrated": (relationships, concentrated, types, competing, wrong_datatypes)},
        pool_sizes,
        hubs,
    )


def stress_benchmark(output, seeds):
    if output.exists():
        raise FileExistsError(f"{output} already exists. Choose a new --output directory.")
    if seeds < 1:
        raise ValueError("Use at least one seed.")
    source = parse_nt(DATA_DIR / "raw/film_1k/data_agg.nt")
    ontology = Graph().parse(DATA_DIR / "schema/movie-ontology.ttl", format="turtle")
    initial, exclusions = prepare_reference(source, ontology)
    updates, ordinary = prepare_updates(initial, Random(2026))
    reference = damage(initial, updates)
    if len(updates) != UPDATE_COUNT or any(validate_ontology(reference, ontology).values()):
        raise ValueError("The post-update reference is incomplete or violates the ontology.")
    pools, directors = anchor_pools(reference)
    lookup = Graph()
    for role in (MOVIE.producer, MOVIE.director):
        for triple in reference.triples((None, role, None)):
            lookup.add(triple)
    evidence = {"graph_only": Graph(), "reference_lookup": lookup}

    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temporary:
        stage = Path(temporary) / "stress"
        stage.mkdir()
        write_graph(reference, stage / "reference.nt")
        write_graph(lookup, stage / "reference_lookup.nt")
        write_json(stage / "reference_report.json", {
            "source_triples": len(source), "reference_triples": len(reference),
            "excluded_triples": len(exclusions), "edits_per_family": list(BUDGETS),
            "valid_updates": [update.record() for update in updates],
            "lookup_triples": len(lookup), "seeds": list(range(seeds)),
        })
        _, pool_sizes, _ = sample_pair(reference, pools, directors, updates, ordinary, 0)
        rows = list(save_case(stage / "control", reference, ontology, evidence, [], None, 0,
                              pool_sizes, layout="control", updates=updates, conflict_aware_baseline=True))
        for seed in range(seeds):
            layouts, pool_sizes, hubs = sample_pair(reference, pools, directors, updates, ordinary, seed)
            write_json(stage / f"seed-{seed:02d}-hubs.json", [str(hub) for hub in hubs])
            for budget in BUDGETS:
                for layout, groups in layouts.items():
                    edits = [edit for group in groups for edit in group[:budget]]
                    path = stage / f"seed-{seed:02d}-edits-{len(edits):03d}-{layout}"
                    rows.extend(save_case(path, reference, ontology, evidence, edits, seed, budget, pool_sizes,
                                          layout=layout, updates=updates, conflict_aware_baseline=True))
                    print(f"Completed {path.name}", flush=True)
        write_csv(stage / "runs.csv", rows)
        write_csv(stage / "summary.csv", summarize(rows))
        stage.rename(output)
    print(f"Wrote {len(rows)} method runs to {output}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DATA_DIR / "benchmark/film_1k-updates-stress")
    parser.add_argument("--seeds", type=int, default=2)
    args = parser.parse_args()
    try:
        stress_benchmark(args.output, args.seeds)
    except (OSError, ValueError, ParserError) as error:
        parser.exit(1, f"Could not run stress benchmark: {error}\n")
