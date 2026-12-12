import pickle
import unittest

from rdflib import Graph, Namespace, URIRef

import benchmark_transe as bench
from benchmark_repairs import prepare_reference
from inspect_graph import DATA_DIR, MOVIE
from predicted_repairs import run_predicted_repairs
from validate_ontology import parse_nt


EX = Namespace("urn:test:")


class OracleScorer:
    """Fabricated scorer: knows the reference, but must never be asked about its own training triples."""

    def __init__(self, graph, truth, seen):
        self.graph, self.truth, self.seen = set(graph), truth, seen

    def score(self, triples):
        leaked = [t for t in triples if t in self.graph]
        if leaked:
            raise AssertionError(f"Scored {len(leaked)} triples the model was trained on.")
        self.seen.update(triples)
        return [1.0 if t in self.truth else 0.0 for t in triples]


class HelpersTest(unittest.TestCase):
    def test_rank_is_pessimistic_and_skips_unscored(self):
        query = [(EX.a, 2.0), (EX.b, 2.0), (EX.c, None), (EX.d, 1.0)]
        self.assertEqual(bench.rank_of(EX.a, query), 2)
        self.assertEqual(bench.rank_of(EX.d, query), 3)
        self.assertIsNone(bench.rank_of(EX.c, query))

    def test_gap_abstains_when_observed_unscored(self):
        observed = (EX.f, MOVIE.director, EX.p)
        alternative = (EX.f, MOVIE.director, EX.q)
        self.assertEqual(bench.best_alternative(observed, [(observed, None), (alternative, 3.0)]), (None, None))
        best, gap = bench.best_alternative(observed, [(observed, 0.0), (alternative, 3.0), ((EX.f, MOVIE.director, EX.r), 1.0)])
        self.assertEqual(best, alternative)
        self.assertGreater(gap, 0)

    def test_calibration_needs_attainable_precision(self):
        self.assertEqual(bench.calibrate([(5, True), (4, True), (3, False), (2, False), (1, False)], 0.5), 4)
        self.assertIsNone(bench.calibrate([(5, False), (4, True), (3, False)], 0.5))
        # A threshold may not split tied gaps.
        self.assertIsNone(bench.calibrate([(5, True), (5, False), (5, False)], 0.5))

    def test_accepted_passes_only_negative_integer_costs_above_threshold(self):
        observed = (EX.f, MOVIE.director, EX.p)
        found = [
            ("object", observed, (EX.f, MOVIE.director, EX.q), 3.0),
            ("predicate", observed, (EX.f, MOVIE.writer, EX.p), 9.0),
            ("missing", None, (EX.g, MOVIE.writer, EX.p), 2.5),
            ("missing", None, (EX.h, MOVIE.writer, EX.p), 1.0),
        ]
        replacements, additions = bench.accepted(found, {"object": 2.0, "predicate": 8.0, "missing": 2.0})
        self.assertEqual(replacements, {observed: {(EX.f, MOVIE.director, EX.q): -1}})
        self.assertEqual(additions, {(EX.g, MOVIE.writer, EX.p): -1})
        self.assertEqual(bench.accepted(found, {"object": None}), ({}, {}))

    def test_baseline_never_credits_the_scored_triple(self):
        predicates = {MOVIE.director: MOVIE.Person, MOVIE.writer: MOVIE.Person}
        graph = Graph()
        for film, role, person in ((EX.f1, MOVIE.director, EX.p), (EX.f1, MOVIE.writer, EX.q),
                                   (EX.f2, MOVIE.director, EX.p), (EX.f2, MOVIE.writer, EX.q),
                                   (EX.f3, MOVIE.writer, EX.q)):
            graph.add((film, role, person))
        judged = (EX.f3, MOVIE.director, EX.p)
        before = bench.GraphBaseline(bench.Context(graph, predicates)).score([judged])
        graph.add(judged)
        self.assertEqual(bench.GraphBaseline(bench.Context(graph, predicates)).score([judged]), before)
        self.assertGreater(before[0], 0)


@unittest.skipUnless(
    (DATA_DIR / "raw/film_100/data_agg.nt").exists()
    and (DATA_DIR / "schema/movie-ontology.ttl").exists(),
    "film_100 data and ontology are required for the benchmark integration test",
)
class OracleBenchmarkTest(unittest.TestCase):
    def test_folds_never_score_training_triples_and_oracle_repairs_without_touching_control(self):
        ontology = Graph().parse(DATA_DIR / "schema/movie-ontology.ttl", format="turtle")
        reference, _ = prepare_reference(parse_nt(DATA_DIR / "raw/film_100/data_agg.nt"), ontology)
        truth, seen, graphs = set(reference), set(), []

        def factory(graph, context, seed):
            graphs.append(len(graph))
            return OracleScorer(graph, truth, seen)

        kept = []
        runs, audit, config = bench.run_dataset(
            "film_100", ontology, {"oracle": factory}, run_predicted_repairs,
            calibration_seeds=1, test_seeds=1, per_kind=3, folds=3, min_precision=0.5, log=lambda _: None,
            keep=kept)

        # Replaying the saved scores (through a pickle round trip) trains nothing and reproduces every run.
        replay_runs, replay_audit, replay_config = bench.run_dataset(
            "film_100", ontology, {"oracle": None}, run_predicted_repairs,
            calibration_seeds=1, test_seeds=1, per_kind=3, folds=3, min_precision=0.5, log=lambda _: None,
            scored=pickle.loads(pickle.dumps(kept)))
        timeless = lambda rows: [{k: v for k, v in r.items() if k != "solver_seconds"} for r in rows]
        self.assertEqual(timeless(replay_runs), timeless(runs))
        self.assertEqual((replay_audit, replay_config), (audit, config))

        self.assertEqual(len(graphs), 3 * 4)  # control + 2 seeds, each one full model and three folds
        self.assertEqual(config["originals_shared_between_splits"], 0)
        self.assertEqual(config["films_shared_between_splits"], 0)
        self.assertEqual(len(audit), 9 * 2)
        self.assertTrue(all(row["in_vocabulary"] for row in audit if row["in_candidates"]))
        self.assertTrue(set(config["eligible_predicates"]) > {"director", "producer"})

        for row in runs:
            if row["split"] == "control":
                self.assertEqual((row["triples_added"], row["triples_removed"]), (0, 0), row)
        test = {(row["scorer"], row["solver"]): row for row in runs if row["split"] == "test"}
        oracle, validate = test["oracle", "csp"], test["validate", "csp"]
        self.assertEqual(validate["recovered"], 0)
        self.assertGreater(oracle["recovered_wrong_predicate"] + oracle["recovered_wrong_object"], 0)
        self.assertEqual(oracle["false_additions"], 0)
        for kind in ("wrong_object", "wrong_predicate"):
            ranked = [row for row in audit if row["kind"] == kind and row["in_candidates"]]
            self.assertTrue(all(row["oracle_rank"] == 1 for row in ranked), kind)

        summary = bench.summarize(runs, audit)
        self.assertIn("wrong_predicate_oracle_hits@1", next(r for r in summary if r["scorer"] == "oracle"))
        self.assertTrue(any(r["predicate"] == "ALL" for r in bench.predicate_rows(audit)))
        self.assertIsInstance(next(iter(seen))[2], URIRef)


if __name__ == "__main__":
    unittest.main()
