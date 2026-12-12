"""Benchmark TransE against a graph-only baseline on generalized movie credit damage.

Each case damages a rule-consistent reference with three kinds of credit edits:
removed object links (missing), same-role wrong objects, and wrong predicates.
Scorers only ever see the damaged graph (or folds of it); the manifest is used
solely to create the damage and to grade the output afterwards.
"""

import argparse
from collections import Counter, defaultdict
import csv
import gc
import json
from math import ceil, log1p
from pathlib import Path
from random import Random
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import NamedTuple, Optional

from rdflib import Graph, URIRef
from rdflib.exceptions import ParserError
from rdflib.namespace import OWL, RDF, RDFS

from benchmark_repairs import prepare_reference
from compare_repairs import repair_conflicts
from inspect_graph import DATA_DIR, MOVIE
from prepare_pilot import triple_line
from validate_ontology import parse_nt


KINDS = ("missing", "wrong_object", "wrong_predicate")
FIX = {"missing": "missing", "wrong_object": "object", "wrong_predicate": "predicate"}
# Proposals on links the validator already flags are a separate context with their own threshold.
PROPOSALS = ("missing", "object", "predicate", "flagged_object", "flagged_predicate")
HITS = (1, 5, 10)
MIN_LINKS = 20
CANDIDATE_CAP = 250
POPULAR = 100
DEFAULT_PER_KIND = {"film_100": 5, "film_1k": 20}


class Edit(NamedTuple):
    kind: str
    original: tuple
    added: Optional[tuple]


def eligible_predicates(reference, ontology, min_links=MIN_LINKS):
    """Film-domain object properties with enough IRI-object links to sample from."""
    found = {}
    for predicate in sorted(ontology.subjects(RDFS.domain, MOVIE.Film)):
        ranges = list(ontology.objects(predicate, RDFS.range))
        if (predicate, RDF.type, OWL.ObjectProperty) not in ontology or len(ranges) != 1:
            continue
        links = sum(isinstance(o, URIRef) for o in reference.objects(None, predicate))
        if links >= min_links:
            found[predicate] = ranges[0]
    return found


class Context:
    """Graph-only statistics used for candidate generation and the baseline."""

    def __init__(self, graph, predicates):
        self.graph = graph
        self.predicates = predicates
        self.links = defaultdict(set)      # film -> {(predicate, object)}
        self.roles = defaultdict(set)      # (film, object) -> {predicate}
        self.films_of = defaultdict(set)   # object -> films linked to it
        self.pop = Counter()               # (predicate, object) -> films
        for predicate in predicates:
            for film, obj in graph.subject_objects(predicate):
                if isinstance(obj, URIRef):
                    self.links[film].add((predicate, obj))
                    self.roles[film, obj].add(predicate)
                    self.films_of[obj].add(film)
                    self.pop[predicate, obj] += 1
        self.overlap = defaultdict(Counter)  # film -> other film -> shared linked entities
        for films in self.films_of.values():
            for film in films:
                for other in films:
                    if other != film:
                        self.overlap[film][other] += 1
        self.pools = defaultdict(set)
        for predicate, expected in predicates.items():
            self.pools[expected].update(o for p, o in self.pop if p == predicate)
            self.pools[expected].update(o for o in graph.subjects(RDF.type, expected) if isinstance(o, URIRef))
        self.popular = {
            predicate: [o for (p, o), _ in sorted(self.pop.items(), key=lambda item: (-item[1], item[0]))
                        if p == predicate][:POPULAR]
            for predicate in predicates
        }
        self.films = sorted(set(self.links) | set(graph.subjects(RDF.type, MOVIE.Film)))
        self._near = {}

    def present(self, film, predicate):
        return {o for p, o in self.links[film] if p == predicate}

    def candidates(self, film, predicate):
        """Bounded type-compatible objects near the film (two hops) or popular for the role."""
        expected = self.predicates[predicate]
        if (film, expected) not in self._near:
            near = {o for other in self.overlap[film] for _, o in self.links[other]} & self.pools[expected]
            self._near[film, expected] = sorted(near, key=self._order)[:CANDIDATE_CAP + POPULAR]
        present = self.present(film, predicate)
        merged = set(self._near[film, expected]) | (set(self.popular[predicate]) & self.pools[expected])
        # shortcut: global popularity cap keeps search bounded, raise CANDIDATE_CAP if coverage is low.
        return sorted(merged - present, key=self._order)[:CANDIDATE_CAP]

    def _order(self, obj):
        return -len(self.films_of[obj]), obj


class GraphBaseline:
    """Co-occurrence, role popularity and cross-role ranker that never credits a triple for itself."""

    def __init__(self, context):
        self.context = context

    def score(self, triples):
        return [self._score(*triple) for triple in triples]

    def _score(self, film, predicate, obj):
        c = self.context
        if predicate not in c.predicates:
            return None
        others = c.films_of[obj] - {film}
        roles = c.roles.get((film, obj), set())
        own = 1 if roles else 0  # obj itself is shared with every film in others
        cooc = sum(c.overlap[film][other] - own for other in others)
        pop = c.pop[predicate, obj] - (predicate in roles)
        return log1p(cooc) + 0.5 * log1p(pop) + 0.25 * log1p(len(others)) + (1.0 if roles - {predicate} else 0.0)


def baseline_factory(graph, context, seed):
    return GraphBaseline(context)


def transe_factory(epochs):
    def factory(graph, context, seed):
        from transe_model import train_transe
        # PyKEEN runs gc.collect() every epoch; freezing the benchmark's large heap keeps that cheap.
        gc.freeze()
        return train_transe(graph, seed=seed, epochs=epochs)
    return factory


def split_films(reference, predicates, seed, calibration_share=0.4):
    films = sorted({f for p in predicates for f in reference.subjects(p)})
    Random(seed).shuffle(films)
    cut = round(len(films) * calibration_share)
    return {"calibration": films[:cut], "test": films[cut:]}


def recoverable_links(reference, predicates):
    """Credits whose object is also credited on another film; others leave no graph-only trace."""
    films_of = Context(reference, predicates).films_of
    return [(film, p, obj) for p in predicates for film, obj in sorted(reference.subject_objects(p))
            if isinstance(obj, URIRef) and films_of[obj] - {film}]


def sample_edits(reference, predicates, films, rng, per_kind, recoverable):
    """One edit per film, predicates cycled so every eligible role is damaged."""
    links = defaultdict(list)
    for film, predicate, obj in recoverable:
        if film in films:
            links[predicate].append((film, predicate, obj))
    role_objects = {p: sorted(o for o in set(reference.objects(None, p)) if isinstance(o, URIRef)) for p in predicates}
    order = sorted(predicates)
    rng.shuffle(order)
    used, edits = set(), []
    for kind in KINDS:
        for index in range(per_kind):
            for attempt in range(len(order)):
                predicate = order[(index + attempt + KINDS.index(kind)) % len(order)]
                pool = [t for t in links[predicate] if t[0] not in used]
                rng.shuffle(pool)
                edit = None
                for film, _, obj in pool:
                    if kind == "missing":
                        edit = Edit(kind, (film, predicate, obj), None)
                    elif kind == "wrong_object":
                        options = [o for o in role_objects[predicate] if (film, predicate, o) not in reference]
                        edit = options and Edit(kind, (film, predicate, obj), (film, predicate, rng.choice(options)))
                    else:
                        options = [q for q in sorted(predicates) if q != predicate and (film, q, obj) not in reference]
                        edit = options and Edit(kind, (film, predicate, obj), (film, rng.choice(options), obj))
                    if edit:
                        break
                if edit:
                    used.add(edit.original[0])
                    edits.append(edit)
                    break
            else:
                raise ValueError(f"No eligible film left for {kind} edits.")
    return edits


def damage(reference, edits):
    damaged = Graph()
    damaged += reference
    for edit in edits:
        if edit.original not in damaged or (edit.added is not None and edit.added in reference):
            raise ValueError(f"Invalid {edit.kind} edit.")
        damaged.remove(edit.original)
        if edit.added is not None:
            damaged.add(edit.added)
    return damaged


def standardize(values):
    """Robust within-query z-scores (median/MAD); these are ranks of evidence, not probabilities."""
    center = median(values)
    spread = median(abs(v - center) for v in values) * 1.4826
    spread = spread or sum(abs(v - center) for v in values) / len(values) or 1.0
    return [(v - center) / spread for v in values]


def rank_of(target, scored):
    """Pessimistic rank of target among (triple, score) pairs; None when not scored."""
    scores = dict(scored)
    if scores.get(target) is None:
        return None
    return 1 + sum(1 for triple, value in scored
                   if triple != target and value is not None and value >= scores[target])


def best_alternative(observed, query):
    """Best alternative and its robust gap over the observed triple, from one query context."""
    usable = [(t, s) for t, s in query if s is not None]
    if observed is not None and all(t != observed for t, _ in usable):
        return None, None
    alternatives = [(t, s) for t, s in usable if t != observed]
    if not alternatives:
        return None, None
    z = dict(zip((t for t, _ in usable), standardize([s for _, s in usable])))
    best = max(alternatives, key=lambda item: (item[1], triple_line(item[0])))[0]
    return best, z[best] - (z[observed] if observed is not None else 0.0)


def score_once(scorer, triples):
    unique = list(dict.fromkeys(triples))
    scores = scorer.score(unique) if unique else []
    if len(scores) != len(unique):
        raise ValueError("Scorer returned the wrong number of scores.")
    return dict(zip(unique, scores))


def score_case(damaged, predicates, factory, seed, folds):
    """Score every missing slot (full graph) and every observed link (model trained without its fold)."""
    timing = Counter()
    started = perf_counter()
    full_context = Context(damaged, predicates)
    model = factory(damaged, full_context, seed)
    timing["train_seconds"] += perf_counter() - started

    started = perf_counter()
    slots = {(film, p): [(film, p, o) for o in full_context.candidates(film, p)]
             for film in full_context.films for p in predicates}
    scores = score_once(model, [t for query in slots.values() for t in query])
    queries = {("missing", slot): [(t, scores[t]) for t in query] for slot, query in slots.items()}
    timing["score_seconds"] += perf_counter() - started

    links = sorted(t for p in predicates for t in damaged.triples((None, p, None)) if isinstance(t[2], URIRef))
    Random(seed).shuffle(links)
    for fold in range(folds):
        held = links[fold::folds]
        started = perf_counter()
        graph = Graph()
        graph += damaged
        for triple in held:
            graph.remove(triple)
        context = Context(graph, predicates)
        model = factory(graph, context, seed * 100 + fold + 1)
        timing["train_seconds"] += perf_counter() - started

        started = perf_counter()
        fold_queries = {}
        for film, p, o in held:
            present = full_context.links[film]
            objects = [(film, p, x) for x in context.candidates(film, p) if x != o and (p, x) not in present]
            roles = [(film, q, o) for q in sorted(predicates) if q != p and (q, o) not in present]
            fold_queries["object", (film, p, o)] = [(film, p, o), *objects]
            fold_queries["predicate", (film, p, o)] = [(film, p, o), *roles]
        scores = score_once(model, [t for query in fold_queries.values() for t in query])
        queries.update({key: [(t, scores[t]) for t in query] for key, query in fold_queries.items()})
        timing["score_seconds"] += perf_counter() - started
    return queries, timing


def proposals(queries, flagged=frozenset()):
    """One proposal per query: (proposal kind, observed or None, suggested triple, robust gap)."""
    found = []
    for (kind, key), query in queries.items():
        observed = None if kind == "missing" else key
        best, gap = best_alternative(observed, query)
        if best is not None:
            found.append(("flagged_" + kind if observed in flagged else kind, observed, best, gap))
    return found


def is_correct(proposal, edits):
    kind, observed, best, _ = proposal
    kind = kind.replace("flagged_", "")
    for edit in edits:
        if kind == "missing" and edit.kind == "missing" and best == edit.original:
            return True
        if kind != "missing" and FIX[edit.kind] == kind and observed == edit.added and best == edit.original:
            return True
    return False


def diagnose(dev):
    """How attainable precision is on dev: best precision over prefixes and where it occurs."""
    ranked = sorted(dev, key=lambda item: -item[0])
    correct, best = 0, (0.0, 0)
    for count, (_, ok) in enumerate(ranked, 1):
        correct += ok
        if correct and correct / count > best[0]:
            best = (correct / count, count)
    return {"proposals": len(dev), "correct": sum(ok for _, ok in dev),
            "best_prefix_precision": round(best[0], 4), "best_prefix_size": best[1]}


def calibrate(dev, min_precision):
    """Pick the gap threshold that maximizes correct minus false edits at attainable dev precision."""
    ranked = sorted(dev, key=lambda item: -item[0])
    best, best_net, correct = None, 0, 0
    for count, (gap, ok) in enumerate(ranked, 1):
        correct += ok
        if correct / count >= min_precision and 2 * correct - count > best_net:
            if count == len(ranked) or ranked[count][0] < gap:
                best, best_net = gap, 2 * correct - count
    return best


def accepted(found, thresholds):
    """Apply frozen thresholds; below-threshold proposals are never passed to the solver."""
    replacements, additions = {}, {}
    margin = {}
    for kind, observed, best, gap in found:
        threshold = thresholds.get(kind)
        if threshold is None or gap < threshold:
            continue
        # Cost -1 beats keep/absent (0) but never pays for deleting an intact triple (+2); evidence-scaled
        # rewards let one confident replacement buy several intact deletions in the CSP.
        cost = -1
        if kind == "missing":
            additions[best] = min(cost, additions.get(best, 0))
        elif margin.get(observed, -1) < gap - threshold:
            margin[observed] = gap - threshold
            replacements[observed] = {best: cost}
    for observed, choice in replacements.items():
        for triple in choice:
            additions.pop(triple, None)
    return replacements, additions


def default_repairs(graph, ontology, replacements, additions):
    from predicted_repairs import run_predicted_repairs
    return run_predicted_repairs(graph, ontology, replacements, additions)


def ranking_rows(case, queries, edits, thresholds, found):
    """Per gold edit: whether its query ranks the original, and whether damage-only detection fires."""
    gaps = {(kind.replace("flagged_", ""), observed if kind != "missing" else best[:2]): (kind, gap)
            for kind, observed, best, gap in found}
    rows = []
    for edit in edits:
        kind = FIX[edit.kind]
        if kind == "missing":
            key, gap_key = edit.original[:2], ("missing", edit.original[:2])
        else:
            key, gap_key = edit.added, (kind, edit.added)
        query = queries.get((kind, key), [])
        rank = rank_of(edit.original, query)
        in_candidates = any(t == edit.original for t, _ in query)
        proposal_kind, gap = gaps.get(gap_key, (kind, None))
        threshold = thresholds.get(proposal_kind)
        detected = threshold is not None and gap is not None and gap >= threshold
        rows.append({
            **case, "kind": edit.kind, "predicate": edit.original[1].split("/")[-1],
            "original": triple_line(edit.original), "injected": triple_line(edit.added) if edit.added else None,
            "in_candidates": in_candidates, "in_vocabulary": rank is not None,
            "oracle_rank": rank, "gap": None if gap is None else round(gap, 4), "detected": detected,
        })
    return rows


def grade(case, edits, reference, damaged, repaired, details):
    repaired = set(repaired)
    reference_facts = set(reference)
    damaged_facts = set(damaged)
    added = repaired - damaged_facts
    removed = damaged_facts - repaired
    originals = {edit.original for edit in edits}
    recovered = Counter(
        edit.kind for edit in edits
        if edit.original in repaired and (edit.added is None or edit.added not in repaired)
    )
    return {
        **case,
        **{f"recovered_{kind}": recovered[kind] for kind in KINDS},
        "recovered": sum(recovered.values()),
        "triples_added": len(added),
        "true_additions": len(added & reference_facts),
        "false_additions": len(added - reference_facts),
        "triples_removed": len(removed),
        "corrupt_removed": len(removed - reference_facts),
        "intact_reference_lost": len((reference_facts & damaged_facts) - repaired - originals),
        "nonreference_remaining": len(repaired - reference_facts),
        "remaining_violations": details.get("remaining_violations"),
        "solver_seconds": round(details.get("solver_seconds", 0.0), 4),
        "cost": details.get("cost"),
        "proved_optimal": details.get("proved_optimal"),
    }


def run_case(name, split, seed, reference, ontology, predicates, edits, factories, folds):
    damaged = damage(reference, edits)
    conflicts, _ = repair_conflicts(damaged, ontology, expanded=True)
    flagged = {triple for witnesses in conflicts for triple in witnesses}
    found, queries, timing = {}, {}, {}
    for scorer, factory in factories.items():
        queries[scorer], timing[scorer] = score_case(damaged, predicates, factory, seed, folds)
        found[scorer] = proposals(queries[scorer], flagged)
        # Keep only the gold queries for grading; millions of retained tuples slow later cases down.
        gold = {("missing", e.original[:2]) if e.added is None else (FIX[e.kind], e.added) for e in edits}
        queries[scorer] = {key: queries[scorer][key] for key in gold if key in queries[scorer]}
    return {"case": name, "split": split, "seed": seed, "edits": edits, "damaged": damaged, "flagged": flagged,
            "queries": queries, "found": found, "timing": timing}


def finish_case(result, dataset, reference, ontology, thresholds, repairs):
    case = {"dataset": dataset, "case": result["case"], "split": result["split"], "seed": result["seed"],
            **{f"edits_{kind}": sum(e.kind == kind for e in result["edits"]) for kind in KINDS}}
    runs, audit = [], []
    for scorer in ("validate", *result["found"]):
        if scorer == "validate":
            replacements, additions, timing = {}, {}, Counter()
        else:
            replacements, additions = accepted(result["found"][scorer], thresholds[scorer])
            timing = result["timing"][scorer]
            audit.extend(ranking_rows({**case, "scorer": scorer}, result["queries"][scorer],
                                      result["edits"], thresholds[scorer], result["found"][scorer]))
        for solver, repaired, details in repairs(result["damaged"], ontology, replacements, additions):
            if repaired is None:
                raise ValueError(f"{solver} skipped {result['case']}: {details.get('status')}")
            runs.append({
                **grade({**case, "scorer": scorer, "solver": solver}, result["edits"], reference,
                        result["damaged"], repaired, details),
                "proposed_replacements": len(replacements), "proposed_additions": len(additions),
                "train_seconds": round(timing["train_seconds"], 3),
                "score_seconds": round(timing["score_seconds"], 3),
            })
    return runs, audit


def ratio(numerator, denominator):
    return round(numerator / denominator, 4) if denominator else None


def hit_metrics(rows, prefix=""):
    total = len(rows)
    ranked = [row for row in rows if row["oracle_rank"] is not None]
    metrics = {f"{prefix}gold": total,
               f"{prefix}in_candidates": ratio(sum(r["in_candidates"] for r in rows), total),
               f"{prefix}in_vocabulary": ratio(len(ranked), total)}
    for k in HITS:
        metrics[f"{prefix}oracle_hits@{k}"] = ratio(sum(r["oracle_rank"] <= k for r in ranked), total)
    for k in HITS:
        metrics[f"{prefix}detected_hits@{k}"] = ratio(
            sum(r["detected"] and r["oracle_rank"] <= k for r in ranked), total)
    return metrics


def summarize(runs, audit):
    groups = defaultdict(list)
    for row in runs:
        groups[row["dataset"], row["split"], row["scorer"], row["solver"]].append(row)
    ranking = defaultdict(list)
    for row in audit:
        ranking[row["dataset"], row["split"], row["scorer"]].append(row)
    summary = []
    for (dataset, split, scorer, solver), rows in sorted(groups.items()):
        totals = {key: sum(row[key] or 0 for row in rows) for key in (
            *(f"edits_{k}" for k in KINDS), *(f"recovered_{k}" for k in KINDS), "recovered",
            "triples_added", "true_additions", "false_additions", "triples_removed", "corrupt_removed",
            "intact_reference_lost", "nonreference_remaining", "remaining_violations",
            "proposed_replacements", "proposed_additions")}
        edits = sum(totals[f"edits_{k}"] for k in KINDS)
        gold = ranking.get((dataset, split, scorer), [])
        summary.append({
            "dataset": dataset, "split": split, "scorer": scorer, "solver": solver, "cases": len(rows),
            **totals,
            "recovery_rate": ratio(totals["recovered"], edits),
            "addition_precision": ratio(totals["true_additions"], totals["triples_added"]),
            **{f"{kind}_{key}": value for kind in KINDS
               for key, value in hit_metrics([r for r in gold if r["kind"] == kind]).items()
               if gold and key in {"oracle_hits@1", "oracle_hits@10", "detected_hits@1"}},
            "median_train_seconds": median(row["train_seconds"] for row in rows),
            "median_score_seconds": median(row["score_seconds"] for row in rows),
            "median_solver_seconds": median(row["solver_seconds"] for row in rows),
        })
    return summary


def predicate_rows(audit):
    groups = defaultdict(list)
    for row in audit:
        for predicate in (row["predicate"], "ALL"):
            groups[row["dataset"], row["split"], row["scorer"], row["kind"], predicate].append(row)
    return [{"dataset": d, "split": s, "scorer": m, "kind": k, "predicate": p, **hit_metrics(rows)}
            for (d, s, m, k, p), rows in sorted(groups.items())]


def write_csv(path, rows):
    keys = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=keys)
        writer.writeheader()
        writer.writerows(rows)


def run_dataset(dataset, ontology, factories, repairs, *, calibration_seeds, test_seeds, per_kind, folds,
                min_precision, log=lambda message: print(message, flush=True), keep=None, scored=None):
    """keep: a list that receives every case's scored proposals; scored: such a list to replay instead of
    training (factories then only name the scorers to take from it)."""
    source = parse_nt(DATA_DIR / "raw" / dataset / "data_agg.nt")
    reference, _ = prepare_reference(source, ontology)
    predicates = eligible_predicates(reference, ontology)
    split = split_films(reference, predicates, seed=len(reference))
    recoverable = recoverable_links(reference, predicates)
    plans = [("control", "control", 0, [])]
    for seed in range(calibration_seeds + test_seeds):
        part = "calibration" if seed < calibration_seeds else "test"
        edits = sample_edits(reference, predicates, set(split[part]), Random(seed), per_kind, recoverable)
        plans.append((f"seed-{seed:02d}", part, seed, edits))

    results = []
    if scored is not None:
        for saved, (name, part, seed, edits) in zip(scored, plans, strict=True):
            if (saved["case"], saved["edits"]) != (name, edits):
                raise ValueError(f"Saved scores do not match the {dataset} plan at {name}.")
            pick = {key: {s: saved[key][s] for s in factories} for key in ("found", "queries", "timing")}
            results.append({**saved, **pick, "damaged": damage(reference, edits)})
    for name, part, seed, edits in plans if scored is None else ():
        started = perf_counter()
        results.append(run_case(name, part, seed, reference, ontology, predicates, edits, factories, folds))
        log(f"{dataset} {name} ({part}) scored in {perf_counter() - started:.1f}s")
    if keep is not None:
        keep.extend({k: v for k, v in r.items() if k != "damaged"} for r in results)

    thresholds, diagnostics = {}, {}
    for scorer in factories:
        dev = defaultdict(list)
        for result in results:
            if result["split"] == "calibration":
                for proposal in result["found"][scorer]:
                    dev[proposal[0]].append((proposal[3], is_correct(proposal, result["edits"])))
        thresholds[scorer] = {kind: calibrate(dev[kind], min_precision) for kind in PROPOSALS}
        diagnostics[scorer] = {kind: diagnose(dev[kind]) for kind in PROPOSALS}

    runs, audit = [], []
    for result in results:
        case_runs, case_audit = finish_case(result, dataset, reference, ontology, thresholds, repairs)
        runs.extend(case_runs)
        audit.extend(case_audit)

    originals = {part: {triple_line(e.original) for r in results if r["split"] == part for e in r["edits"]}
                 for part in ("calibration", "test")}
    config = {
        "reference_triples": len(reference),
        "eligible_predicates": {p.split("/")[-1]: r.split("/")[-1] for p, r in predicates.items()},
        "recoverable_credit_share": ratio(len(recoverable), sum(
            isinstance(o, URIRef) for p in predicates for o in reference.objects(None, p))),
        "films": {part: len(films) for part, films in split.items()},
        "distinct_edit_originals": {part: len(values) for part, values in originals.items()},
        "originals_shared_between_splits": len(originals["calibration"] & originals["test"]),
        "films_shared_between_splits": len(set(split["calibration"]) & set(split["test"])),
        "thresholds": thresholds,
        "calibration_diagnostics": diagnostics,
        "per_kind": per_kind, "calibration_seeds": calibration_seeds, "test_seeds": test_seeds,
    }
    return runs, audit, config


def benchmark(output, datasets, *, factories, repairs=default_repairs, calibration_seeds, test_seeds,
              per_kind=None, folds=5, min_precision=0.5, settings=None):
    if output.exists():
        raise FileExistsError(f"{output} already exists. Choose a new --output directory.")
    ontology = Graph().parse(DATA_DIR / "schema/movie-ontology.ttl", format="turtle")
    runs, audit, config = [], [], {"version": 1, "folds": folds, "min_precision": min_precision,
                                   "candidate_cap": CANDIDATE_CAP, "popular_per_role": POPULAR,
                                   "min_links": MIN_LINKS, **(settings or {}), "datasets": {}}
    for dataset in datasets:
        dataset_runs, dataset_audit, config["datasets"][dataset] = run_dataset(
            dataset, ontology, factories, repairs, calibration_seeds=calibration_seeds, test_seeds=test_seeds,
            per_kind=(per_kind or DEFAULT_PER_KIND)[dataset], folds=folds, min_precision=min_precision)
        runs.extend(dataset_runs)
        audit.extend(dataset_audit)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temporary:
        staging = Path(temporary) / "benchmark"
        staging.mkdir()
        write_csv(staging / "runs.csv", runs)
        write_csv(staging / "summary.csv", summarize(runs, audit))
        write_csv(staging / "predicate.csv", predicate_rows(audit))
        write_csv(staging / "edit_audit.csv", audit)
        (staging / "config.json").write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
        staging.rename(output)
    return config


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DATA_DIR / "benchmark" / "transE-generalized-v1")
    parser.add_argument("--datasets", nargs="+", choices=("film_100", "film_1k"), default=["film_100", "film_1k"])
    parser.add_argument("--calibration-seeds", type=int, default=4)
    parser.add_argument("--test-seeds", type=int, default=6)
    parser.add_argument("--folds", type=int, default=5, help="held-out folds for judging observed links")
    parser.add_argument("--epochs", type=int, default=100)
    parser.add_argument("--min-precision", type=float, default=0.5,
                        help="dev precision an edit kind must reach before it is enabled")
    args = parser.parse_args()
    try:
        config = benchmark(
            args.output, args.datasets,
            factories={"graph_baseline": baseline_factory, "transe": transe_factory(args.epochs)},
            calibration_seeds=args.calibration_seeds, test_seeds=args.test_seeds, folds=args.folds,
            min_precision=args.min_precision, settings={"epochs": args.epochs, "embedding_dim": 64},
        )
    except (OSError, ValueError, ParserError) as error:
        parser.exit(1, f"Could not run TransE benchmark: {error}\n")
    print(json.dumps(config, indent=2))
    print(f"Wrote results to {args.output}")
