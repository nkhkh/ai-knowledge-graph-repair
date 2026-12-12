from collections import defaultdict
from random import Random
import shutil
from tempfile import TemporaryDirectory
import unittest

from rdflib import Graph, Namespace

from anyburl_scorer import JAR, parse_predictions, train_anyburl
from benchmark_scorers import solver_rows
from compare_repairs import cpsat_component, search_component

try:
    import ortools  # noqa: F401
except ImportError:
    ortools = None
try:
    import pykeen  # noqa: F401
    from transe_model import train_embedding
except ImportError:
    pykeen = None

EX = Namespace("http://kg.org/resource/")
MOVIE = Namespace("http://kg.org/movie/")


def random_component(rng, size):
    """Variables with keep/delete/replacements, shared outputs and random clashes, like repair_components output."""
    outputs = [f"o{i}" for i in range(size * 2)]
    available = {}
    for index in range(size):
        choices = {f"keep{index}": rng.choice((0, 0, 4)), None: 2}
        for value in rng.sample(outputs, rng.randint(0, min(3, len(outputs)))):
            choices[value] = rng.choice((-1, 1))
        available[f"t{index:02d}"] = choices
    values = sorted({v for c in available.values() for v in c if v is not None})
    incompatible = defaultdict(set)
    for a in values:
        for b in values:
            if a < b and rng.random() < 0.08:
                incompatible[a].add(b)
                incompatible[b].add(a)
    return available, incompatible


def cost(available, assignment):
    return sum(available[t][v] for t, v in assignment.items())


@unittest.skipIf(ortools is None, "ortools not installed")
class CpSatTest(unittest.TestCase):
    def test_cpsat_reaches_the_branch_and_bound_optimum(self):
        rng = Random(3)
        for _ in range(60):
            available, incompatible = random_component(rng, rng.randint(1, 9))
            try:
                exact, _ = search_component(available, incompatible, count_optima=False)
            except ValueError:
                with self.assertRaises(ValueError):
                    cpsat_component(available, incompatible)
                continue
            found, proved = cpsat_component(available, incompatible)
            self.assertTrue(proved)
            self.assertEqual(cost(available, found), cost(available, exact))
            chosen = [v for v in found.values() if v is not None]
            self.assertEqual(len(chosen), len(set(chosen)))
            self.assertFalse(any(b in incompatible[a] for a in chosen for b in chosen))


class SolverRowsTest(unittest.TestCase):
    def test_pairs_csp_with_cpsat_per_case(self):
        base = {"dataset": "d", "split": "test", "case": "seed-04", "scorer": "s", "recovered": 2}
        runs = [{**base, "solver": "csp", "cost": -3, "proved_optimal": True, "solver_seconds": 0.01},
                {**base, "solver": "cpsat", "cost": -3, "proved_optimal": True, "solver_seconds": 0.02},
                {**base, "solver": "greedy", "cost": -1, "proved_optimal": False, "solver_seconds": 0.0}]
        [row] = solver_rows(runs)
        self.assertTrue(row["same_cost"] and row["same_recovered"] and row["cpsat_proved_optimal"])


class AnyBURLParseTest(unittest.TestCase):
    def test_reads_tail_rankings_per_query(self):
        text = ("en1 re0 en2\nHeads: en5\t0.5\t\nTails: en2\t0.61\ten3\t0.02\t\n"
                "en4 re1 en9\nHeads: \nTails: \n")
        self.assertEqual(parse_predictions(text), {("en1", "re0"): {"en2": 0.61, "en3": 0.02}, ("en4", "re1"): {}})


def toy_graph():
    graph = Graph()
    for film in range(30):
        f = EX[f"film{film}"]
        graph.add((f, MOVIE.director, EX[f"person{film % 5}"]))
        graph.add((f, MOVIE.writer, EX[f"person{film % 5}"]))
        graph.add((f, MOVIE.starring, EX[f"actor{film % 7}"]))
    return graph


@unittest.skipIf(shutil.which("java") is None or not JAR.exists(), "java or the AnyBURL jar is missing")
class AnyBURLRunTest(unittest.TestCase):
    def test_rules_rank_the_writer_as_director(self):
        graph = toy_graph()
        held = (EX.film0, MOVIE.director, EX.person0)
        graph.remove(held)
        with TemporaryDirectory() as folder:
            scores = train_anyburl(graph, folder, seconds=5).score(
                [held, (EX.film0, MOVIE.director, EX.person3), (EX.nobody, MOVIE.director, EX.person0)])
        self.assertGreater(scores[0], scores[1])
        self.assertIsNone(scores[2])


@unittest.skipIf(pykeen is None, "pykeen not installed")
class EmbeddingModelsTest(unittest.TestCase):
    def test_each_model_trains_and_scores(self):
        for name in ("DistMult", "ComplEx", "TuckER"):
            scores = train_embedding(toy_graph(), model_name=name, seed=1, epochs=5, embedding_dim=8).score(
                [(EX.film0, MOVIE.director, EX.person0), (EX.nobody, MOVIE.director, EX.person0)])
            self.assertIsInstance(scores[0], float, name)
            self.assertIsNone(scores[1], name)
        with self.assertRaises(ValueError):
            train_embedding(toy_graph(), model_name="RotatE", seed=1, epochs=1)


if __name__ == "__main__":
    unittest.main()
