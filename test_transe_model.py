import unittest

from rdflib import Graph, Literal, Namespace

try:
    from transe_model import train_transe
    import pykeen  # noqa: F401
except ImportError:  # optional dependency: pip install -r requirements-transe.txt
    pykeen = None

EX = Namespace("http://kg.org/resource/")
MOVIE = Namespace("http://kg.org/movie/")


def toy_graph():
    graph = Graph()
    for film in range(12):
        f = EX[f"film{film}"]
        graph.add((f, MOVIE.director, EX[f"director{film % 3}"]))
        graph.add((f, MOVIE.starring, EX[f"actor{film % 4}"]))
        graph.add((f, MOVIE.starring, EX[f"actor{4 + film % 2}"]))
    graph.add((EX.film0, MOVIE.title, Literal("ignored")))
    return graph


@unittest.skipIf(pykeen is None, "pykeen not installed")
class TransETest(unittest.TestCase):
    def test_scores_are_deterministic_ordered_and_learn_observed_edges(self):
        graph = toy_graph()
        queries = [
            (EX.film0, MOVIE.director, EX.director0),
            (EX.film0, MOVIE.unknown, EX.director0),
            (EX.film0, MOVIE.title, Literal("ignored")),
            (EX.film0, MOVIE.director, EX.director1),
            (EX.nobody, MOVIE.director, EX.director0),
        ]
        first = train_transe(graph, seed=7, epochs=150, embedding_dim=16).score(iter(queries))
        second = train_transe(graph, seed=7, epochs=150, embedding_dim=16).score(queries)
        self.assertEqual(first, second)
        self.assertEqual([score is None for score in first], [False, True, True, False, True])
        self.assertGreater(first[0], first[3])

        model = train_transe(graph, seed=1, epochs=150, embedding_dim=16)
        observed = [t for t in graph if t[1] == MOVIE.director]
        corrupted = [(s, p, EX[f"director{(int(str(o)[-1]) + 1) % 3}"]) for s, p, o in observed]
        wins = sum(a > b for a, b in zip(model.score(observed), model.score(corrupted)))
        self.assertGreaterEqual(wins, 10)

    def test_rejects_graph_without_iri_triples(self):
        with self.assertRaises(ValueError):
            train_transe([(EX.a, MOVIE.title, Literal("x"))], seed=0, epochs=1)


if __name__ == "__main__":
    unittest.main()
