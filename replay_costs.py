"""Replay saved scorer proposals under different cost policies, without retraining any model.

Reads the scores a benchmark_scorers.py run saved (scores-<dataset>.pkl.gz) and repairs every case with the
CSP under each policy, on the same damaged graphs and seeds:
  threshold-0.5    the saved run's yes/no cut-off (must reproduce it; checked against its runs.csv)
  soft             a probability p per proposal, fitted on the calibration seeds; cost scaled from p
  threshold-0.45, threshold-0.4   sensitivity of the cut-off (chosen after seeing results; report apart)
The combined scorer "anyburl+graph_baseline" fits one logistic model on both scorers' proposals; soft only.

Soft costs (x SCALE, integers for the CSP): keep and absent cost 0 and deletion 2*SCALE as before. Taking a
proposal is worth (2p - 1) units over its alternative (keep, absent, or delete for a validator-flagged
triple), so on its own it is taken only when p > 0.5; where proposals clash, the CSP weighs them by p.
"""

import argparse
import csv
from collections import defaultdict
import json
from pathlib import Path

import numpy as np

import benchmark_hybrid as hybrid
import benchmark_scorers as scorers
import benchmark_transe as bench
import hybrid_suggestions as suggest
from benchmark_repairs import prepare_reference
from inspect_graph import DATA_DIR
from predicted_repairs import run_predicted_repairs
from validate_ontology import parse_nt

SCALE = 100
FLOORS = (0.5, 0.45, 0.4)
COMBINED = ("anyburl", "graph_baseline")


def fit_logistic(features, labels, l2=1.0, steps=50):
    """Newton-fitted L2 logistic regression on standardized features; returns p(features) as a function."""
    x = np.asarray(features, dtype=float).reshape(len(labels), -1)
    y = np.asarray(labels, dtype=float)
    if not y.any():
        return lambda rows: np.zeros(len(rows))
    mean, std = x.mean(axis=0), x.std(axis=0) + 1e-9
    z = np.hstack([np.ones((len(y), 1)), (x - mean) / std])
    w = np.zeros(z.shape[1])
    ridge = l2 * np.eye(len(w))
    ridge[0, 0] = 1e-6  # the intercept is barely shrunk, enough to keep saturated fits solvable
    for _ in range(steps):
        p = 1 / (1 + np.exp(-z @ w))
        w -= np.linalg.solve(z.T @ (z * (p * (1 - p))[:, None]) + ridge, z.T @ (p - y) + ridge @ w)

    def predict(rows):
        rows = np.asarray(rows, dtype=float).reshape(len(rows), -1)
        logits = np.hstack([np.ones((len(rows), 1)), (rows - mean) / std]) @ w
        return 1 / (1 + np.exp(-np.clip(logits, -50, 50)))
    return predict


def soft_repairs(proposals, probability):
    """proposals: (kind, observed, candidate, features); keep only p > 0.5, cost by expected gain."""
    replacements, additions = defaultdict(dict), {}
    by_kind = defaultdict(list)
    for proposal in proposals:
        by_kind[proposal[0]].append(proposal)
    scored = [(proposal, float(p)) for kind, group in by_kind.items()
              for proposal, p in zip(group, probability[kind]([f for *_, f in group]))]
    for (kind, observed, candidate, _), p in scored:
        if p <= 0.5:
            continue
        gain = round(SCALE * (2 * p - 1))
        if observed is None:
            additions[candidate] = min(additions.get(candidate, 0), -gain)
        else:
            base = 2 * SCALE if kind.startswith("flagged_") else 0  # a flagged triple's alternative is deletion
            cost = base - gain
            replacements[observed][candidate] = min(replacements[observed].get(candidate, cost), cost)
    for choices in replacements.values():
        for candidate in choices:
            additions.pop(candidate, None)
    return dict(replacements), additions


def improved_tuple(p):
    return suggest.threshold_key(p), p.observed, p.candidate, p.score


def combined_rows(found):
    """One row per (kind, observed, candidate) proposed by either scorer: both gaps, presence and agreement."""
    rows = {}
    for index, scorer in enumerate(COMBINED):
        for kind, observed, candidate, gap in found[scorer]:
            row = rows.setdefault((kind, observed, candidate), [0.0, 0.0, 0.0, 0.0])
            row[index], row[2 + index] = gap, 1.0
    return [(kind, observed, candidate, [*row, row[2] * row[3]]) for (kind, observed, candidate), row in rows.items()]


def case_proposals(saved, improved):
    """Per scorer: list of (kind, observed, candidate, features) and its labels source."""
    out = {scorer: [(k, o, c, [g]) for k, o, c, g in found] for scorer, found in saved["found"].items()}
    if all(s in saved["found"] for s in COMBINED):
        out["+".join(COMBINED)] = combined_rows(saved["found"])
    if improved is not None:
        out["improved_graph"] = [(k, o, c, [s]) for k, o, c, s in map(improved_tuple, improved)]
    return out


def correct(kind, observed, candidate, edits):
    base = kind.replace("flagged_", "")
    return bench.is_correct((bench.FIX.get(base, base), observed, candidate, 0.0), edits)


def replay(folder, dataset, output_rows, log):
    ontology = hybrid.load_ontology()
    saved = scorers.load_scores(folder, dataset)
    reference, _ = prepare_reference(parse_nt(DATA_DIR / "raw" / dataset / "data_agg.nt"), ontology)
    predicates = bench.eligible_predicates(reference, ontology)
    cases = []
    for entry in saved:
        damaged = bench.damage(reference, entry["edits"])
        improved, _ = suggest.analyze(damaged, ontology, predicates, seed=entry["seed"])
        cases.append((entry, damaged, improved, case_proposals(entry, improved)))
        log(f"{dataset} {entry['case']} loaded")

    dev = [(entry, props, improved) for entry, _, improved, props in cases if entry["split"] == "calibration"]
    names = list(cases[0][3])
    policies, fitted = {}, {}
    for scorer in names:
        labeled = defaultdict(list)
        for entry, props, _ in dev:
            for kind, observed, candidate, features in props[scorer]:
                labeled[kind].append((features, correct(kind, observed, candidate, entry["edits"])))
        fitted[scorer] = {kind: sum(ok for _, ok in rows) for kind, rows in labeled.items()}
        probability = defaultdict(lambda: (lambda rows: np.zeros(len(rows))))
        probability.update({kind: fit_logistic([f for f, _ in rows], [ok for _, ok in rows])
                            for kind, rows in labeled.items()})
        policies[scorer, "soft"] = ("soft", probability)
        if "+" in scorer:
            continue
        for floor in FLOORS:
            if scorer == "improved_graph":
                pairs = [(p, hybrid.is_correct(p, entry["edits"])) for entry, _, improved in dev for p in improved]
                policies[scorer, f"threshold-{floor}"] = (
                    "improved", suggest.calibrate_proposals(pairs, min_precision=floor))
            else:
                thresholds = {kind: bench.calibrate([(f[0], ok) for f, ok in rows], floor)
                              for kind, rows in labeled.items()}
                policies[scorer, f"threshold-{floor}"] = ("threshold", thresholds)

    for entry, damaged, improved, props in cases:
        case = {"dataset": dataset, "case": entry["case"], "split": entry["split"], "seed": entry["seed"],
                **{f"edits_{k}": sum(e.kind == k for e in entry["edits"]) for k in bench.KINDS}}
        for (scorer, variant), (how, fit) in policies.items():
            if how == "soft":
                replacements, additions = soft_repairs(props[scorer], fit)
                delete_cost = 2 * SCALE
            elif how == "improved":
                replacements, additions = suggest.select_repairs(improved, fit)
                delete_cost = 2
            else:
                replacements, additions = bench.accepted(saved_found(props[scorer]), fit)
                delete_cost = 2
            for method, repaired, details in run_predicted_repairs(damaged, ontology, replacements, additions,
                                                                   delete_cost=delete_cost):
                if method == "csp":
                    output_rows.append({**bench.grade({**case, "scorer": scorer, "variant": variant, "solver": "csp"},
                                                      entry["edits"], reference, damaged, repaired, details),
                                        "proposed_replacements": len(replacements),
                                        "proposed_additions": len(additions)})
                    break
    return {"calibration_positives": fitted}


def saved_found(props):
    return [(kind, observed, candidate, features[0]) for kind, observed, candidate, features in props]


def check_reproduces(rows, folder):
    """threshold-0.5 must equal the saved run's csp rows on every graded count."""
    keys = ("recovered", "triples_added", "false_additions", "triples_removed", "intact_reference_lost")
    with (folder / "runs.csv").open(encoding="utf-8") as stream:
        saved = {(r["dataset"], r["case"], r["scorer"]): r for r in csv.DictReader(stream) if r["solver"] == "csp"}
    for row in rows:
        if row["variant"] == "threshold-0.5" and (row["split"] != "calibration" or row["scorer"] != "improved_graph"):
            old = saved[row["dataset"], row["case"], row["scorer"]]  # improved_graph is not graded on calibration
            if any(int(old[k]) != row[k] for k in keys):
                raise ValueError(f"threshold-0.5 does not reproduce the saved run: {row['case']} {row['scorer']}")


def summarize(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[row["dataset"], row["split"], row["scorer"], row["variant"]].append(row)
    keys = ("recovered_missing", "recovered_wrong_object", "recovered_wrong_predicate", "recovered",
            "triples_added", "true_additions", "false_additions", "triples_removed", "intact_reference_lost",
            "proposed_replacements", "proposed_additions")
    return [{"dataset": d, "split": s, "scorer": m, "variant": v, "cases": len(group),
             **{k: sum(r[k] for r in group) for k in keys}}
            for (d, s, m, v), group in sorted(groups.items())]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("scores", type=Path, help="output folder of a benchmark_scorers.py run with saved scores")
    parser.add_argument("--dataset", choices=("film_100", "film_1k"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.exit(1, f"{args.output} already exists. Choose a new --output directory.\n")
    rows = []
    info = replay(args.scores, args.dataset, rows, lambda message: print(message, flush=True))
    check_reproduces(rows, args.scores)
    args.output.mkdir(parents=True)
    bench.write_csv(args.output / "runs.csv", rows)
    bench.write_csv(args.output / "summary.csv", summarize(rows))
    (args.output / "config.json").write_text(json.dumps(
        {"scores": str(args.scores), "dataset": args.dataset, "scale": SCALE, "floors": FLOORS,
         "combined": "+".join(COMBINED), **info}, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {args.output}")
