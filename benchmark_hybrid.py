"""Benchmark graph-only repair arms against externally verified proposals on the saved TransE damage.

prepare: rebuild the saved TransE benchmark cases (same split, seeds, edit budget and damaged graphs),
calibrate the improved graph scorer on the dev seeds, and write a blind, capped evidence packet.
replay: rerun three matched arms through the same CSP and grade them against the reference:
  graph_baseline     benchmark_transe co-occurrence ranking and calibration (parity with the saved run)
  improved_graph     hybrid_suggestions proposals, dev thresholds and select_repairs
  improved_evidence  improved_graph plus hybrid_evidence.apply_evidence on the packet's investigations
Without --packet only the two graph arms run.

The packet holds only damaged-graph content under opaque ids; dataset, case, split and seed live in
private/manifest.json. "Reference-absent" additions are absent from the curated reference, which is
not the same as false in the world.
"""

import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import json
from pathlib import Path
from random import Random
import secrets
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from rdflib import Graph, URIRef
from rdflib.exceptions import ParserError

import benchmark_transe as bench
from benchmark_repairs import prepare_reference
from inspect_graph import DATA_DIR
from prepare_pilot import triple_line
from validate_ontology import parse_nt


SAVED = DATA_DIR / "benchmark" / "transE-generalized-v1"
ARMS = ("graph_baseline", "improved_graph", "improved_evidence")
PACKET_FORMAT = "kg-repair-evidence-packet/1"
PARITY_KEYS = ("recovered_missing", "recovered_wrong_object", "recovered_wrong_predicate", "recovered",
               "triples_added", "true_additions", "false_additions", "triples_removed", "corrupt_removed",
               "intact_reference_lost", "nonreference_remaining", "remaining_violations",
               "proposed_replacements", "proposed_additions")
INSTRUCTIONS = """\
Each investigation is one separate case about one film. Research only that film with public web sources,
and never reuse findings from one investigation in another. For every query, decide whether a public
source supports one of the listed candidate triples (or the observed triple itself) and write one JSON
object per line (JSONL) with:
  query_id    exactly as given in this packet
  candidate   the [subject, predicate, object] IRIs you found support for (a listed candidate, the observed
              triple, or another triple for the same film and allowed predicate)
  source_url  https page you read (not dbpedia.org); Wikipedia/Wikidata are allowed but flagged
  quote       12-600 characters copied verbatim, naming the film, the person or company, and the role
  labels      optional {"object": "<label>"}, required when the object is not a listed candidate
  old_fact    optional {"relation": "contradiction" | "complete_listing", "source_url", "quote"} showing
              the observed triple is wrong
Write nothing for a query you cannot support; absence is fine. Do not invent quotes or URLs.
"""


def load_ontology():
    return Graph().parse(DATA_DIR / "schema/movie-ontology.ttl", format="turtle")


def plans_for(dataset, ontology, calibration_seeds, test_seeds, per_kind):
    """Reference, predicates and cases exactly as benchmark_transe.run_dataset builds them."""
    reference, _ = prepare_reference(parse_nt(DATA_DIR / "raw" / dataset / "data_agg.nt"), ontology)
    predicates = bench.eligible_predicates(reference, ontology)
    split = bench.split_films(reference, predicates, seed=len(reference))
    recoverable = bench.recoverable_links(reference, predicates)
    plans = [("control", "control", 0, [])]
    for seed in range(calibration_seeds + test_seeds):
        part = "calibration" if seed < calibration_seeds else "test"
        edits = bench.sample_edits(reference, predicates, set(split[part]), Random(seed), per_kind, recoverable)
        plans.append((f"seed-{seed:02d}", part, seed, edits))
    # Dev seeds first, so thresholds are frozen before any held-out case is scored.
    plans.sort(key=lambda plan: plan[1] != "calibration")
    return reference, predicates, plans


def is_correct(proposal, edits):
    return bench.is_correct((bench.FIX[proposal.kind], proposal.observed, proposal.candidate, proposal.score), edits)


def as_query_proposal(proposal):
    return {"kind": proposal.kind, "observed": proposal.observed, "candidate": proposal.candidate,
            "score": proposal.score, "flagged": proposal.flagged}


def digest(*parts):
    return hashlib.sha256("\n".join(map(str, parts)).encode()).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def film_needs(proposals):
    """Films ranked by graph need per proposal kind (and 'any'): ontology-flagged first, then score."""
    best = defaultdict(dict)
    for p in proposals:
        film, need = p.candidate[0], (p.flagged, p.score)
        for kind in (p.kind, "any"):
            if need > best[kind].get(film, (False, float("-inf"))):
                best[kind][film] = need
    return {kind: [film for film, _ in sorted(films.items(), key=lambda item: (not item[1][0], -item[1][1],
                                                                               str(item[0])))]
            for kind, films in best.items()}


def allocate(needs, datasets, per_kind_films, control_films):
    """Precommitted allocation of unique films: per dataset, per_kind_films per kind from held-out cases
    (round-robin across cases, rotated per kind) and control_films from the unchanged control case.
    A kind short of held-out films falls back to the control case, which measures collateral risk."""
    used, chosen = set(), []

    def take(dataset, case, kind, group):
        for film in needs.get((dataset, case), {}).get(kind, ()):
            if film not in used:
                used.add(film)
                chosen.append((dataset, case, film, group))
                return True
        return False

    for dataset in datasets:
        tests = sorted(case for d, case in needs if d == dataset and case != "control")
        for index, kind in enumerate(bench.KINDS):
            offset = (index * per_kind_films) % len(tests) if tests else 0
            order, filled = tests[offset:] + tests[:offset], 0
            while filled < per_kind_films:
                before = filled
                for case in order:
                    if filled < per_kind_films and take(dataset, case, kind, kind):
                        filled += 1
                if filled == before:
                    break
            while filled < per_kind_films and take(dataset, "control", kind, f"{kind}_control_fallback"):
                filled += 1
        for _ in range(control_films):
            take(dataset, "control", "any", "control")
    return chosen


def case_queries(evidence, damaged, ontology, predicates, proposals, films, query_limit):
    """Capped build_queries output for each selected film, in build_queries priority order."""
    wanted = {str(film): [] for film in films}
    selected = [as_query_proposal(p) for p in proposals if str(p.candidate[0]) in wanted]
    # Large limit: build_queries also queues conflicts on other films, which are filtered out here.
    for query in evidence.build_queries(damaged, ontology, predicates, selected, limit=len(selected) + 10**6):
        film = query["subject"]["iri"]
        if film in wanted and len(wanted[film]) < query_limit:
            wanted[film].append(query)
    return wanted


def scoped(investigation, queries):
    """Rewrite build_queries ids (a hash of the triple, equal across cases) into packet-unique ids."""
    return [{**query, "query_id": f"{investigation}-q{n}"} for n, query in enumerate(queries, 1)]


def prepare(output, datasets, *, suggest, evidence, calibration_seeds=4, test_seeds=6, per_kind=None,
            min_precision=0.5, per_kind_films=3, control_films=1, query_limit=4, salt=None,
            log=lambda message: print(message, flush=True)):
    if output.exists():
        raise FileExistsError(f"{output} already exists. Choose a new --output directory.")
    ontology = load_ontology()
    salt = salt or secrets.token_hex(16)
    state, needs, thresholds = {}, {}, {}
    for dataset in datasets:
        reference, predicates, plans = plans_for(dataset, ontology, calibration_seeds, test_seeds,
                                                 (per_kind or bench.DEFAULT_PER_KIND)[dataset])
        labeled = []
        for name, part, seed, edits in plans:
            started = perf_counter()
            proposals, _ = suggest.analyze(bench.damage(reference, edits), ontology, predicates, seed=seed)
            if part == "calibration":
                labeled.extend((p, is_correct(p, edits)) for p in proposals)
            else:
                # Thresholds are fitted before held-out proposals exist; selection never reads them back.
                if dataset not in thresholds:
                    thresholds[dataset] = suggest.calibrate_proposals(labeled, min_precision=min_precision)
                needs[dataset, name] = film_needs(proposals)
                state[dataset, name] = (seed, part, edits, proposals)
            log(f"prepare {dataset} {name} analyzed in {perf_counter() - started:.1f}s")
        state[dataset] = (reference, predicates)

    chosen = allocate(needs, datasets, per_kind_films, control_films)
    by_case = defaultdict(list)
    for dataset, case, film, group in chosen:
        by_case[dataset, case].append((film, group))
    investigations, private = [], {}
    for (dataset, case), films in sorted(by_case.items()):
        seed, part, edits, proposals = state[dataset, case]
        reference, predicates = state[dataset]
        damaged = bench.damage(reference, edits)
        queries = case_queries(evidence, damaged, ontology, predicates, proposals, [f for f, _ in films], query_limit)
        case_id = digest(salt, dataset, case)[:12]
        for film, group in films:
            investigation = digest(salt, case_id, film)[:12]
            investigations.append({"investigation_id": investigation, "case_id": case_id, "film": str(film),
                                   "queries": scoped(investigation, queries[str(film)])})
            private[investigation] = {"dataset": dataset, "case": case, "split": part, "seed": seed,
                                      "film": str(film), "group": group,
                                      "original_query_ids": [q["query_id"] for q in queries[str(film)]]}
    investigations.sort(key=lambda item: item["investigation_id"])
    packet = {"format": PACKET_FORMAT, "instructions": INSTRUCTIONS, "investigations": investigations}
    settings = {"datasets": list(datasets), "calibration_seeds": calibration_seeds, "test_seeds": test_seeds,
                "per_kind": {d: (per_kind or bench.DEFAULT_PER_KIND)[d] for d in datasets},
                "min_precision": min_precision, "per_kind_films": per_kind_films,
                "control_films": control_films, "query_limit": query_limit}
    manifest = {"salt": salt, "packet_sha256": digest(canonical(packet)), "settings": settings,
                "improved_thresholds": thresholds, "investigations": private,
                "allocation": Counter(f"{d}/{g}" for d, _, _, g in chosen)}

    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temporary:
        staging = Path(temporary) / "packet"
        (staging / "private").mkdir(parents=True)
        (staging / "packet.json").write_text(json.dumps(packet, indent=2) + "\n", encoding="utf-8")
        (staging / "private" / "manifest.json").write_text(
            json.dumps(manifest, indent=2, default=str) + "\n", encoding="utf-8")
        staging.rename(output)
    return packet, manifest


def load_packet(packet_dir):
    packet = json.loads((packet_dir / "packet.json").read_text(encoding="utf-8"))
    manifest = json.loads((packet_dir / "private" / "manifest.json").read_text(encoding="utf-8"))
    if packet.get("format") != PACKET_FORMAT or digest(canonical(packet)) != manifest["packet_sha256"]:
        raise ValueError("packet.json does not match its private manifest.")
    return packet, manifest


def route_evidence(records, packet):
    """Group evidence by investigation; records naming no packet query are never applied."""
    owner = {q["query_id"]: inv["investigation_id"] for inv in packet["investigations"] for q in inv["queries"]}
    routed, unroutable = defaultdict(list), []
    for index, record in enumerate(records):
        query = record.get("query_id") if isinstance(record, dict) else None
        if isinstance(query, str) and query in owner:
            routed[owner[query]].append(record)
        else:
            unroutable.append({"record": index, "reason": "unknown_query_id" if isinstance(record, dict)
                               and "_invalid_json_line" not in record else "malformed_record"})
    if records and not routed:
        raise ValueError("No evidence record names a query in this packet; wrong packet or malformed file.")
    return routed, unroutable


def gold_key(edit, arm):
    if edit.kind == "missing":
        return "missing", edit.original[:2]
    return (bench.FIX[edit.kind] if arm == "graph_baseline" else edit.kind), edit.added


def query_scope(query):
    """The improved-arm gold key a packet query is about (gold_key(edit, "improved_graph") form)."""
    if query["kind"] == "missing":
        return "missing", (URIRef(query["subject"]["iri"]), URIRef(query["predicate"]["iri"]))
    return query["kind"], tuple(map(URIRef, query["observed"]))


def edit_scope(queries, accepted):
    """Per gold key: candidates the researcher was shown, accepted add/replace candidates they brought,
    and whether they confirmed the observed triple. Only the query for that exact slot and kind counts."""
    scope, by_id = {}, {}
    for query in queries:
        slot = scope.setdefault(query_scope(query), {"packet": set(), "evidence": set(), "confirmed": False})
        slot["packet"].update(triple_line(tuple(map(URIRef, c["triple"]))) for c in query["candidates"])
        by_id[query["query_id"]] = slot
    for entry in accepted:
        if entry["action"] == "confirm":
            by_id[entry["query_id"]]["confirmed"] = True
        else:
            by_id[entry["query_id"]]["evidence"].add(entry["candidate"])
    return scope


def edit_rows(case, arm, edits, candidates, replacements, additions, repaired, films=frozenset(), scope=None):
    """Per gold edit: candidate recall, detection by the selected repairs, and exact recovery.

    in_candidates is the arm's graph shortlist for the slot, plus (evidence arm only) accepted verified
    add/replace candidates from the packet query for that same slot. films/scope describe what was sent out.
    """
    rows = []
    added_slots = {t[:2]: t for t in additions}
    evidence_arm = arm == "improved_evidence"
    for edit in edits:
        slot = (scope or {}).get(gold_key(edit, "improved_graph"))
        line = triple_line(edit.original)
        brought = evidence_arm and slot is not None and line in slot["evidence"]
        if edit.kind == "missing":
            detected = edit.original[:2] in added_slots
            selected = edit.original if edit.original in additions else added_slots.get(edit.original[:2])
        else:
            detected = edit.added in replacements
            selected = next(iter(replacements[edit.added]), None) if detected else None
        rows.append({
            **case, "arm": arm, "kind": edit.kind, "predicate": edit.original[1].split("/")[-1],
            "original": triple_line(edit.original), "injected": triple_line(edit.added) if edit.added else None,
            "in_candidates": edit.original in candidates.get(gold_key(edit, arm), ()) or brought,
            "investigated": str(edit.original[0]) in films,
            "queried_slot": slot is not None,
            "in_packet_candidates": slot is not None and line in slot["packet"],
            "in_verified_evidence": brought,
            "evidence_confirmed_observed": evidence_arm and slot is not None and slot["confirmed"],
            "detected": detected,
            "selected_correct": selected == edit.original,
            "original_present": edit.original in repaired,
            "recovered": edit.original in repaired and (edit.added is None or edit.added not in repaired),
        })
    return rows


def run_arm(case, arm, result, reference, ontology, repairs, replacements, additions, candidates, extra,
            films=frozenset(), scope=None):
    for solver, repaired, details in repairs(result["damaged"], ontology, replacements, additions):
        if solver != "csp":
            continue
        if repaired is None:
            raise ValueError(f"csp skipped {case['case']}: {details.get('status')}")
        row = bench.grade({**case, "arm": arm, "solver": solver}, result["edits"], reference,
                          result["damaged"], repaired, details)
        row["reference_additions"] = row.pop("true_additions")
        row["reference_absent_additions"] = row.pop("false_additions")
        row["clean"] = row["triples_added"] == row["triples_removed"] == 0
        row.update(extra, proposed_replacements=len(replacements), proposed_additions=len(additions))
        return row, edit_rows(case, arm, result["edits"], candidates, replacements, additions, set(repaired),
                              films, scope)
    raise ValueError("repairs yielded no csp result.")


def replay(output, datasets, *, suggest, evidence=None, packet_dir=None, evidence_path=None, verified_passages=None,
           semantic_approvals=None, repairs=None, require_parity=False,
           calibration_seeds=4, test_seeds=6, per_kind=None, folds=5, min_precision=0.5, saved=SAVED,
           log=lambda message: print(message, flush=True)):
    if output.exists():
        raise FileExistsError(f"{output} already exists. Choose a new --output directory.")
    if repairs is None:
        from predicted_repairs import run_predicted_repairs as repairs
    packet = manifest = None
    routed, unroutable, records = {}, [], []
    if packet_dir is not None:
        packet, manifest = load_packet(packet_dir)
        settings = manifest["settings"]
        if (settings["calibration_seeds"], settings["test_seeds"], settings["min_precision"]) != (
                calibration_seeds, test_seeds, min_precision) or not set(datasets) <= set(settings["datasets"]):
            raise ValueError("Replay settings differ from the packet's prepare settings.")
        per_kind = settings["per_kind"]
        if evidence_path is not None:
            records = evidence.load_evidence(evidence_path)
            routed, unroutable = route_evidence(records, packet)
    elif evidence_path is not None:
        raise ValueError("--evidence needs --packet.")
    by_inv = {inv["investigation_id"]: inv for inv in packet["investigations"]} if packet else {}
    per_case = defaultdict(list)
    for investigation, info in (manifest or {}).get("investigations", {}).items():
        per_case[info["dataset"], info["case"]].append(investigation)

    ontology = load_ontology()
    runs, audit, evidence_audit, config = [], [], [], {
        "version": 1, "arms": list(ARMS if evidence_path else ARMS[:2]), "solver": "csp", "folds": folds,
        "min_precision": min_precision, "calibration_seeds": calibration_seeds, "test_seeds": test_seeds,
        "metric_notes": {
            "reference_absent_additions": "added triples absent from the curated reference; not verified "
                                          "false in the world",
            "detection_rate": "gold edits whose damaged slot or triple received a selected repair / all gold edits",
            "candidate_recall": "gold originals in the arm's graph shortlist for that slot (evidence arm: plus "
                                "accepted add/replace candidates from the same-slot packet query) / all gold edits",
            "packet_candidate_recall": "gold originals listed as candidates in the same-slot packet query",
            "verified_evidence_recall": "gold originals accepted as add/replace from the same-slot packet query",
            "original_present_rate": "gold originals in the output, even if the injected triple was kept",
            "investigated_*": "the same metrics restricted to gold edits on films sent for external research",
            "clean": "case output equals its damaged input (no additions or removals)",
            "externally_queried_fraction": "improved proposals on films sent for external research / all",
        },
        "packet": None if packet is None else {"sha256": manifest["packet_sha256"],
                                               "investigations": len(packet["investigations"]),
                                               "evidence_records": len(records), "unroutable": len(unroutable),
                                               "evidence_sha256": evidence_path and hashlib.sha256(
                                                   Path(evidence_path).read_bytes()).hexdigest(),
                                               "verified_passages_sha256": verified_passages is not None
                                               and digest(canonical(sorted(verified_passages))) or None,
                                               "semantic_approvals_sha256": semantic_approvals is not None
                                               and digest(canonical(sorted(semantic_approvals))) or None},
        "datasets": {},
    }
    saved_runs = {}
    if (saved / "runs.csv").exists():
        with (saved / "runs.csv").open(encoding="utf-8") as stream:
            saved_runs = {(r["dataset"], r["case"]): r for r in csv.DictReader(stream)
                          if r["scorer"] == "graph_baseline" and r["solver"] == "csp"}
    saved_config = json.loads((saved / "config.json").read_text(encoding="utf-8")) \
        if (saved / "config.json").exists() else {"datasets": {}}

    for dataset in datasets:
        kinds = (per_kind or bench.DEFAULT_PER_KIND)[dataset]
        reference, predicates, plans = plans_for(dataset, ontology, calibration_seeds, test_seeds, kinds)
        held, base_dev, labeled = [], defaultdict(list), []
        thresholds = {}
        info = {"eligible_predicates": sorted(p.split("/")[-1] for p in predicates), "per_kind": kinds}

        def score(plan):
            name, part, seed, edits = plan
            started = perf_counter()
            result = bench.run_case(name, part, seed, reference, ontology, predicates, edits,
                                    {"graph_baseline": bench.baseline_factory}, folds)
            base_seconds = perf_counter() - started
            started = perf_counter()
            proposals, queries = suggest.analyze(result["damaged"], ontology, predicates, seed=seed)
            gold = {gold_key(e, "improved_graph") for e in edits}
            result.update(proposals=proposals, improved_queries={k: set(queries[k]) for k in gold if k in queries},
                          improved_seconds=perf_counter() - started, base_seconds=base_seconds)
            log(f"replay {dataset} {name} ({part}) scored in {base_seconds + result['improved_seconds']:.1f}s")
            return result

        def finish(result):
            case = {"dataset": dataset, "case": result["case"], "split": result["split"], "seed": result["seed"],
                    **{f"edits_{k}": sum(e.kind == k for e in result["edits"]) for k in bench.KINDS}}
            timing = result["timing"]["graph_baseline"]
            base_candidates = {key: {t for t, _ in query}
                               for key, query in result["queries"]["graph_baseline"].items()}
            improved = suggest.select_repairs(result["proposals"], thresholds["improved_graph"])
            investigations = per_case.get((dataset, result["case"]), [])
            films = {manifest["investigations"][i]["film"] for i in investigations}
            queried = sum(str(p.candidate[0]) in films for p in result["proposals"])
            shared = {"proposals": len(result["proposals"]), "score_seconds": round(result["improved_seconds"], 3),
                      "investigated_films": len(films), "queried_proposals": queried,
                      "gold_edits_investigated": sum(str(e.original[0]) in films for e in result["edits"])}
            if investigations:
                verify_packet(evidence, result, ontology, predicates, investigations, by_inv, manifest)
            accepted = []
            if evidence_path is not None:
                started = perf_counter()
                replacements, additions = improved
                for investigation in sorted(investigations):
                    replacements, additions, notes = evidence.apply_evidence(
                        result["damaged"], ontology, by_inv[investigation]["queries"],
                        routed.get(investigation, []), replacements, additions,
                        verified_passages=verified_passages, semantic_approvals=semantic_approvals)
                    evidence_audit.append({"investigation_id": investigation, **notes})
                    accepted.extend(notes["accepted"])
                evidence_seconds = perf_counter() - started
            scope = edit_scope([q for i in investigations for q in by_inv[i]["queries"]], accepted)
            rows = [run_arm(case, "graph_baseline", result, reference, ontology, repairs,
                            *bench.accepted(result["found"]["graph_baseline"], thresholds["graph_baseline"]),
                            base_candidates, {"proposals": len(result["found"]["graph_baseline"]),
                                              "score_seconds": round(result["base_seconds"], 3),
                                              "train_seconds": round(timing["train_seconds"], 3)}, films, scope)]
            rows.append(run_arm(case, "improved_graph", result, reference, ontology, repairs, *improved,
                                result["improved_queries"], shared, films, scope))
            if evidence_path is not None:
                rows.append(run_arm(case, "improved_evidence", result, reference, ontology, repairs, replacements,
                                    additions, result["improved_queries"],
                                    {**shared, "evidence_seconds": round(evidence_seconds, 3),
                                     "evidence_records": sum(len(routed.get(i, [])) for i in investigations)},
                                    films, scope))
            for row, edit_audit in rows:
                runs.append(row)
                audit.extend(edit_audit)

        for plan in plans:
            result = score(plan)
            if result["split"] == "calibration":
                held.append(result)
                for found in result["found"]["graph_baseline"]:
                    base_dev[found[0]].append((found[3], bench.is_correct(found, result["edits"])))
                labeled.extend((p, is_correct(p, result["edits"])) for p in result["proposals"])
                continue
            if not thresholds:
                thresholds["graph_baseline"] = {k: bench.calibrate(base_dev[k], min_precision) for k in bench.PROPOSALS}
                thresholds["improved_graph"] = suggest.calibrate_proposals(labeled, min_precision=min_precision)
                if manifest and canonical(thresholds["improved_graph"]) != canonical(
                        manifest["improved_thresholds"].get(dataset)):
                    raise ValueError(f"{dataset} improved thresholds differ from the packet's prepare run.")
                for done in held:
                    finish(done)
                held = []
            finish(result)
        info["thresholds"] = thresholds
        saved_thresholds = saved_config["datasets"].get(dataset, {}).get("thresholds", {}).get("graph_baseline")
        saved_info = saved_config["datasets"].get(dataset, {})
        info["comparable_to_saved"] = (saved_config.get("folds"), saved_config.get("min_precision"),
                                       saved_info.get("calibration_seeds"), saved_info.get("test_seeds"),
                                       saved_info.get("per_kind")) == (folds, min_precision, calibration_seeds,
                                                                       test_seeds, kinds)
        info["baseline_thresholds_match_saved"] = None if saved_thresholds is None \
            else saved_thresholds == thresholds["graph_baseline"]
        if not info["comparable_to_saved"]:
            saved_runs = {key: row for key, row in saved_runs.items() if key[0] != dataset}
        config["datasets"][dataset] = info

    if config["packet"] is not None:
        config["packet"].update({status: sum(len(item.get(status, [])) for item in evidence_audit)
                                 for status in ("accepted", "abstained", "rejected")},
                                passage_verification="not_performed" if verified_passages is None else "required",
                                semantic_verification="not_performed" if semantic_approvals is None else "required")
    parity = parity_rows(runs, saved_runs)
    config["parity"] = {"saved": str(saved), "compared_cases": len(parity),
                        "mismatched_cases": sum(not row["match"] for row in parity)}
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temporary:
        staging = Path(temporary) / "replay"
        staging.mkdir()
        bench.write_csv(staging / "runs.csv", runs)
        bench.write_csv(staging / "summary.csv", summarize(runs, audit))
        bench.write_csv(staging / "predicate.csv", predicate_rows(audit))
        bench.write_csv(staging / "edit_audit.csv", audit)
        if parity:
            bench.write_csv(staging / "parity.csv", parity)
        if packet is not None:
            (staging / "evidence_audit.json").write_text(json.dumps(
                {"unroutable": unroutable, "investigations": evidence_audit}, indent=2) + "\n", encoding="utf-8")
            (staging / "provenance.json").write_text(json.dumps(
                provenance(packet, manifest, routed, unroutable, evidence_audit, verified_passages,
                           semantic_approvals), indent=2) + "\n", encoding="utf-8")
        (staging / "config.json").write_text(json.dumps(config, indent=2, default=str) + "\n", encoding="utf-8")
        staging.rename(output)
    # Outputs stay on disk for diagnosis, but a mismatched or (when required) uncompared baseline fails the run.
    if config["parity"]["mismatched_cases"] or (require_parity and not config["parity"]["compared_cases"]):
        raise ValueError(f"Baseline parity failed: {config['parity']} (see {output / 'parity.csv'}).")
    return config


def verify_packet(evidence, result, ontology, predicates, investigations, by_inv, manifest):
    """Rebuilding the case's queries must reproduce the packet, or the replay would grade other damage."""
    films = {manifest["investigations"][i]["film"]: i for i in investigations}
    limit = manifest["settings"]["query_limit"]
    rebuilt = case_queries(evidence, result["damaged"], ontology, predicates, result["proposals"], films, limit)
    for film, investigation in films.items():
        if canonical(scoped(investigation, rebuilt[film])) != canonical(by_inv[investigation]["queries"]):
            raise ValueError(f"Investigation {investigation} no longer matches its rebuilt queries.")


def load_verified(path):
    """Independently verified (source_url, quote) pairs; kept apart from the researcher's own records."""
    if path is None:
        return None
    passages = json.loads(path.read_text(encoding="utf-8")).get("passages")
    if not isinstance(passages, list) or not all(
            isinstance(p, list) and len(p) == 2 and all(isinstance(x, str) for x in p) for p in passages):
        raise ValueError(f"{path} must hold {{\"passages\": [[source_url, quote], ...]}}.")
    return {tuple(p) for p in passages}


def load_semantic(path):
    """Optional independent old-fact approvals [[query_id, relation, source_url, quote], ...]; None if absent."""
    if path is None:
        return None
    approvals = json.loads(path.read_text(encoding="utf-8")).get("semantic_approvals")
    if approvals is None:
        return None
    if not isinstance(approvals, list) or not all(
            isinstance(a, list) and len(a) == 4 and all(isinstance(x, str) for x in a) for a in approvals):
        raise ValueError(f"{path} semantic_approvals must be [[query_id, relation, source_url, quote], ...].")
    return {tuple(a) for a in approvals}


def provenance(packet, manifest, routed, unroutable, evidence_audit, verified, semantic=None):
    """Retrieval and provenance counts; the dataset/kind breakdown comes from the private manifest."""
    groups = defaultdict(Counter)
    hosts, actions, shared = Counter(), Counter(), Counter()
    for item in evidence_audit:
        info = manifest["investigations"][item["investigation_id"]]
        group = groups[f"{info['dataset']}/{info['split']}/{info['group']}"]
        group["investigations"] += 1
        group["records"] += len(routed.get(item["investigation_id"], []))
        for status in ("accepted", "abstained", "rejected"):
            group[status] += len(item.get(status, []))
        for entry in item.get("accepted", []):
            actions[entry["action"]] += 1
            sources = entry.get("sources", [])
            hosts.update(source["host"] for source in sources)
            shared["sources"] += sum(bool(s["shared_provenance_with_dbpedia"]) for s in sources)
            shared["entries_only_shared"] += bool(sources) and all(s["shared_provenance_with_dbpedia"]
                                                                    for s in sources)
    queries = sum(len(inv["queries"]) for inv in packet["investigations"])
    answered = {r["query_id"] for records in routed.values() for r in records}
    return {"investigations": len(packet["investigations"]), "queries": queries,
            "queries_with_records": len(answered), "records_routed": sum(map(len, routed.values())),
            "records_unroutable": len(unroutable), "accepted_actions": dict(actions),
            "accepted_source_hosts": dict(hosts), "by_group": {k: dict(v) for k, v in sorted(groups.items())},
            "passage_verification": "not_performed" if verified is None else "required",
            "verified_passages": None if verified is None else len(verified),
            "accepted_sources_shared_with_dbpedia": shared["sources"],
            "accepted_entries_only_wikipedia_wikidata": shared["entries_only_shared"],
            "semantic_verification": "not_performed" if semantic is None else "required",
            "semantic_approvals": None if semantic is None else len(semantic)}


def parity_rows(runs, saved_runs):
    rows = []
    for row in runs:
        saved = saved_runs.get((row["dataset"], row["case"]))
        if row["arm"] != "graph_baseline" or saved is None:
            continue
        ours = {**row, "true_additions": row["reference_additions"], "false_additions": row["reference_absent_additions"]}
        diff = {k: (ours[k], saved[k]) for k in PARITY_KEYS if str(ours[k]) != saved[k]}
        rows.append({"dataset": row["dataset"], "case": row["case"], "match": not diff, "diff": json.dumps(diff)})
    return rows


def ratio(numerator, denominator):
    return round(numerator / denominator, 4) if denominator else None


def edit_metrics(rows):
    total = len(rows)
    return {"gold": total, "candidate_recall": ratio(sum(r["in_candidates"] for r in rows), total),
            "packet_candidate_recall": ratio(sum(r["in_packet_candidates"] for r in rows), total),
            "verified_evidence_recall": ratio(sum(r["in_verified_evidence"] for r in rows), total),
            "original_present_rate": ratio(sum(r["original_present"] for r in rows), total),
            "detection_rate": ratio(sum(r["detected"] for r in rows), total),
            "selected_correct_rate": ratio(sum(r["selected_correct"] for r in rows), total),
            "exact_recovery_rate": ratio(sum(r["recovered"] for r in rows), total)}


SUM_KEYS = ("recovered", "triples_added", "reference_additions", "reference_absent_additions", "triples_removed",
            "corrupt_removed", "intact_reference_lost", "nonreference_remaining", "remaining_violations",
            "proposed_replacements", "proposed_additions", "proposals", "investigated_films", "queried_proposals",
            "gold_edits_investigated", "evidence_records")


def summarize(runs, audit):
    groups, edits = defaultdict(list), defaultdict(list)
    for row in runs:
        groups[row["dataset"], row["split"], row["arm"]].append(row)
    for row in audit:
        edits[row["dataset"], row["split"], row["arm"]].append(row)
    summary = []
    for key, rows in sorted(groups.items()):
        totals = {k: sum(row.get(k) or 0 for row in rows) for k in SUM_KEYS}
        gold = edits.get(key, [])
        summary.append({
            "dataset": key[0], "split": key[1], "arm": key[2], "cases": len(rows),
            "clean_cases": sum(row["clean"] for row in rows), **totals,
            **edit_metrics(gold),
            **{f"investigated_{name}": value for name, value in
               edit_metrics([r for r in gold if r["investigated"]]).items()},
            **{f"{kind}_{name}": value for kind in bench.KINDS
               for name, value in edit_metrics([r for r in gold if r["kind"] == kind]).items()},
            "externally_queried_fraction": ratio(totals["queried_proposals"], totals["proposals"]),
            "median_score_seconds": median(row["score_seconds"] for row in rows),
            "median_solver_seconds": median(row["solver_seconds"] for row in rows),
            "median_evidence_seconds": median(row.get("evidence_seconds") or 0 for row in rows),
        })
    return summary


def predicate_rows(audit):
    groups = defaultdict(list)
    for row in audit:
        for predicate in (row["predicate"], "ALL"):
            groups[row["dataset"], row["split"], row["arm"], row["kind"], predicate].append(row)
    return [{"dataset": d, "split": s, "arm": a, "kind": k, "predicate": p, **edit_metrics(rows)}
            for (d, s, a, k, p), rows in sorted(groups.items())]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("phase", choices=("prepare", "replay"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--datasets", nargs="+", choices=("film_100", "film_1k"), default=["film_100", "film_1k"])
    parser.add_argument("--calibration-seeds", type=int, default=4)
    parser.add_argument("--test-seeds", type=int, default=6)
    parser.add_argument("--folds", type=int, default=5)
    parser.add_argument("--min-precision", type=float, default=0.5)
    parser.add_argument("--films-per-kind", type=int, default=3, help="prepare: held-out films per dataset and kind")
    parser.add_argument("--control-films", type=int, default=1, help="prepare: control-case films per dataset")
    parser.add_argument("--query-limit", type=int, default=4, help="prepare: queries per investigation")
    parser.add_argument("--packet", type=Path, help="replay: prepared packet directory")
    parser.add_argument("--evidence", type=Path, help="replay: researcher JSONL for --packet")
    parser.add_argument("--verified", type=Path,
                        help='replay: independent verification JSON {"passages": [[source_url, quote], ...], '
                             '"semantic_approvals": [[query_id, relation, source_url, quote], ...]}; passages '
                             "(quote found on the page) are required with --evidence; the optional "
                             "semantic_approvals (a reviewer judged the old_fact meaning) are what let old_fact "
                             "evidence remove a credit. The benchmark never fetches pages itself.")
    parser.add_argument("--require-parity", action="store_true",
                        help="replay: fail unless saved graph_baseline cases were compared (any mismatch "
                             "always fails); use for the final report")
    args = parser.parse_args()
    if args.evidence is not None and args.verified is None:
        parser.error("--evidence needs --verified: raw researcher evidence is never applied unverified.")
    import hybrid_evidence
    import hybrid_suggestions
    common = {"calibration_seeds": args.calibration_seeds, "test_seeds": args.test_seeds,
              "min_precision": args.min_precision}
    try:
        if args.phase == "prepare":
            packet, _ = prepare(args.output, args.datasets, suggest=hybrid_suggestions, evidence=hybrid_evidence,
                                per_kind_films=args.films_per_kind, control_films=args.control_films,
                                query_limit=args.query_limit, **common)
            print(f"Wrote {len(packet['investigations'])} investigations to {args.output / 'packet.json'}")
        else:
            config = replay(args.output, args.datasets, suggest=hybrid_suggestions, evidence=hybrid_evidence,
                            packet_dir=args.packet, evidence_path=args.evidence, folds=args.folds,
                            verified_passages=load_verified(args.verified),
                            semantic_approvals=load_semantic(args.verified),
                            require_parity=args.require_parity, **common)
            print(json.dumps({"parity": config["parity"], "packet": config["packet"]}, indent=2))
            print(f"Wrote results to {args.output}")
    except (OSError, ValueError, KeyError, ParserError) as error:
        parser.exit(1, f"Could not run hybrid benchmark: {error}\n")
