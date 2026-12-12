"""Repair an RDF graph from predicted replacements and additions with signed integer costs.

Costs are relative to the legal default: keeping an observed triple costs 0 and leaving a
proposed addition absent costs 0, so a negative cost marks an edit the predictor prefers.
"""

from numbers import Integral
from time import perf_counter

from rdflib import Graph

from compare_repairs import (
    cpsat_component, delete_only, greedy_repair, incompatible_values, repair_components, repair_conflicts,
    solve_components,
)
from prepare_pilot import triple_line

try:
    import ortools  # noqa: F401
except ImportError:  # optional: pip install -r requirements-solvers.txt
    ortools = None

METHODS = ("deletion_only", "greedy", "csp") + (("cpsat",) if ortools else ())


def signed_cost(cost):
    if isinstance(cost, bool) or not isinstance(cost, Integral):
        raise ValueError(f"Repair costs must be integers, got {cost!r}.")
    return int(cost)


def predicted_domains(graph, replacements, additions, delete_cost):
    """Return one variable per predicted observed triple or addition, plus skipped candidate count."""
    domains = {}
    dropped = 0
    for triple, choices in replacements.items():
        if triple not in graph:
            raise ValueError(f"Replacement key is not an observed triple: {triple_line(triple)}")
        domains[triple] = {triple: 0, None: signed_cost(delete_cost)}
        for value, cost in choices.items():
            cost = signed_cost(cost)
            if value is None:
                domains[triple][None] = cost
            elif value in graph:
                # An observed triple is kept or deleted by its own variable, never re-added.
                dropped += 1
            else:
                domains[triple][value] = cost
    for triple, cost in additions.items():
        cost = signed_cost(cost)
        if triple in graph:
            dropped += 1
        else:
            domains[triple] = {None: 0, triple: cost}
    return domains, dropped


def run_predicted_repairs(graph, ontology, replacements, additions, *, delete_cost=2,
                          count_optima=False, max_component=None):
    """Yield (method, repaired graph or None, report) for each name in METHODS.

    replacements maps an observed triple to {candidate triple or None (delete): signed cost};
    additions maps a triple absent from the graph to its signed cost. Observed triples that take part
    in an existing ontology violation may also be deleted at delete_cost.
    The csp result is skipped, with repaired None, when a component exceeds max_component variables.
    """
    observed = set(graph)
    domains, dropped = predicted_domains(observed, replacements, additions, delete_cost)

    # A prediction alone cannot make an otherwise untouched fact editable.
    observed_conflicts, _ = repair_conflicts(graph, ontology, expanded=True)
    for triple in {triple for witnesses in observed_conflicts for triple in witnesses}:
        domains.setdefault(triple, {triple: 0, None: signed_cost(delete_cost)})
    domains = dict(sorted(domains.items()))
    fixed = observed - domains.keys()
    incompatible = incompatible_values(fixed, domains, ontology, expanded=True)

    component_start = perf_counter()
    components = repair_components(domains, fixed, incompatible)
    component_seconds = perf_counter() - component_start
    shared = {
        "variables": len(domains),
        "component_count": len(components),
        "largest_component": max(map(len, components), default=0),
        "dropped_candidates": dropped,
    }
    for method in METHODS:
        started = perf_counter()
        optimum_count = None
        proved = method in ("csp", "cpsat")
        if method == "cpsat":
            assignment = {}
            for component in components:
                selected, optimal = cpsat_component(component, incompatible)
                assignment.update(selected)
                proved = proved and optimal
        elif method == "deletion_only":
            # Uses only conflicts already in the graph; additions stay absent.
            assignment = delete_only({triple: None for triple in domains if triple in observed}, observed_conflicts)
        elif method == "greedy":
            assignment = greedy_repair(domains, fixed, incompatible)
        elif max_component is not None and shared["largest_component"] > max_component:
            yield method, None, {**shared, "status": "skipped_large_component", "cost": None,
                                 "solver_seconds": component_seconds, "optimal_assignments": None,
                                 "remaining_violations": None, "edits": []}
            continue
        else:
            assignment, optimum_count = solve_components(components, incompatible, count_optima=count_optima)
        elapsed = perf_counter() - started + (component_seconds if method in ("csp", "cpsat") else 0)

        selected = [value for value in assignment.values() if value is not None]
        if len(set(selected)) != len(selected) or fixed & set(selected):
            raise ValueError(f"{method} selected the same output triple twice.")
        repaired = Graph()
        for triple in fixed | set(selected):
            repaired.add(triple)
        remaining_conflicts, _ = repair_conflicts(repaired, ontology, expanded=True)
        if remaining_conflicts:
            raise ValueError(f"{method} returned a graph with ontology violations.")

        edits = []
        for triple, value in assignment.items():
            default = triple if triple in observed else None
            if value != default:
                edits.append({
                    "kind": "add" if default is None else "delete" if value is None else "replace",
                    "original": triple_line(default) if default else None,
                    "selected": triple_line(value) if value else None,
                    "cost": domains[triple][value],
                })
        yield method, repaired, {
            **shared, "status": "ok",
            "cost": sum(edit["cost"] for edit in edits),
            "solver_seconds": elapsed,
            "optimal_assignments": optimum_count,
            "proved_optimal": proved,
            "remaining_violations": 0,
            "edits": sorted(edits, key=lambda edit: (edit["original"] or "", edit["selected"] or "")),
        }
