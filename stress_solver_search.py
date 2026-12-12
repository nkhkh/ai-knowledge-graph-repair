"""Compare search on connected synthetic repairs with a known optimum."""

import argparse
from collections import defaultdict
from importlib import import_module
from pathlib import Path
from random import Random
import signal
import sys
from time import perf_counter

from rdflib import Namespace

from benchmark_repairs import write_csv
from benchmark_solvers import cp_sat_repair
from compare_repairs import greedy_repair, repair_components, solve_components


SIZES = (100, 250, 500, 1000)
SEEDS = (0, 1)
TIME_LIMIT = 5


def connected_repairs(size, degree, seed):
    """One matched conflict per pair certifies the optimum. Offsets connect the pairs."""
    half = size // 2
    seed_rng = Random(seed)
    offsets = [0, 1, *seed_rng.sample(range(2, half), degree - 2)]
    ex = Namespace("urn:synthetic-repair:")
    cheap = [(ex[f"a{i:04}"], ex.type, ex.person) for i in range(half)]
    expensive = [(ex[f"b{i:04}"], ex.type, ex.company) for i in range(half)]
    domains = {triple: {triple: 0, None: 1} for triple in cheap}
    domains.update({triple: {triple: 0, None: seed_rng.randint(2, 5)} for triple in expensive})
    incompatible = defaultdict(set)
    for i, first in enumerate(cheap):
        for offset in offsets:
            second = expensive[(i + offset) % half]
            incompatible[first].add(second)
            incompatible[second].add(first)
    return domains, incompatible, {**dict.fromkeys(cheap), **{triple: triple for triple in expensive}}


def expire(_signal, _frame):
    raise TimeoutError("Custom CSP search limit reached")


def bounded_csp(components, incompatible):
    previous = signal.signal(signal.SIGALRM, expire)
    try:
        signal.setitimer(signal.ITIMER_REAL, TIME_LIMIT)
        return solve_components(components, incompatible, count_optima=False)[0]
    except TimeoutError:
        return None
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def valid_cost(domains, incompatible, assignment):
    kept = {value for value in assignment.values() if value is not None}
    if assignment.keys() != domains.keys() or any(incompatible[value] & kept for value in kept):
        raise ValueError("Solver returned an invalid synthetic assignment.")
    return sum(domains[triple][value] for triple, value in assignment.items())


def benchmark(output):
    if output.exists():
        raise FileExistsError(f"Choose a fresh output directory: {output}")
    import_module("ortools.sat.python.cp_model")  # Load the optional solver before taking timings.

    sys.setrecursionlimit(max(sys.getrecursionlimit(), 2 * max(SIZES)))
    rows = []
    for size in SIZES:
        for density, degree in (("sparse", 3), ("dense", size // 6)):
            for seed in SEEDS:
                domains, incompatible, witness = connected_repairs(size, degree, seed)
                optimum = size // 2
                assert valid_cost(domains, incompatible, witness) == optimum
                shared = {"size": size, "layout": density, "seed": seed, "edges": degree * optimum,
                          "certified_optimum": optimum, "time_limit_seconds": TIME_LIMIT}
                started = perf_counter()
                greedy = greedy_repair(domains, set(), incompatible, conflict_aware=True)
                greedy_seconds = perf_counter() - started
                started = perf_counter()
                components = repair_components(domains, set(), incompatible)
                setup_seconds = perf_counter() - started
                assert len(components) == 1
                started = perf_counter()
                csp = bounded_csp(components, incompatible)
                csp_seconds = perf_counter() - started
                started = perf_counter()
                sat, sat_status, bound, sat_seconds = cp_sat_repair(components, incompatible, time_limit=TIME_LIMIT)
                for method, assignment, status, search_seconds, total_seconds, best_bound in (
                    ("conflict_aware_greedy", greedy, "heuristic", greedy_seconds, greedy_seconds, None),
                    ("csp", csp, "OPTIMAL" if csp is not None else "TIME_LIMIT", csp_seconds,
                     csp_seconds + setup_seconds, optimum if csp is not None else None),
                    ("cp_sat", sat, sat_status, sat_seconds, perf_counter() - started + setup_seconds, bound),
                ):
                    cost = valid_cost(domains, incompatible, assignment) if assignment is not None else None
                    if status == "OPTIMAL" and cost != optimum:
                        raise ValueError(f"{method} disagrees with the analytical optimum for {shared}.")
                    rows.append({**shared, "method": method, "status": status, "cost": cost,
                                 "gap": cost - optimum if cost is not None else None, "solver_bound": best_bound,
                                 "search_seconds": search_seconds, "solver_seconds": total_seconds})
                print(f"{size} {density} seed {seed}: greedy {rows[-3]['cost']}, CSP {rows[-2]['status']}, "
                      f"CP-SAT {sat_status}", flush=True)
    output.mkdir(parents=True)
    write_csv(output / "runs.csv", rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    benchmark(args.output)
