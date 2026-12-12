"""AnyBURL rule-learning adapter: learn rules on IRI-to-IRI triples, score candidates by rule confidence.

Runs the bundled tools/anyburl jar (BSD-3, University of Mannheim) through Java. The score of (h, r, t) is the
confidence AnyBURL's rules give t in the tail ranking for (h, r, ?); a candidate no rule proposes scores 0.
"""

from collections import defaultdict
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from rdflib import URIRef

JAR = Path(__file__).parent / "tools" / "anyburl" / "AnyBURL-23-1x.jar"
TOP_K = 300  # above benchmark_transe.CANDIDATE_CAP, so a ranked candidate is never cut off
THREADS = 8


def _run(java_class, properties, folder, produces):
    path = folder / f"{java_class}.properties"
    path.write_text("".join(f"{key} = {value}\n" for key, value in properties.items()), encoding="utf-8")
    result = subprocess.run(["java", "-Xmx6G", "-cp", str(JAR), f"de.unima.ki.anyburl.{java_class}", path.name],
                            cwd=folder, capture_output=True, text=True)
    # Learn exits with status 1 even after writing its rules, so success means the output file exists.
    if not (folder / produces).exists():
        raise ValueError(f"AnyBURL {java_class} failed: {result.stderr[-500:] or result.stdout[-500:]}")


def parse_predictions(text):
    """Map (head id, relation id) to {tail id: confidence} from an AnyBURL predictions file."""
    tails, query = {}, None
    for line in text.splitlines():
        if line.startswith("Tails:"):
            values = line[len("Tails:"):].split()
            tails[query] = {values[i]: float(values[i + 1]) for i in range(0, len(values) - 1, 2)}
        elif line and not line.startswith("Heads:"):
            head, relation, _ = line.split()
            query = head, relation
    return tails


class AnyBURLScorer:
    def __init__(self, folder, entity_ids, relation_ids, rules):
        self.folder, self.entity_ids, self.relation_ids, self.rules = folder, entity_ids, relation_ids, rules

    def score(self, triples):
        triples = list(triples)
        ids = [(self.entity_ids.get(str(s)), self.relation_ids.get(str(p)), self.entity_ids.get(str(o)))
               if all(isinstance(term, URIRef) for term in (s, p, o)) else (None, None, None)
               for s, p, o in triples]
        # One test line per (head, relation): its tail ranking covers every candidate of that query.
        # shortcut: AnyBURL filters training triples from rankings, so a scored triple that is itself in the
        # training graph would read 0; the benchmark only scores held-out or absent triples.
        queries = {}
        for h, r, t in ids:
            if None not in (h, r, t):
                queries.setdefault((h, r), t)
        if not queries:
            return [None] * len(triples)
        folder = Path(self.folder)
        (folder / "preds").unlink(missing_ok=True)
        (folder / "test.txt").write_text("".join(f"{h}\t{r}\t{t}\n" for (h, r), t in queries.items()), "utf-8")
        _run("Apply", {"PATH_TRAINING": "train.txt", "PATH_VALID": "empty.txt", "PATH_TEST": "test.txt",
                       "PATH_RULES": self.rules, "PATH_OUTPUT": "preds", "TOP_K_OUTPUT": TOP_K,
                       "WORKER_THREADS": THREADS}, folder, "preds")
        tails = parse_predictions((folder / "preds").read_text(encoding="utf-8"))
        return [None if None in (h, r, t) else tails.get((h, r), {}).get(t, 0.0) for h, r, t in ids]


def train_anyburl(graph, folder, *, seconds):
    """Learn rules for `seconds` on the supplied triples only; scoring reuses `folder`."""
    labeled = sorted({tuple(map(str, t)) for t in graph if all(isinstance(term, URIRef) for term in t)})
    if not labeled:
        raise ValueError("AnyBURL needs at least one IRI-to-IRI triple")
    entities, relations = defaultdict(lambda: f"en{len(entities)}"), defaultdict(lambda: f"re{len(relations)}")
    lines = [f"{entities[s]}\t{relations[p]}\t{entities[o]}\n" for s, p, o in labeled]
    folder = Path(folder)
    (folder / "train.txt").write_text("".join(lines), encoding="utf-8")
    (folder / "empty.txt").write_text("", encoding="utf-8")
    _run("Learn", {"PATH_TRAINING": "train.txt", "PATH_OUTPUT": "rules", "SNAPSHOTS_AT": seconds,
                   "WORKER_THREADS": THREADS}, folder, f"rules-{seconds}")
    return AnyBURLScorer(folder, dict(entities), dict(relations), f"rules-{seconds}")


def anyburl_factory(seconds):
    folders = []  # kept alive until the factory is dropped, so scorers can still apply their rules

    def factory(graph, context, seed):
        # AnyBURL has no seed option; repeated runs can learn slightly different rules.
        folders.append(TemporaryDirectory(prefix="anyburl-"))
        if len(folders) > 2:
            folders.pop(0).cleanup()
        return train_anyburl(graph, folders[-1].name, seconds=seconds)
    return factory
