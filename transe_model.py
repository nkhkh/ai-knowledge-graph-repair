"""PyKEEN embedding adapter (TransE, DistMult, ComplEx, TuckER): train on IRI-to-IRI triples, score candidates
(higher = more plausible)."""

from rdflib import URIRef

# Bordes et al. 2013 (L1, margin 1, entity norm constraint) + same-relation ("pseudo-typed") negatives,
# so corruptions stay role-compatible in a heterogeneous film KG (Kotnis & Nastase 2018).
NORM = 1
MARGIN = 1.0
LEARNING_RATE = 0.01
NEGATIVES_PER_POSITIVE = 4
BATCH_SIZE = 256


def _iri_triples(triples):
    return [tuple(map(str, t)) for t in triples if all(isinstance(term, URIRef) for term in t)]


class TransEScorer:
    def __init__(self, model, entity_to_id, relation_to_id):
        self.model, self.entity_to_id, self.relation_to_id = model, entity_to_id, relation_to_id

    def score(self, triples):
        import torch

        triples = list(triples)
        ids = [
            (self.entity_to_id.get(str(s)), self.relation_to_id.get(str(p)), self.entity_to_id.get(str(o)))
            if all(isinstance(term, URIRef) for term in (s, p, o)) else (None, None, None)
            for s, p, o in triples
        ]
        known = [i for i, row in enumerate(ids) if None not in row]
        scores = [None] * len(triples)
        if known:
            self.model.eval()
            with torch.no_grad():
                values = self.model.score_hrt(torch.tensor([ids[i] for i in known], dtype=torch.long)).view(-1)
            for i, value in zip(known, values.tolist()):
                scores[i] = value
        return scores


MODELS = ("TransE", "DistMult", "ComplEx", "TuckER")


def train_transe(graph, *, seed: int, epochs: int, embedding_dim: int = 64):
    return train_embedding(graph, model_name="TransE", seed=seed, epochs=epochs, embedding_dim=embedding_dim)


def train_embedding(graph, *, model_name: str, seed: int, epochs: int, embedding_dim: int = 64):
    """Train one PyKEEN model on the supplied triples only (rdflib Graph or iterable); non-IRI triples are ignored.

    Training loop, optimizer, negatives, dimension and epochs are shared; TransE keeps its Bordes et al. loss and
    norm, the other models use PyKEEN's default loss for that model (none of them is tuned on the movie graph).
    """
    import numpy as np
    import torch
    from pykeen import models
    from pykeen.training import SLCWATrainingLoop
    from pykeen.triples import TriplesFactory
    from pykeen.utils import set_random_seed

    labeled = sorted(set(_iri_triples(graph)))
    if not labeled:
        raise ValueError(f"{model_name} needs at least one IRI-to-IRI triple")
    set_random_seed(seed)
    # Sorted labels give deterministic ids; PyKEEN sorts them too, explicit maps keep that a contract.
    entities = sorted({s for s, _, _ in labeled} | {o for _, _, o in labeled})
    relations = sorted({p for _, p, _ in labeled})
    factory = TriplesFactory.from_labeled_triples(
        np.array(labeled, dtype=str),
        entity_to_id={label: i for i, label in enumerate(entities)},
        relation_to_id={label: i for i, label in enumerate(relations)},
    )
    if model_name not in MODELS:
        raise ValueError(f"Unknown embedding model {model_name!r}; choose from {MODELS}.")
    options = {"scoring_fct_norm": NORM, "loss": "marginranking", "loss_kwargs": {"margin": MARGIN}} \
        if model_name == "TransE" else {}
    model = getattr(models, model_name)(
        triples_factory=factory, embedding_dim=embedding_dim, random_seed=seed, **options).to("cpu")
    SLCWATrainingLoop(
        model=model,
        triples_factory=factory,
        optimizer=torch.optim.Adam(model.parameters(), lr=LEARNING_RATE),
        negative_sampler="pseudotyped",
        # filtered: same-relation corruptions often recreate real edges (actors shared across films).
        negative_sampler_kwargs={"num_negs_per_pos": NEGATIVES_PER_POSITIVE, "filtered": True},
    ).train(
        triples_factory=factory,
        num_epochs=epochs,
        batch_size=min(BATCH_SIZE, factory.num_triples),
        use_tqdm=False,
        use_tqdm_batch=False,
    )
    return TransEScorer(model, factory.entity_to_id, factory.relation_to_id)
