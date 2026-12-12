"""Compare deletion-only, greedy, and weighted CSP repair on the film pilot."""

import argparse
from collections import Counter, defaultdict
import json
from math import prod
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from rdflib import Graph
from rdflib.exceptions import ParserError
from rdflib.namespace import OWL, RDF, RDFS

from inspect_graph import DATA_DIR, MOVIE, validate_graph
from prepare_pilot import triple_line, write_graph
from validate_ontology import parse_nt, validate_ontology


def repair_conflicts(graph, ontology, expanded):
    """Return conflicts as tuples of RDF triples, plus credits eligible for role correction."""
    if not expanded:
        types, endpoints = validate_graph(graph, ontology)
        return (types | {(credit, assertion) for credit, assertion, _ in endpoints},
                {credit for credit, _, _ in endpoints})

    findings = validate_ontology(graph, ontology, serialize_evidence=False)
    film_properties = {
        predicate for predicate in ontology.subjects(RDFS.domain, MOVIE.Film)
        if (predicate, RDF.type, OWL.ObjectProperty) in ontology
    }
    conflicts = set()
    incompatible_credits = set()
    for rows in findings.values():
        for finding in rows:
            evidence = finding["evidence"]
            conflicts.add(tuple(sorted(set(evidence))))
            for triple, via in zip(evidence, finding.get("via", ())):
                if via in {"domain", "range"} and triple[1] in film_properties:
                    incompatible_credits.add(triple)
    return conflicts, incompatible_credits


def candidate_domains(graph, evidence, conflicts, incompatible_credits):
    """Map each editable triple to its possible final values and their costs."""
    editable = {triple for witnesses in conflicts for triple in witnesses}

    replacements = defaultdict(set)
    for candidate in sorted(evidence):
        if candidate in graph:
            continue
        film, role, person = candidate
        if role == MOVIE.producer:
            # A partial producer list does not dispute existing co-producers.
            # shortcut: only production-to-producer is supported, extend with evidence for other role swaps.
            observed = (film, MOVIE.production, person)
            if observed in incompatible_credits and observed not in evidence:
                replacements[observed].add(candidate)
        else:
            for observed in graph.triples((film, role, None)):
                if observed not in evidence:
                    replacements[observed].add(candidate)

    domains = {}
    for triple in sorted(editable | replacements.keys()):
        supported = sorted(replacements[triple])
        # Keeping evidence-disputed credits costs more than replacing or deleting them.
        domains[triple] = {triple: 4 if supported else 0, None: 2}
        domains[triple].update(dict.fromkeys(supported, 1))
    return domains


def incompatible_values(fixed, domains, ontology, *, expanded=False):
    possible = Graph()
    for triple in fixed | {value for choices in domains.values() for value in choices if value is not None}:
        possible.add(triple)
    incompatible = defaultdict(set)
    conflicts, _ = repair_conflicts(possible, ontology, expanded)
    for witnesses in conflicts:
        # shortcut: the movie validator emits at most two witnesses, revisit for higher-arity rules.
        left, right = (witnesses[0], witnesses[0]) if len(witnesses) == 1 else witnesses
        if left in fixed and right in fixed:
            raise ValueError("The fixed part of the graph violates an ontology rule.")
        incompatible[left].add(right)
        incompatible[right].add(left)
    return incompatible


def delete_only(domains, observed_conflicts):
    """Delete the assertion involved in the most remaining violations."""
    assignment = {triple: triple for triple in domains}
    remaining = observed_conflicts
    while remaining:
        counts = Counter(triple for pair in remaining for triple in pair)
        chosen = min(counts, key=lambda triple: (-counts[triple], triple))
        assignment[chosen] = None
        remaining = {pair for pair in remaining if chosen not in pair}
    return assignment


def greedy_repair(domains, fixed, incompatible, *, conflict_aware=False):
    """Assign the cheapest compatible value in triple order without backtracking."""
    selected = set(fixed)
    assignment = {}
    order = domains
    if conflict_aware:
        order = sorted(domains, key=lambda triple: len(incompatible[triple] & domains.keys()))
    for triple in order:
        choices = domains[triple]
        for value in sorted(choices, key=choices.get):
            if value not in selected and value not in incompatible[value] and not incompatible[value] & selected:
                assignment[triple] = value
                if value is not None:
                    selected.add(value)
                break
    return assignment


def exact_repair(domains, fixed, incompatible):
    """Solve the weighted CSP using forward checking and branch-and-bound."""
    components = repair_components(domains, fixed, incompatible)
    return solve_components(components, incompatible)


def repair_components(domains, fixed, incompatible):
    available = {
        triple: {value: cost for value, cost in choices.items()
                 if value not in fixed and value not in incompatible[value] and not incompatible[value] & fixed}
        for triple, choices in domains.items()
    }
    owners = defaultdict(set)
    for triple, choices in available.items():
        for value in choices:
            if value is not None:
                owners[value].add(triple)

    neighbors = {triple: set() for triple in available}
    for triple, choices in available.items():
        for value in choices:
            # A shared output triple couples its owners even without an ontology conflict.
            neighbors[triple].update(owners[value])
            for blocked in incompatible[value]:
                neighbors[triple].update(owners[blocked])
        neighbors[triple].discard(triple)

    remaining = set(available)
    components = []
    while remaining:
        first = min(remaining)
        component = {first}
        pending = [first]
        while pending:
            for neighbor in neighbors[pending.pop()] - component:
                component.add(neighbor)
                pending.append(neighbor)
        remaining.difference_update(component)
        components.append({triple: available[triple] for triple in component})
    return components


def solve_components(components, incompatible, *, count_optima=True):
    assignment = {}
    counts = []
    for component in components:
        selected, count = search_component(component, incompatible, count_optima=count_optima)
        assignment.update(selected)
        counts.append(count)
    return assignment, prod(counts) if count_optima else None


def search_component(available, incompatible, *, count_optima=True):
    best = None
    best_cost = float("inf")
    optimum_count = 0

    def search(remaining, assignment, cost):
        nonlocal best, best_cost, optimum_count
        bound = cost + sum(min(choices.values()) for choices in remaining.values())
        # Counting ties must explore equal-cost branches; otherwise prune them too.
        if bound > best_cost or (not count_optima and bound >= best_cost):
            return
        if not remaining:
            if cost < best_cost:
                best = assignment.copy()
                best_cost = cost
                optimum_count = 0
            optimum_count += 1
            return

        triple = min(remaining, key=lambda item: (len(remaining[item]), item))
        choices = remaining[triple]
        for value in sorted(choices, key=choices.get):
            reduced = {
                other: {choice: price for choice, price in options.items()
                        if (value is None or choice != value) and choice not in incompatible[value]}
                for other, options in remaining.items() if other != triple
            }
            if all(reduced.values()):
                assignment[triple] = value
                search(reduced, assignment, cost + choices[value])
                del assignment[triple]

    search(available, {}, 0)
    if best is None:
        raise ValueError("The repair CSP has no feasible assignment.")
    return best, optimum_count if count_optima else None


def cpsat_component(available, incompatible, *, time_limit=10.0):
    """Solve one component with OR-Tools CP-SAT; same model as search_component. Returns (assignment, proved)."""
    from ortools.sat.python import cp_model

    model = cp_model.CpModel()
    choose = {(triple, value): model.NewBoolVar("") for triple, choices in available.items() for value in choices}
    holders = defaultdict(list)
    for (triple, value), var in choose.items():
        holders[value].append((triple, var))
    for triple, choices in available.items():
        model.AddExactlyOne(choose[triple, value] for value in choices)
    for value, owners in holders.items():
        if value is not None and len(owners) > 1:
            model.AddAtMostOne(var for _, var in owners)  # an output triple is claimed once
        for blocked in incompatible[value]:
            for triple, var in owners:
                for other, other_var in holders.get(blocked, ()):
                    if other != triple:
                        model.AddBoolOr([var.Not(), other_var.Not()])
    model.Minimize(sum(available[triple][value] * var for (triple, value), var in choose.items()))
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_limit
    solver.parameters.num_workers = 1  # single-threaded, like search_component
    status = solver.Solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise ValueError("The repair CSP has no feasible assignment.")
    return {triple: value for (triple, value), var in choose.items() if solver.Value(var)}, status == cp_model.OPTIMAL


def run_repairs(graph, ontology, evidence, *, expanded=False, conflict_aware_baseline=False):
    observed_conflicts, incompatible_credits = repair_conflicts(graph, ontology, expanded)
    domains = candidate_domains(graph, evidence, observed_conflicts, incompatible_credits)
    fixed = set(graph) - domains.keys()
    incompatible = incompatible_values(fixed, domains, ontology, expanded=expanded)
    component_start = perf_counter()
    components = repair_components(domains, fixed, incompatible)
    component_seconds = perf_counter() - component_start
    approaches = ("deletion_only", "greedy")
    if conflict_aware_baseline:
        approaches += ("conflict_aware_greedy",)
    for method in (*approaches, "csp"):
        started = perf_counter()
        optimum_count = None
        if method == "deletion_only":
            assignment = delete_only(domains, observed_conflicts)
        elif method != "csp":
            assignment = greedy_repair(domains, fixed, incompatible,
                                       conflict_aware=method == "conflict_aware_greedy")
        else:
            assignment, optimum_count = solve_components(components, incompatible)
        elapsed = perf_counter() - started
        if method == "csp":
            elapsed += component_seconds

        repaired = Graph()
        for triple in fixed | {value for value in assignment.values() if value is not None}:
            repaired.add(triple)
        remaining_conflicts, _ = repair_conflicts(repaired, ontology, expanded)
        if remaining_conflicts:
            raise ValueError(f"{method} returned a graph with ontology violations.")
        yield method, repaired, {
            "component_count": len(components),
            "largest_component": max(map(len, components), default=0),
            "cost": sum(domains[triple][value] for triple, value in assignment.items()),
            "solver_seconds": elapsed,
            "optimal_assignments": optimum_count,
            "remaining_violations": len(remaining_conflicts),
            "edits": [
                {"original": triple_line(triple), "selected": triple_line(value) if value else None,
                 "cost": domains[triple][value], "supported_by_evidence": value in evidence if value else False}
                for triple, value in sorted(assignment.items()) if value != triple
            ],
        }


def evaluate(repaired, reference, injections, *, expanded=False):
    cases = {}
    for edit in injections:
        added, = parse_nt(data=edit["added"], preserve_literals=expanded)
        required = edit["removed"] or edit["retained"]
        original, = parse_nt(data=required, preserve_literals=expanded)
        cases[edit["family"]] = added not in repaired and original in repaired
    return {
        "recoveries": cases,
        "reference_facts_lost": len(reference - repaired),
        "nonreference_facts_remaining": len(repaired - reference),
    }


def compare(pilot, evidence_path, output, *, expanded=False):
    if output.exists():
        raise FileExistsError(f"{output} already exists. Choose a new --output directory.")
    graph = parse_nt(pilot / "damaged.nt", preserve_literals=expanded)
    ontology = Graph().parse(DATA_DIR / "schema/movie-ontology.ttl", format="turtle")
    evidence = parse_nt(evidence_path, preserve_literals=expanded)
    results = list(run_repairs(graph, ontology, evidence, expanded=expanded))

    reference = set(parse_nt(pilot / "reference.nt", preserve_literals=expanded))
    injections = json.loads((pilot / "manifest.json").read_text(encoding="utf-8"))["injections"]
    report = {}
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temporary:
        staging = Path(temporary) / "comparison"
        staging.mkdir()
        for method, repaired, details in results:
            details.update(evaluate(set(repaired), reference, injections, expanded=expanded))
            report[method] = details
            write_graph(repaired, staging / f"{method}.nt")
        (staging / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        staging.rename(output)

    for method, details in report.items():
        recovered = sum(details["recoveries"].values())
        print(f"{method}: recovered {recovered}/{len(injections)}, cost {details['cost']}, "
              f"remaining violations {details['remaining_violations']}")
    print(f"Wrote repaired graphs and report.json to {output}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pilot", type=Path, default=DATA_DIR / "pilot/film_100")
    parser.add_argument("--evidence", type=Path, default=DATA_DIR / "pilot_credit_evidence.nt")
    parser.add_argument("--output", type=Path, default=DATA_DIR / "pilot/film_100-comparison")
    parser.add_argument("--validator", choices=("pilot", "expanded"), default="pilot",
                        help="Apply this validator to all three methods (default: pilot).")
    args = parser.parse_args()
    try:
        compare(args.pilot, args.evidence, args.output, expanded=args.validator == "expanded")
    except (OSError, ValueError, ParserError) as error:
        parser.exit(1, f"Could not compare repairs: {error}\n")
