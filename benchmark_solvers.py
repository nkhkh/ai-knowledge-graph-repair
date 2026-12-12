"""Compare the custom CSP, conflict-aware greedy, and CP-SAT on the saved stress design."""

import argparse
import csv
from collections import defaultdict
from pathlib import Path
from random import Random
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from rdflib import Graph

from benchmark_repairs import anchor_pools, damage, prepare_reference, write_csv, write_json
from compare_repairs import (candidate_domains, greedy_repair, incompatible_values, repair_components,
                             repair_conflicts, solve_components)
from inspect_graph import DATA_DIR, MOVIE
from stress_repairs import STRESS_FAMILIES, prepare_updates, sample_pair
from validate_ontology import parse_nt


SAVED = DATA_DIR / "benchmark/film_1k-updates-stress/runs.csv"
TIME_LIMIT = 30


def cp_sat_repair(components, incompatible, *, time_limit=TIME_LIMIT):
    """Encode the same finite-domain problem with Boolean choices and an integer objective."""
    from ortools.sat.python import cp_model

    model = cp_model.CpModel()
    selected_by_triple, variables, objective = defaultdict(list), {}, []
    for component in components:
        for original, choices in sorted(component.items()):
            options = variables[original] = {}
            for value, cost in choices.items():
                choice = options[value] = model.new_bool_var("")
                objective.append(cost * choice)
                if value is not None:
                    selected_by_triple[value].append(choice)
            model.add_exactly_one(options.values())
    for value, options in selected_by_triple.items():
        if len(options) > 1:
            model.add_at_most_one(options)
        for other in incompatible[value] & selected_by_triple.keys():
            if value < other:
                model.add_at_most_one(options + selected_by_triple[other])
    model.minimize(sum(objective))
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.max_time_in_seconds = time_limit
    started = perf_counter()
    status = solver.solve(model)
    seconds = perf_counter() - started
    if status == cp_model.UNKNOWN:
        return None, solver.status_name(status), None, seconds
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise ValueError(f"CP-SAT returned {solver.status_name(status)} without a feasible repair.")
    assignment = {original: next(value for value, choice in options.items() if solver.boolean_value(choice))
                  for original, options in variables.items()}
    return assignment, solver.status_name(status), solver.best_objective_bound, seconds


def supplied_actions(graph, edits, conflicts, incompatible_credits):
    domains = candidate_domains(graph, (), conflicts, incompatible_credits)
    for edit in edits:
        choices = {edit.added: 4, None: 2}
        if edit.original not in graph:
            choices[edit.original] = 1
        domains[edit.added] = choices
    return dict(sorted(domains.items()))


def run_case(case, graph, reference, ontology, lookup, edits, updates):
    observed = set(graph)
    target = set(reference)
    conflicts, credits = repair_conflicts(graph, ontology, expanded=True)
    changed = {e.original for e in edits} - observed
    updated = {update.added for update in updates}
    outdated = {update.original for update in updates}
    for evidence, domains in (
        ("reference_lookup", candidate_domains(graph, lookup, conflicts, credits)),
        ("correct_actions", supplied_actions(graph, edits, conflicts, credits)),
    ):
        fixed = observed - domains.keys()
        incompatible = incompatible_values(fixed, domains, ontology, expanded=True)
        started = perf_counter()
        components = repair_components(domains, fixed, incompatible)
        component_time = perf_counter() - started
        exact_cost = None
        for method in ("conflict_aware_greedy", "csp", "cp_sat"):
            started = perf_counter()
            bound, cp_search, status = None, None, "heuristic"
            if method == "conflict_aware_greedy":
                assignment = greedy_repair(domains, fixed, incompatible, conflict_aware=True)
            elif method == "csp":
                assignment, _ = solve_components(components, incompatible, count_optima=False)
                status = "OPTIMAL"
            else:
                assignment, status, bound, cp_search = cp_sat_repair(components, incompatible)
                if assignment is None:
                    raise ValueError(f"CP-SAT found no feasible repair within {TIME_LIMIT} seconds for {case}.")
            seconds = perf_counter() - started + (0 if method == "conflict_aware_greedy" else component_time)
            selected = [value for value in assignment.values() if value is not None]
            if assignment.keys() != domains.keys() or len(set(selected)) != len(selected) or fixed & set(selected):
                raise ValueError(f"{method} returned an incomplete assignment or duplicate triple.")
            rdf = Graph()
            for triple in fixed | set(selected):
                rdf.add(triple)
            if any(repair_conflicts(rdf, ontology, expanded=True)[0]):
                raise ValueError(f"{method} returned an ontology violation.")
            repaired = set(rdf)
            missing = target - repaired
            cost = sum(domains[triple][value] for triple, value in assignment.items())
            if method == "csp":
                exact_cost = cost
            elif method == "cp_sat" and status == "OPTIMAL" and cost != exact_cost:
                raise ValueError(f"The exact solvers disagree on cost for {case}, {evidence}.")
            yield {**case, "evidence": evidence, "method": method, "status": status, "edits_injected": len(edits),
                   "recovered": sum(e.original in repaired and e.added not in repaired for e in edits),
                   **{f"recovered_{family}": sum(e.original in repaired and e.added not in repaired
                                                 for e in edits if e.family == family) for family in STRESS_FAMILIES},
                   "cost": cost, "cp_sat_best_bound": bound, "cp_sat_search_seconds": cp_search,
                   "reference_facts_lost": len(missing), "intact_reference_facts_lost": len(missing - changed),
                   "nonreference_facts_remaining": len(repaired - target), "remaining_violations": 0,
                   "valid_updates_preserved": len(updated & repaired), "outdated_values_present": len(outdated & repaired),
                   "largest_component": max(map(len, components), default=0), "solver_seconds": seconds}


def benchmark(output):
    if output.exists():
        raise FileExistsError(f"Choose a new output directory: {output}")
    ontology = Graph().parse(DATA_DIR / "schema/movie-ontology.ttl", format="turtle")
    initial, _ = prepare_reference(parse_nt(DATA_DIR / "raw/film_1k/data_agg.nt"), ontology)
    updates, ordinary = prepare_updates(initial, Random(2026))
    reference = damage(initial, updates)
    pools, directors = anchor_pools(reference)
    lookup = set(reference.triples((None, MOVIE.director, None))) | set(reference.triples((None, MOVIE.producer, None)))
    with SAVED.open(newline="", encoding="utf-8") as stream:
        saved = {(r["seed"], r["layout"], r["method"]): r for r in csv.DictReader(stream)
                 if r["evidence"] == "reference_lookup" and r["edits_injected"] in ("0", "500")}
    plans = [(None, "control", [])]
    for seed in range(2):
        layouts, _, _ = sample_pair(reference, pools, directors, updates, ordinary, seed)
        plans.extend((seed, layout, [edit for group in groups for edit in group]) for layout, groups in layouts.items())
    rows, checks = [], 0
    keys = ("recovered", "cost", "intact_reference_facts_lost", "nonreference_facts_remaining",
            "valid_updates_preserved", "outdated_values_present")
    for seed, layout, edits in plans:
        case = {"seed": seed, "layout": layout}
        for row in run_case(case, damage(reference, edits), reference, ontology, lookup, edits, updates):
            if row["evidence"] == "reference_lookup" and row["method"] != "cp_sat":
                archived = saved[("" if seed is None else str(seed), layout, row["method"])]
                if any(str(row[key]) != archived[key] for key in keys):
                    raise ValueError(f"Archived stress results differ for {case}, {row['method']}.")
                checks += 1
            rows.append(row)
        print(f"Completed {layout}, seed {seed}", flush=True)
    groups = defaultdict(list)
    for row in rows:
        groups[row["layout"], row["evidence"], row["method"]].append(row)
    summary = [{"layout": layout, "evidence": evidence, "method": method,
                **{k: sum(row[k] for row in group) for k in ("edits_injected", *keys)},
                "median_solver_seconds": median(row["solver_seconds"] for row in group)}
               for (layout, evidence, method), group in sorted(groups.items())]
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temporary:
        stage = Path(temporary) / "solvers"
        stage.mkdir()
        write_csv(stage / "runs.csv", rows)
        write_csv(stage / "summary.csv", summary)
        write_json(stage / "config.json", {"archived_cases_matched": checks, "cp_sat_workers": 1,
                                           "cp_sat_time_limit_seconds": TIME_LIMIT, "seeds": [0, 1]})
        stage.rename(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    benchmark(args.output)
