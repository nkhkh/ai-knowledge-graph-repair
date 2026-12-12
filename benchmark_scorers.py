"""Compare graph-only scorers through the same repair solvers, including CSP against OR-Tools CP-SAT.

Every scorer sees only the damaged graph (or folds of it) of the benchmark_transe cases: same split, seeds,
edit budget, candidate lists, fold masking, dev thresholds and flat costs. Scorers:
  graph_baseline, transe, distmult, complex, tucker, anyburl   benchmark_transe pipeline (fold-masked queries)
  improved_graph                                                hybrid_suggestions proposals and thresholds
Every scorer's proposals go through the same deletion_only, greedy, csp and cpsat repair. solvers.csv pairs
csp with cpsat per case: same optimum cost, solve time, and whether CP-SAT proved optimality.
"""

import argparse
from collections import defaultdict
import gzip
import json
from pathlib import Path
import pickle
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from rdflib.exceptions import ParserError

import benchmark_hybrid as hybrid
import benchmark_transe as bench
from inspect_graph import DATA_DIR
from predicted_repairs import run_predicted_repairs

EMBEDDINGS = {"transe": "TransE", "distmult": "DistMult", "complex": "ComplEx", "tucker": "TuckER"}
SCORERS = ("graph_baseline", *EMBEDDINGS, "anyburl", "improved_graph")


def embedding_factory(model_name, epochs):
    def factory(graph, context, seed):
        import gc
        from transe_model import train_embedding
        gc.freeze()  # PyKEEN runs gc.collect() every epoch; freezing the large heap keeps that cheap
        return train_embedding(graph, model_name=model_name, seed=seed, epochs=epochs)
    return factory


def factories_for(scorers, epochs, anyburl_seconds):
    found = {}
    for scorer in scorers:
        if scorer == "graph_baseline":
            found[scorer] = bench.baseline_factory
        elif scorer in EMBEDDINGS:
            found[scorer] = embedding_factory(EMBEDDINGS[scorer], epochs)
        elif scorer == "anyburl":
            from anyburl_scorer import anyburl_factory
            found[scorer] = anyburl_factory(anyburl_seconds)
    return found


def improved_runs(dataset, ontology, suggest, repairs, *, calibration_seeds, test_seeds, per_kind, min_precision,
                  log):
    """The improved_graph arm of benchmark_hybrid replay, graded on every solver."""
    reference, predicates, plans = hybrid.plans_for(dataset, ontology, calibration_seeds, test_seeds, per_kind)
    labeled, thresholds, runs = [], None, []
    for name, part, seed, edits in plans:  # calibration plans come first
        damaged = bench.damage(reference, edits)
        started = perf_counter()
        proposals, _ = suggest.analyze(damaged, ontology, predicates, seed=seed)
        seconds = perf_counter() - started
        log(f"{dataset} {name} ({part}) improved_graph scored in {seconds:.1f}s")
        if part == "calibration":
            labeled.extend((p, hybrid.is_correct(p, edits)) for p in proposals)
            continue
        if thresholds is None:
            thresholds = suggest.calibrate_proposals(labeled, min_precision=min_precision)
        replacements, additions = suggest.select_repairs(proposals, thresholds)
        case = {"dataset": dataset, "case": name, "split": part, "seed": seed,
                **{f"edits_{kind}": sum(e.kind == kind for e in edits) for kind in bench.KINDS}}
        for solver, repaired, details in repairs(damaged, ontology, replacements, additions):
            runs.append({**bench.grade({**case, "scorer": "improved_graph", "solver": solver}, edits, reference,
                                       damaged, repaired, details),
                         "proposed_replacements": len(replacements), "proposed_additions": len(additions),
                         "train_seconds": 0.0, "score_seconds": round(seconds, 3)})
    return runs, thresholds


def solver_rows(runs):
    """One row per case and scorer: csp against cpsat on the identical CSP instance."""
    paired = defaultdict(dict)
    for row in runs:
        if row["solver"] in ("csp", "cpsat"):
            paired[row["dataset"], row["split"], row["case"], row["scorer"]][row["solver"]] = row
    rows = []
    for (dataset, split, case, scorer), pair in sorted(paired.items()):
        if len(pair) == 2:
            csp, cpsat = pair["csp"], pair["cpsat"]
            rows.append({"dataset": dataset, "split": split, "case": case, "scorer": scorer,
                         "csp_cost": csp["cost"], "cpsat_cost": cpsat["cost"],
                         "same_cost": csp["cost"] == cpsat["cost"], "cpsat_proved_optimal": cpsat["proved_optimal"],
                         "same_recovered": csp["recovered"] == cpsat["recovered"],
                         "csp_seconds": csp["solver_seconds"], "cpsat_seconds": cpsat["solver_seconds"]})
    return rows


def solver_summary(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[row["dataset"], row["scorer"]].append(row)
    return [{"dataset": dataset, "scorer": scorer, "cases": len(group),
             "same_cost": sum(r["same_cost"] for r in group), "same_recovered": sum(r["same_recovered"] for r in group),
             "cpsat_proved_optimal": sum(bool(r["cpsat_proved_optimal"]) for r in group),
             "median_csp_seconds": median(r["csp_seconds"] for r in group),
             "median_cpsat_seconds": median(r["cpsat_seconds"] for r in group),
             "max_csp_seconds": max(r["csp_seconds"] for r in group),
             "max_cpsat_seconds": max(r["cpsat_seconds"] for r in group)}
            for (dataset, scorer), group in sorted(groups.items())]


def scores_path(folder, dataset):
    return folder / f"scores-{dataset}.pkl.gz"


def load_scores(folder, dataset):
    # shortcut: pickle runs code on load, so only replay score files this benchmark wrote itself.
    with gzip.open(scores_path(folder, dataset), "rb") as stream:
        return pickle.load(stream)


def benchmark(output, datasets, scorers, *, epochs, anyburl_seconds, calibration_seeds, test_seeds, folds,
              min_precision, from_scores=None, log=lambda message: print(message, flush=True)):
    """from_scores: a folder from an earlier run whose saved scores replace training."""
    if output.exists():
        raise FileExistsError(f"{output} already exists. Choose a new --output directory.")
    ontology = hybrid.load_ontology()
    factories = factories_for(scorers, epochs, anyburl_seconds)
    runs, audit, kept = [], [], {}
    config = {"version": 1, "scorers": list(scorers), "from_scores": from_scores and str(from_scores),
              "epochs": epochs, "embedding_dim": 64,
              "anyburl_seconds": anyburl_seconds, "cpsat": {"time_limit_seconds": 10.0, "workers": 1},
              "folds": folds, "min_precision": min_precision, "candidate_cap": bench.CANDIDATE_CAP, "datasets": {}}
    for dataset in datasets:
        per_kind = bench.DEFAULT_PER_KIND[dataset]
        info = {}
        if factories:
            kept[dataset] = []
            dataset_runs, dataset_audit, info = bench.run_dataset(
                dataset, ontology, factories, run_predicted_repairs, calibration_seeds=calibration_seeds,
                test_seeds=test_seeds, per_kind=per_kind, folds=folds, min_precision=min_precision, log=log,
                keep=kept[dataset], scored=from_scores and load_scores(from_scores, dataset))
            runs.extend(dataset_runs)
            audit.extend(dataset_audit)
        if "improved_graph" in scorers:
            import hybrid_suggestions
            dataset_runs, thresholds = improved_runs(
                dataset, ontology, hybrid_suggestions, run_predicted_repairs, calibration_seeds=calibration_seeds,
                test_seeds=test_seeds, per_kind=per_kind, min_precision=min_precision, log=log)
            runs.extend(dataset_runs)
            info.setdefault("thresholds", {})["improved_graph"] = thresholds
        config["datasets"][dataset] = info
    pairs = solver_rows(runs)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temporary:
        staging = Path(temporary) / "benchmark"
        staging.mkdir()
        bench.write_csv(staging / "runs.csv", runs)
        bench.write_csv(staging / "summary.csv", bench.summarize(runs, audit))
        bench.write_csv(staging / "predicate.csv", bench.predicate_rows(audit))
        bench.write_csv(staging / "edit_audit.csv", audit)
        bench.write_csv(staging / "solvers.csv", pairs)
        bench.write_csv(staging / "solver_summary.csv", solver_summary(pairs))
        for dataset, results in kept.items():
            with gzip.open(scores_path(staging, dataset), "wb") as stream:
                pickle.dump(results, stream, protocol=pickle.HIGHEST_PROTOCOL)
        (staging / "config.json").write_text(json.dumps(config, indent=2, default=str) + "\n", encoding="utf-8")
        staging.rename(output)
    if not all(row["same_cost"] for row in pairs):
        raise ValueError(f"CSP and CP-SAT disagree on an optimum cost (see {output / 'solvers.csv'}).")
    return config


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", type=Path, default=DATA_DIR / "benchmark" / "scorers-solvers-v1")
    parser.add_argument("--datasets", nargs="+", choices=("film_100", "film_1k"), default=["film_100", "film_1k"])
    parser.add_argument("--scorers", nargs="+", choices=SCORERS, default=list(SCORERS))
    parser.add_argument("--epochs", type=int, default=100)
    parser.add_argument("--anyburl-seconds", type=int, default=30, help="AnyBURL rule-learning time per model")
    parser.add_argument("--calibration-seeds", type=int, default=4)
    parser.add_argument("--test-seeds", type=int, default=6)
    parser.add_argument("--folds", type=int, default=5)
    parser.add_argument("--min-precision", type=float, default=0.5)
    parser.add_argument("--from-scores", type=Path, help="replay the scores saved in this earlier output folder")
    args = parser.parse_args()
    try:
        benchmark(args.output, args.datasets, args.scorers, epochs=args.epochs, anyburl_seconds=args.anyburl_seconds,
                  calibration_seeds=args.calibration_seeds, test_seeds=args.test_seeds, folds=args.folds,
                  min_precision=args.min_precision, from_scores=args.from_scores)
    except (OSError, ValueError, KeyError, ParserError, pickle.UnpicklingError) as error:
        parser.exit(1, f"Could not run scorer benchmark: {error}\n")
    print(f"Wrote results to {args.output}")
