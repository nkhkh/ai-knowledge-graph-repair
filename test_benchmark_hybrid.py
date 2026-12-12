import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from rdflib import URIRef

import benchmark_hybrid as hybrid
from benchmark_transe import Edit
from inspect_graph import DATA_DIR
from prepare_pilot import triple_line


class AllocationTest(unittest.TestCase):
    def test_unique_films_rotate_across_cases_and_fall_back_to_control(self):
        needs = {
            ("d", "seed-01"): {"missing": ["a", "b"], "wrong_object": ["a", "c"], "any": ["a"]},
            ("d", "seed-02"): {"missing": ["d"], "wrong_object": ["e"], "any": ["d"]},
            ("d", "control"): {"wrong_predicate": ["x"], "any": ["y", "x"]},
        }
        chosen = hybrid.allocate(needs, ["d"], per_kind_films=2, control_films=1)
        films = [film for _, _, film, _ in chosen]
        self.assertEqual(len(films), len(set(films)))
        groups = {film: group for _, _, film, group in chosen}
        self.assertEqual({f for f, g in groups.items() if g == "missing"}, {"a", "d"})
        self.assertEqual({f for f, g in groups.items() if g == "wrong_object"}, {"c", "e"})
        self.assertEqual(groups["x"], "wrong_predicate_control_fallback")
        self.assertEqual(groups["y"], "control")


class RoutingTest(unittest.TestCase):
    packet = {"investigations": [{"investigation_id": "i1", "queries": [{"query_id": "i1-q1"}]}]}

    def test_unknown_and_malformed_records_are_never_routed(self):
        routed, unroutable = hybrid.route_evidence(
            [{"query_id": "i1-q1"}, {"query_id": "other"}, {"_invalid_json_line": 3}, ["list"]], self.packet)
        self.assertEqual(dict(routed), {"i1": [{"query_id": "i1-q1"}]})
        self.assertEqual([u["reason"] for u in unroutable], ["unknown_query_id", "malformed_record", "malformed_record"])

    def test_verified_passages_must_be_url_quote_pairs(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "verified.json"
            path.write_text(json.dumps({"passages": [["https://a.example/x", "quote text here"]]}), encoding="utf-8")
            self.assertEqual(hybrid.load_verified(path), {("https://a.example/x", "quote text here")})
            path.write_text(json.dumps({"passages": [["only-url"]]}), encoding="utf-8")
            with self.assertRaises(ValueError):
                hybrid.load_verified(path)

    def test_semantic_approvals_are_optional_and_distinct_from_passages(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "verified.json"
            path.write_text(json.dumps({"passages": [["https://a.example/x", "quote text here"]]}), encoding="utf-8")
            self.assertIsNone(hybrid.load_semantic(path))
            approval = ["i1-q1", "contradiction", "https://a.example/x", "quote text here"]
            path.write_text(json.dumps({"passages": [], "semantic_approvals": [approval]}), encoding="utf-8")
            self.assertEqual(hybrid.load_semantic(path), {tuple(approval)})
            path.write_text(json.dumps({"semantic_approvals": [approval[:2]]}), encoding="utf-8")
            with self.assertRaises(ValueError):
                hybrid.load_semantic(path)

    def test_file_for_another_packet_fails_closed(self):
        with self.assertRaises(ValueError):
            hybrid.route_evidence([{"query_id": "x-q1"}], self.packet)


class EditScopeTest(unittest.TestCase):
    f, d, w, a, b, c = (URIRef(f"http://x/{n}") for n in ("film", "director", "writer", "a", "b", "c"))

    def query(self, qid, kind, observed, candidates, predicate=None):
        return {"query_id": qid, "kind": kind, "observed": observed and [str(t) for t in observed],
                "subject": {"iri": str(self.f)}, "predicate": {"iri": str(predicate or observed[1])},
                "candidates": [{"triple": [str(t) for t in c]} for c in candidates]}

    def rows(self, accepted, repaired, arm="improved_evidence"):
        f, d, w, a, b, c = self.f, self.d, self.w, self.a, self.b, self.c
        queries = [self.query("q1", "wrong_object", (f, d, b), [(f, d, a)]),
                   self.query("q2", "missing", None, [], predicate=w),
                   self.query("q3", "wrong_predicate", (f, d, b), [(f, w, b)])]
        edits = [Edit("wrong_object", (f, d, a), (f, d, b)), Edit("missing", (f, w, c), None),
                 Edit("missing", (URIRef("http://x/other"), d, a), None)]
        scope = hybrid.edit_scope(queries, accepted)
        return hybrid.edit_rows({"case": "t"}, arm, edits, {}, {}, {}, repaired, {str(f)}, scope)

    def test_gold_added_while_wrong_retained_is_present_not_recovered(self):
        f, d, a, b = self.f, self.d, self.a, self.b
        accepted = [{"query_id": "q1", "action": "add", "candidate": triple_line((f, d, a))}]
        wrong, missing, elsewhere = self.rows(accepted, {(f, d, a), (f, d, b)})
        self.assertEqual((wrong["in_packet_candidates"], wrong["in_verified_evidence"], wrong["in_candidates"],
                          wrong["original_present"], wrong["recovered"]), (True, True, True, True, False))
        self.assertEqual((missing["investigated"], missing["queried_slot"], missing["in_packet_candidates"]),
                         (True, True, False))
        self.assertEqual((elsewhere["investigated"], elsewhere["queried_slot"]), (False, False))
        # The graph arms saw the same packet but never get credit for evidence.
        graph = self.rows(accepted, {(f, d, a), (f, d, b)}, arm="improved_graph")[0]
        self.assertEqual((graph["in_packet_candidates"], graph["in_verified_evidence"], graph["in_candidates"]),
                         (True, False, False))

    def test_candidate_from_another_kind_or_confirm_is_out_of_scope(self):
        f, w, d, a, b, c = self.f, self.w, self.d, self.a, self.b, self.c
        accepted = [{"query_id": "q3", "action": "add", "candidate": triple_line((f, d, a))},
                    {"query_id": "q1", "action": "confirm", "candidate": triple_line((f, d, b))},
                    {"query_id": "q2", "action": "add", "candidate": triple_line((f, w, c))}]
        wrong, missing, _ = self.rows(accepted, {(f, d, b), (f, w, c)})
        self.assertEqual((wrong["in_verified_evidence"], wrong["in_candidates"], wrong["evidence_confirmed_observed"],
                          wrong["original_present"]), (False, False, True, False))
        self.assertEqual((missing["in_verified_evidence"], missing["in_candidates"], missing["recovered"]),
                         (True, True, True))
        metrics = hybrid.edit_metrics([wrong, missing])
        self.assertEqual((metrics["candidate_recall"], metrics["verified_evidence_recall"],
                          metrics["packet_candidate_recall"], metrics["exact_recovery_rate"]), (0.5, 0.5, 0.5, 0.5))


@unittest.skipUnless((DATA_DIR / "raw/film_100/data_agg.nt").exists(), "film_100 data is required")
class PrepareReplayTest(unittest.TestCase):
    def test_blind_packet_replays_three_arms_and_rejects_tampering(self):
        import hybrid_evidence
        import hybrid_suggestions
        settings = {"calibration_seeds": 1, "test_seeds": 1, "min_precision": 0.5}
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            packet, manifest = hybrid.prepare(
                root / "packet", ["film_100"], suggest=hybrid_suggestions, evidence=hybrid_evidence,
                per_kind={"film_100": 2}, per_kind_films=1, control_films=1, query_limit=2, log=lambda _: None,
                **settings)
            text = (root / "packet" / "packet.json").read_text(encoding="utf-8")
            for leak in ("calibration", "seed-", "film_100", "split", "control", manifest["salt"]):
                self.assertNotIn(leak, text)
            self.assertEqual(len(packet["investigations"]), 4)
            self.assertTrue(all(0 < len(inv["queries"]) <= 2 for inv in packet["investigations"]))
            self.assertEqual(len({inv["film"] for inv in packet["investigations"]}), 4)

            query = packet["investigations"][0]["queries"][0]
            evidence = root / "evidence.jsonl"
            evidence.write_text("not json\n" + json.dumps({"query_id": query["query_id"], "candidate": [1, 2]})
                                + "\n", encoding="utf-8")
            config = hybrid.replay(root / "replay", ["film_100"], suggest=hybrid_suggestions,
                                   evidence=hybrid_evidence, packet_dir=root / "packet", evidence_path=evidence,
                                   verified_passages=set(), folds=2, log=lambda _: None, **settings)
            self.assertEqual((config["packet"]["unroutable"], config["packet"]["accepted"]), (1, 0))
            self.assertEqual(config["packet"]["passage_verification"], "required")
            self.assertFalse(config["datasets"]["film_100"]["comparable_to_saved"])
            self.assertEqual(config["parity"]["compared_cases"], 0)
            import csv
            with (root / "replay" / "runs.csv").open(encoding="utf-8") as stream:
                runs = list(csv.DictReader(stream))
            self.assertEqual({r["arm"] for r in runs}, set(hybrid.ARMS))
            self.assertTrue(all(r["remaining_violations"] == "0" for r in runs))
            # Rejected evidence changes nothing, so the evidence arm matches the improved graph arm.
            for row in runs:
                if row["arm"] == "improved_evidence":
                    twin = next(r for r in runs if r["arm"] == "improved_graph" and r["case"] == row["case"])
                    self.assertEqual(row["triples_added"], twin["triples_added"])
            with (root / "replay" / "edit_audit.csv").open(encoding="utf-8") as stream:
                edits = list(csv.DictReader(stream))
            self.assertTrue(any(r["investigated"] == "True" for r in edits))
            self.assertTrue(all(r["in_verified_evidence"] == "False" for r in edits))
            with (root / "replay" / "summary.csv").open(encoding="utf-8") as stream:
                self.assertIn("investigated_exact_recovery_rate", next(csv.DictReader(stream)))
            self.assertEqual(len(config["packet"]["evidence_sha256"]), 64)
            audit = json.loads((root / "replay" / "evidence_audit.json").read_text(encoding="utf-8"))
            self.assertTrue(any(item["rejected"] for item in audit["investigations"]))
            for name in ("summary.csv", "predicate.csv", "edit_audit.csv", "provenance.json", "config.json"):
                self.assertTrue((root / "replay" / name).exists(), name)

            (root / "packet" / "packet.json").write_text(text.replace(query["query_id"], "tampered"), encoding="utf-8")
            with self.assertRaises(ValueError):
                hybrid.replay(root / "again", ["film_100"], suggest=hybrid_suggestions, evidence=hybrid_evidence,
                              packet_dir=root / "packet", folds=2, log=lambda _: None, **settings)


if __name__ == "__main__":
    unittest.main()
