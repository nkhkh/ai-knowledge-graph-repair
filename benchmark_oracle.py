"""Isolate repair selection by supplying gold facts or gold edit options on frozen hybrid cases."""

import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from benchmark_hybrid import load_ontology, plans_for
from benchmark_transe import KINDS, damage, grade, write_csv
from hybrid_suggestions import analyze, select_repairs
from inspect_graph import DATA_DIR
from predicted_repairs import run_predicted_repairs
from prepare_pilot import triple_line


EDIT_COST = -1
SAVED = DATA_DIR / "benchmark" / "hybrid-v1-corrected"
ARMS = ("improved_graph", "graph_plus_gold_facts", "gold_actions", "graph_plus_gold_actions")
METRICS = ("recovered", *(f"recovered_{kind}" for kind in KINDS), "true_additions", "false_additions",
           "intact_reference_lost", "nonreference_remaining", "remaining_violations")


def candidate_arms(edits, graph_replacements, graph_additions):
    """Gold facts assert a triple. Gold actions also identify the observed triple to remove."""
    graph_targets = {value for choices in graph_replacements.values() for value in choices}
    supplied_facts = {edit.original: EDIT_COST for edit in edits if edit.original not in graph_targets}
    gold_replacements = {edit.added: {edit.original: EDIT_COST} for edit in edits if edit.added is not None}
    gold_additions = {edit.original: EDIT_COST for edit in edits if edit.added is None}
    mixed = {triple: choices.copy() for triple, choices in graph_replacements.items()}
    for triple, choices in gold_replacements.items():
        mixed.setdefault(triple, {}).update(choices)
    return (
        (graph_replacements, graph_additions),
        (graph_replacements, graph_additions | supplied_facts),
        (gold_replacements, gold_additions),
        (mixed, graph_additions | gold_additions),
    )


def evaluate_case(case, edits, reference, damaged, ontology, graph_replacements, graph_additions):
    for arm, (replacements, additions) in zip(ARMS, candidate_arms(edits, graph_replacements, graph_additions)):
        _, repaired, result = next(run for run in run_predicted_repairs(damaged, ontology, replacements, additions)
                                   if run[0] == "csp")
        row = grade({**case, "arm": arm, "gold": len(edits)}, edits, reference, damaged, repaired, result)
        row.update(cost=result["cost"], changed=set(repaired) != set(damaged))
        offered_facts = additions.keys() | {value for choices in replacements.values() for value in choices}
        audit = []
        for edit in edits:
            choices = replacements.get(edit.added, {})
            present = edit.original in repaired
            removed = edit.added is not None and edit.added not in repaired
            audit.append({
                **case, "arm": arm, "kind": edit.kind, "original": triple_line(edit.original),
                "injected": triple_line(edit.added) if edit.added is not None else None,
                "gold_fact_offered": edit.original in offered_facts,
                "gold_action_offered": edit.original in (additions if edit.added is None else choices),
                "replacement_alternatives": sum(c is not None and c != edit.original for c in choices),
                "original_present": present, "injected_removed": removed,
                "recovered": present and (edit.added is None or removed),
            })
        row["originals_present"] = sum(edit["original_present"] for edit in audit)
        yield row, audit


def read_rows(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def benchmark(output, datasets, *, saved=SAVED):
    if output.exists():
        raise FileExistsError(f"Choose a new output directory: {output}")
    config = json.loads((saved / "config.json").read_text(encoding="utf-8"))
    saved_runs = {(r["dataset"], r["case"]): r for r in read_rows(saved / "runs.csv")
                  if r["arm"] == "improved_graph"}
    saved_edits = defaultdict(set)
    for row in read_rows(saved / "edit_audit.csv"):
        if row["arm"] == "improved_graph":
            saved_edits[row["dataset"], row["case"]].add((row["kind"], row["original"], row["injected"]))

    ontology = load_ontology()
    runs, audit, parity = [], [], []
    for dataset in datasets:
        info = config["datasets"][dataset]
        thresholds = info["thresholds"]["improved_graph"]
        reference, predicates, plans = plans_for(dataset, ontology, config["calibration_seeds"],
                                                config["test_seeds"], info["per_kind"])
        for name, split, seed, edits in plans:
            if split == "calibration":
                continue
            key = dataset, name
            if {(e.kind, triple_line(e.original), triple_line(e.added) if e.added is not None else "")
                    for e in edits} != saved_edits[key]:
                raise ValueError(f"Injected edits differ from archived case {key}")
            damaged = damage(reference, edits)
            started = perf_counter()
            proposals, _ = analyze(damaged, ontology, predicates, seed=seed)
            graph_replacements, graph_additions = select_repairs(proposals, thresholds)
            case = {"dataset": dataset, "case": name, "split": split, "seed": seed}
            for row, detail in evaluate_case(case, edits, reference, damaged, ontology,
                                             graph_replacements, graph_additions):
                if row["arm"] == "improved_graph":
                    archived = saved_runs[key]
                    keys = {"true_additions": "reference_additions", "false_additions": "reference_absent_additions"}
                    for metric in METRICS:
                        if str(row[metric]) != archived[keys.get(metric, metric)]:
                            raise ValueError(f"Improved graph differs on {key}: {metric}")
                    parity.append({**case, "match": True})
                runs.append(row)
                audit.extend(detail)
            print(f"{dataset} {name}: {perf_counter() - started:.1f}s", flush=True)

    groups = defaultdict(list)
    for row in runs:
        groups[row["dataset"], row["split"], row["arm"]].append(row)
    summary = [{"dataset": d, "split": s, "arm": a, "cases": len(rows),
                **{k: sum(r[k] for r in rows) for k in ("gold", *METRICS, "originals_present")},
                "changed_cases": sum(r["changed"] for r in rows)}
               for (d, s, a), rows in groups.items()]
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as tmp:
        result = Path(tmp) / "oracle"
        result.mkdir()
        for name, rows in (("runs", runs), ("edit_audit", audit), ("parity", parity), ("summary", summary)):
            write_csv(result / f"{name}.csv", rows)
        (result / "config.json").write_text(json.dumps({
            "arms": ARMS, "edit_cost": EDIT_COST, "keep_cost": 0, "delete_cost": 2,
            "graph_candidates_listed_first_in_shared_domains": True, "datasets": datasets,
            "calibration_seeds_in_source": config["calibration_seeds"], "test_seeds": config["test_seeds"],
            "archived_cases_matched": len(parity),
            "source_sha256": {name: hashlib.sha256((saved / name).read_bytes()).hexdigest()
                              for name in ("config.json", "runs.csv", "edit_audit.csv")},
        }, indent=2) + "\n", encoding="utf-8")
        result.rename(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--datasets", nargs="+", choices=("film_100", "film_1k"), default=["film_100", "film_1k"])
    args = parser.parse_args()
    benchmark(args.output, args.datasets)
