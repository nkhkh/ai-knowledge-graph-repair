"""Prepare and run the multi-seed movie graph repair benchmark."""

import argparse
from collections import Counter, defaultdict
import csv
import json
from pathlib import Path
from random import Random
from statistics import median
from tempfile import TemporaryDirectory
from typing import NamedTuple

from rdflib import Graph
from rdflib.exceptions import ParserError
from rdflib.namespace import RDF

from compare_repairs import candidate_domains, repair_conflicts, run_repairs
from inspect_graph import DATA_DIR, MOVIE
from prepare_pilot import triple_line, write_graph
from validate_ontology import parse_nt, validate_ontology


BUDGETS = (1, 5, 10)
PAIRED_BUDGETS = (1, 5)
CREDIT_ERRORS = {"wrong_relationship", "wrong_person"}
FAMILIES = ("wrong_relationship", "wrong_person", "conflicting_type")
ADDITIONS = {"conflicting_type", "conflicting_runtime", "wrong_runtime_datatype"}


class Injection(NamedTuple):
    family: str
    original: tuple
    added: tuple

    def record(self):
        is_addition = self.family in ADDITIONS
        return {
            "family": self.family,
            "removed": None if is_addition else triple_line(self.original),
            "retained": triple_line(self.original) if is_addition else None,
            "added": triple_line(self.added),
        }


def prepare_reference(source, ontology):
    findings = validate_ontology(source, ontology, serialize_evidence=False)
    exclusions = defaultdict(set)
    for rule, rows in findings.items():
        for finding in rows:
            for triple in finding["evidence"]:
                exclusions[triple].add(rule)
    reference = Graph()
    for triple in set(source) - exclusions.keys():
        reference.add(triple)
    if any(validate_ontology(reference, ontology).values()):
        raise ValueError("The benchmark reference still violates the expanded rules.")
    return reference, exclusions


def anchor_pools(reference):
    people = set(reference.subjects(RDF.type, MOVIE.Person))
    directors = sorted(set(reference.objects(None, MOVIE.director)) & people)
    producers = [
        triple for triple in sorted(reference.triples((None, MOVIE.producer, None)))
        if triple[2] in people and (triple[0], MOVIE.production, triple[2]) not in reference
    ]
    # One eligible director credit per film keeps sampled wrong-person replacements distinct.
    director_credits = {}
    for triple in sorted(reference.triples((None, MOVIE.director, None))):
        if triple[2] in people and any((triple[0], MOVIE.director, p) not in reference for p in directors):
            director_credits.setdefault(triple[0], triple)
    cast = [
        (person, RDF.type, MOVIE.Person)
        for person in sorted(set(reference.objects(None, MOVIE.starring)) & people)
    ]
    return (producers, list(director_credits.values()), cast), directors


def sample_edits(reference, pools, directors, seed, count):
    rng = Random(seed)
    producers, director_credits, cast = pools
    wrong_relationship = [
        Injection("wrong_relationship", triple, (triple[0], MOVIE.production, triple[2]))
        for triple in rng.sample(producers, count)
    ]
    wrong_person = [
        Injection("wrong_person", triple, (triple[0], MOVIE.director, rng.choice([
            p for p in directors if (triple[0], MOVIE.director, p) not in reference
        ])))
        for triple in rng.sample(director_credits, count)
    ]
    conflicting_type = [
        Injection("conflicting_type", triple, (triple[0], RDF.type, MOVIE.Company))
        for triple in rng.sample(cast, count)
    ]
    return wrong_relationship, wrong_person, conflicting_type


def sample_layouts(reference, pools, seed):
    """Hold the corrupted producer credits fixed while moving the other edits."""
    rng = Random(seed)
    producers, director_credits, cast = pools
    director_by_film = {triple[0]: triple for triple in director_credits}
    cast_people = {triple[0] for triple in cast}
    cluster_pool = [
        (film, role, person) for film, role, person in producers
        if film in director_by_film and person in cast_people
        and (film, MOVIE.director, person) not in reference
    ]
    # shortcut: one eligible producer per film for this paired design, revisit for denser clusters.
    cluster_by_film = {triple[0]: triple for triple in reversed(cluster_pool)}
    selected = rng.sample(sorted(cluster_by_film.values()), max(PAIRED_BUDGETS))
    used = {term for film, _, person in selected for term in (film, person)}
    clustered, dispersed = [], []

    other_directors = director_credits.copy()
    other_people = sorted(cast_people)
    rng.shuffle(other_directors)
    rng.shuffle(other_people)

    def cast_films(person):
        return set(reference.subjects(MOVIE.starring, person))

    for producer in selected:
        film, _, person = producer
        relationship = Injection("wrong_relationship", producer, (film, MOVIE.production, person))
        clustered.append((
            relationship,
            Injection("wrong_person", director_by_film[film], (film, MOVIE.director, person)),
            Injection("conflicting_type", (person, RDF.type, MOVIE.Person),
                      (person, RDF.type, MOVIE.Company)),
        ))

        other = next((triple for triple in other_directors
                      if triple[0] not in used and triple[2] not in used), None)
        if other is None:
            raise ValueError("Could not find a dispersed director anchor.")
        used.update((other[0], other[2]))
        substitute = next((p for p in other_people
                           if p not in used and (other[0], MOVIE.director, p) not in reference), None)
        if substitute is None:
            raise ValueError("Could not find a dispersed director substitute.")
        used.add(substitute)
        actor = next((p for p in other_people if p not in used and not cast_films(p) & used), None)
        if actor is None:
            raise ValueError("Could not find a dispersed type anchor.")
        used.update({actor} | cast_films(actor))
        dispersed.append((
            relationship,
            Injection("wrong_person", other, (other[0], MOVIE.director, substitute)),
            Injection("conflicting_type", (actor, RDF.type, MOVIE.Person),
                      (actor, RDF.type, MOVIE.Company)),
        ))
    return {"dispersed": dispersed, "clustered": clustered}


def damage(reference, edits):
    damaged = Graph()
    damaged += reference
    for edit in edits:
        if edit.added in reference or edit.added in damaged or edit.original not in damaged:
            raise ValueError(f"Invalid {edit.family} injection.")
        if edit.family not in ADDITIONS:
            damaged.remove(edit.original)
        damaged.add(edit.added)
    return damaged


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def save_case(path, reference, ontology, evidence_modes, edits, seed, budget, pool_sizes, *, layout="random", audit=None, updates=None, conflict_aware_baseline=False):
    path.mkdir()
    damaged = damage(reference, edits)
    findings = validate_ontology(damaged, ontology, serialize_evidence=False)
    flagged = {triple for rows in findings.values() for row in rows for triple in row["evidence"]}
    if not edits and flagged:
        raise ValueError("The zero-noise control violates the ontology.")
    if any(edit.added not in flagged for edit in edits if edit.family != "wrong_person"):
        raise ValueError("A structural injection failed to produce a validator finding.")

    write_graph(damaged, path / "damaged.nt")
    write_json(path / "manifest.json", {
        "seed": seed,
        **({"layout": layout} if layout != "random" else {}),
        "budget_per_family": budget,
        "eligible_rates": {family: budget / size for family, size in pool_sizes.items()},
        "findings": {rule: len(rows) for rule, rows in findings.items()},
        "injections": [dict(edit.record(), detected=edit.added in flagged) for edit in edits],
    })
    overwritten = {edit.original for edit in edits if edit.family not in ADDITIONS}
    preserved_targets = {edit.added for edit in updates or ()}
    outdated = {edit.original for edit in updates or ()}
    recovery_families = tuple(pool_sizes)
    reference_facts = set(reference)
    for mode, evidence in evidence_modes.items():
        result_path = path / mode
        result_path.mkdir()
        report = {}
        if audit is not None and edits:
            conflicts, incompatible_credits = repair_conflicts(damaged, ontology, expanded=True)
            domains = candidate_domains(damaged, evidence, conflicts, incompatible_credits)
            offered = {choice for choices in domains.values() for choice in choices if choice is not None}
        for method, repaired, details in run_repairs(
            damaged, ontology, evidence, expanded=True, conflict_aware_baseline=conflict_aware_baseline,
        ):
            recovered = Counter()
            for edit in edits:
                restored = edit.added not in repaired and edit.original in repaired
                if restored:
                    recovered[edit.family] += 1
                if audit is not None:
                    needs_credit = edit.family in CREDIT_ERRORS
                    supported = edit.original in evidence if needs_credit else None
                    candidate = edit.original in offered if needs_credit else None
                    if restored:
                        outcome = "recovered"
                    elif needs_credit and method == "deletion_only":
                        outcome = "deletion_only_cannot_restore_credit"
                    elif needs_credit and not supported:
                        outcome = "credit_missing_from_lookup"
                    elif needs_credit and not candidate:
                        outcome = "credit_not_generated"
                    else:
                        outcome = "model_or_solver_choice"
                    audit.append({
                        "case": path.name, "layout": layout, "seed": seed,
                        "family": edit.family, "evidence": mode, "method": method,
                        "correct_triple": triple_line(edit.original),
                        "injected_triple": triple_line(edit.added),
                        "credit_in_lookup": supported, "credit_in_candidate_domains": candidate,
                        "recovered": restored, "outcome": outcome,
                    })
            missing = reference_facts - set(repaired)
            row = {
                "case": path.name,
                **({"layout": layout} if layout != "random" else {}),
                "component_count": details["component_count"],
                "largest_component": details["largest_component"],
                "seed": seed,
                "edits_injected": len(edits),
                "evidence": mode,
                "method": method,
                "recovered": sum(recovered.values()),
                **{f"recovered_{family}": recovered[family] for family in recovery_families},
                **({
                    "valid_updates": len(preserved_targets),
                    "valid_updates_preserved": sum(target in repaired for target in preserved_targets),
                    "outdated_values_present": sum(value in repaired for value in outdated),
                } if updates is not None else {}),
                "cost": details["cost"],
                "reference_facts_lost": len(missing),
                "intact_reference_facts_lost": len(missing - overwritten),
                "nonreference_facts_remaining": len(repaired - reference),
                "remaining_violations": details["remaining_violations"],
                "solver_seconds": details["solver_seconds"],
            }
            if not edits and mode != "external_lookup" and set(repaired) != reference_facts:
                raise ValueError(f"{method} changed the zero-noise control in {mode}.")
            if method == "csp" and any(
                details["cost"] > report[baseline]["cost"]
                for baseline in ("greedy", "conflict_aware_greedy") if baseline in report
            ):
                raise ValueError("Exact CSP cost exceeded greedy cost on the shared model.")
            write_graph(repaired, result_path / f"{method}.nt")
            report[method] = {**details, **row}
            yield row
        write_json(result_path / "report.json", report)


def write_csv(path, rows):
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)


def summarize(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[row.get("layout", "random"), row["evidence"], row["edits_injected"], row["method"]].append(row)
    summed = [key for key in rows[0] if key.startswith(("recovered_", "valid_updates"))]
    if "outdated_values_present" in rows[0]:
        summed.append("outdated_values_present")
    return [
        {
            **({"layout": layout} if layout != "random" else {}),
            "median_component_count": median(row["component_count"] for row in group),
            "median_largest_component": median(row["largest_component"] for row in group),
            "evidence": mode, "edits_injected": budget, "method": method, "cases": len(group),
            "injections": budget * len(group),
            **{metric: sum(row[metric] for row in group) for metric in (
                "recovered", *summed,
                "reference_facts_lost", "intact_reference_facts_lost", "nonreference_facts_remaining",
                "remaining_violations", "cost",
            )},
            "median_solver_seconds": median(row["solver_seconds"] for row in group),
        }
        for (layout, mode, budget, method), group in sorted(groups.items())
    ]


def benchmark(output, seed_count, *, dataset="film_100", budgets=None, layout_pairs=False,
              external_evidence=None):
    if output.exists():
        raise FileExistsError(f"{output} already exists. Choose a new --output directory.")
    if seed_count < 1:
        raise ValueError("Use at least one seed.")
    if layout_pairs and budgets is not None:
        raise ValueError("Custom budgets apply to random layouts only.")
    budgets = PAIRED_BUDGETS if layout_pairs else (budgets or BUDGETS)
    if any(budget < 1 for budget in budgets) or len(set(budgets)) != len(budgets):
        raise ValueError("Budgets must be distinct positive edit counts per family.")
    source_path = DATA_DIR / "raw" / dataset / "data_agg.nt"
    source = parse_nt(source_path)
    ontology = Graph().parse(DATA_DIR / "schema/movie-ontology.ttl", format="turtle")
    reference, exclusions = prepare_reference(source, ontology)
    pools, directors = anchor_pools(reference)
    pool_sizes = dict(zip(FAMILIES, map(len, pools)))
    if max(budgets) > min(pool_sizes.values()):
        raise ValueError(f"Budget {max(budgets)} exceeds an eligible anchor pool: {pool_sizes}")
    # Freeze all credits in scope before sampling any noise, including untouched co-credits.
    lookup = Graph()
    for role in (MOVIE.producer, MOVIE.director):
        for triple in reference.triples((None, role, None)):
            lookup.add(triple)
    evidence_modes = {"graph_only": Graph(), "reference_lookup": lookup}
    audit = None
    if external_evidence is not None:
        evidence_modes["external_lookup"] = parse_nt(external_evidence)
        audit = []

    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temporary:
        staging = Path(temporary) / "benchmark"
        staging.mkdir()
        write_graph(reference, staging / "reference.nt")
        write_graph(lookup, staging / "reference_lookup.nt")
        if external_evidence is not None:
            write_graph(evidence_modes["external_lookup"], staging / "external_lookup.nt")
        write_json(staging / "reference_report.json", {
            "source": str(source_path.relative_to(DATA_DIR.parent)),
            "source_triples": len(source),
            "reference_triples": len(reference),
            "excluded_triples": len(exclusions),
            "exclusions": [
                {"triple": triple_line(triple), "rules": sorted(rules)}
                for triple, rules in sorted(exclusions.items())
            ],
            "remaining_findings": 0,
            "eligible_anchors": pool_sizes,
            "budget_levels_per_family": [0, *budgets],
            "seeds": list(range(seed_count)),
            "lookup_triples": len(lookup),
        })
        rows = list(save_case(staging / "control", reference, ontology, evidence_modes, [], None, 0,
                              pool_sizes, layout="control" if layout_pairs else "random", audit=audit))
        for seed in range(seed_count):
            if layout_pairs:
                layouts = sample_layouts(reference, pools, seed)
                for budget in budgets:
                    for layout, groups in layouts.items():
                        edits = [edit for group in groups[:budget] for edit in group]
                        rows.extend(save_case(staging / f"seed-{seed:02d}-edits-{len(edits):02d}-{layout}",
                                              reference, ontology, evidence_modes, edits, seed, budget,
                                              pool_sizes, layout=layout, audit=audit))
            else:
                samples = sample_edits(reference, pools, directors, seed, max(budgets))
                for budget in budgets:
                    edits = [edit for family in samples for edit in family[:budget]]
                    rows.extend(save_case(staging / f"seed-{seed:02d}-edits-{len(edits):02d}",
                                          reference, ontology, evidence_modes, edits, seed, budget, pool_sizes,
                                          audit=audit))
            print(f"Completed seed {seed + 1}/{seed_count}", flush=True)
        write_csv(staging / "runs.csv", rows)
        write_csv(staging / "summary.csv", summarize(rows))
        if audit:
            write_csv(staging / "edit_audit.csv", audit)
        staging.rename(output)
    case_count = len({row["case"] for row in rows})
    print(f"Wrote {case_count} cases and {len(rows)} method runs to {output}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--dataset", choices=("film_100", "film_1k"), default="film_100")
    parser.add_argument("--budgets", type=int, nargs="+", metavar="EDITS_PER_FAMILY",
                        help="random-layout edit counts per error family (default: 1 5 10)")
    parser.add_argument("--seeds", type=int, default=10, help="number of random seeds starting from zero")
    parser.add_argument("--external-evidence", type=Path, help="add a source-cited N-Triples lookup")
    parser.add_argument("--layout-pairs", action="store_true", help="compare dispersed and clustered noise")
    args = parser.parse_args()
    try:
        output = args.output or DATA_DIR / "benchmark" / args.dataset
        benchmark(output, args.seeds, dataset=args.dataset, budgets=args.budgets,
                  layout_pairs=args.layout_pairs, external_evidence=args.external_evidence)
    except (OSError, ValueError, ParserError) as error:
        parser.exit(1, f"Could not run benchmark: {error}\n")
