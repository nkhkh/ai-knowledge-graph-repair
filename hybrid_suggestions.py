"""Graph-first repair suggestions for ontology-declared Film object properties.

Three steps that stay separate:
  detection  - signals on the damaged graph that a slot or an observed triple is suspect;
  recall     - bounded, type-legal candidate lists ranked per query (`queries`);
  decision   - frozen dev thresholds per action, then signed integer costs for predicted_repairs.

Evidence *for* a candidate (neighborhood co-credit, role prior) is kept apart from evidence
*against* an observed triple (ontology contradiction, atypical role, below-median support).
A replacement needs both; a well-supported new fact without evidence against the observed one
can only become an addition, so legitimate co-credits are never traded away.
Only the graph and the ontology are read: no lookup, reference or gold edits.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass
from math import log, log1p
from typing import Optional

from rdflib import Literal
from rdflib.namespace import OWL, RDF, RDFS

from benchmark_transe import CANDIDATE_CAP, Context, calibrate, eligible_predicates, standardize
from compare_repairs import repair_conflicts
from inspect_graph import disjoint_types
from prepare_pilot import triple_line


KINDS = ("missing", "wrong_object", "wrong_predicate")
PER_FILM_KIND = 2        # proposals kept per film and kind, so analyze stays bounded
MIN_POSITIVES = 3        # dev positives an action needs before it gets a threshold
CONTRADICTION = 3.0      # evidence against an observed triple the ontology contradicts
TIER_STEP = 1.0          # score units over threshold per extra unit of reward


@dataclass(frozen=True)
class Proposal:
    kind: str                    # one of KINDS
    observed: Optional[tuple]    # the triple to replace, None for an addition
    candidate: tuple
    score: float                 # support + against (+ suspicion for missing); higher is stronger
    flagged: bool                # observed triple is a witness of an existing ontology violation
    source: str = "graph"        # another evidence source gets its own thresholds
    support: float = 0.0         # evidence for the candidate
    against: float = 0.0         # evidence against the observed triple (0 for missing)


class Signals:
    """Graph statistics for one (damaged) graph; every score excludes the triple's own credit."""

    def __init__(self, graph, ontology, predicates):
        self.c = Context(graph, predicates)
        self.predicates = predicates
        self.disjoint = disjoint_types(ontology)
        self.domain = defaultdict(set)
        self.range = defaultdict(set)
        for p, t in ontology.subject_objects(RDFS.domain):
            self.domain[p].add(t)
        for p, t in ontology.subject_objects(RDFS.range):
            self.range[p].add(t)
        objectish = set(ontology.subjects(RDF.type, OWL.ObjectProperty))
        self.types = defaultdict(lambda: defaultdict(set))  # entity -> type -> supporting triples
        for triple in graph:
            s, p, o = triple
            if p == RDF.type:
                self.types[s][o].add(triple)
            for t in self.domain[p]:
                self.types[s][t].add(triple)
            if p in objectish and not isinstance(o, Literal):
                for t in self.range[p]:
                    self.types[o][t].add(triple)
        conflicts, _ = repair_conflicts(graph, ontology, expanded=True)
        self.flagged = {t for witnesses in conflicts for t in witnesses}
        self.total = Counter()  # object -> credits across eligible roles
        for (_, o), n in self.c.pop.items():
            self.total[o] += n
        self.roles_by_range = defaultdict(list)
        for p, r in predicates.items():
            self.roles_by_range[r].append(p)
        # Degree histograms per role over all films: how typical a film's role profile is.
        self.degrees = {p: Counter(len(self.c.present(f, p)) for f in self.c.films) for p in predicates}
        self._near = {}

    # -- ontology -------------------------------------------------------------------------
    def legal(self, triple, ignore=None):
        """No asserted or inferred type of either endpoint is disjoint with the domain/range."""
        s, p, o = triple
        for entity, expected in ((s, self.domain[p]), (o, self.range[p])):
            for t, supports in self.types.get(entity, {}).items():
                if supports - {ignore} and any(t in self.disjoint.get(e, ()) for e in expected):
                    return False
        return True

    def contradicted(self, observed):
        """The observed triple's own domain/range clashes with what the rest of the graph says."""
        return not self.legal(observed, ignore=observed)

    # -- evidence for ---------------------------------------------------------------------
    def near(self, film):
        """Co-credit weight of every object on films sharing an entity with film."""
        if film not in self._near:
            weights = Counter()
            for other, shared in self.c.overlap[film].items():
                for obj in {o for _, o in self.c.links[other]}:
                    weights[obj] += shared
            self._near = {film: weights}  # shortcut: one-film cache, enough because callers go film by film
        return self._near[film]

    def role_share(self, film, predicate, obj):
        """Smoothed share of obj's credits on other films that use predicate."""
        roles = self.c.roles.get((film, obj), set())
        n_p = self.c.pop[predicate, obj] - (predicate in roles)
        n = self.total[obj] - len(roles & self.predicates.keys())
        prior = 1 / len(self.roles_by_range[self.predicates[predicate]])
        return (n_p + prior) / (n + 1)

    def support(self, film, predicate, obj):
        own = 1 if self.c.roles.get((film, obj)) else 0
        others = len(self.c.films_of[obj]) - (film in self.c.films_of[obj])
        cooc = max(self.near(film)[obj] - own * others, 0)
        return log1p(cooc) + log(self.role_share(film, predicate, obj)) + 0.25 * log1p(others)

    def degree_shift(self, predicate, degree, step):
        """Log-likelihood change of a film's role degree moving by step (+1 add, -1 remove)."""
        counts = self.degrees[predicate]
        size = sum(counts.values()) + max(counts, default=0) + 2

        def p(d):
            return (counts[d] + 1) / size
        return log(p(degree + step)) - log(p(degree))

    # -- recall ---------------------------------------------------------------------------
    def candidates(self, film, predicate):
        """Type-legal objects ranked by neighborhood weight, role-popular fill-ins and own co-credits."""
        pool = self.c.pools[self.predicates[predicate]]
        weights = self.near(film)
        near = sorted((o for o in weights if o in pool), key=lambda o: (-weights[o], -self.total[o], o))
        own = {o for _, o in self.c.links[film] if o in pool}  # viable co-credits in another role
        found = set(near[:CANDIDATE_CAP]) | set(self.c.popular[predicate]) | own
        found -= self.c.present(film, predicate)
        return sorted(o for o in found if self.legal((film, predicate, o)))


def _rank(scored):
    return sorted(scored, key=lambda item: (-item[1], item[0]))


def _best(scored):
    """Best candidate and its margin over the runner-up; a tie abstains."""
    ranked = _rank(scored)
    if not ranked or (len(ranked) > 1 and ranked[0][1] <= ranked[1][1]):
        return None, 0.0
    return ranked[0][0], ranked[0][1] - (ranked[1][1] if len(ranked) > 1 else 0.0)


def analyze(graph, ontology, predicates=None, *, seed=0):
    """Return (bounded proposals, ranked candidate lists per query) from the graph alone.

    predicates maps each Film object property to its single declared range (eligible_predicates);
    None takes every such property the graph uses. seed is accepted for parity with learned
    scorers; the graph signals are deterministic.
    """
    predicates = predicates if predicates is not None else eligible_predicates(graph, ontology, min_links=1)
    sig = Signals(graph, ontology, predicates)
    proposals, queries = [], {}
    for film in sig.c.films:
        found = defaultdict(list)
        degree = {p: len(sig.c.present(film, p)) for p in predicates}
        for p in sorted(predicates):
            # The observed triple never supports a candidate's own type, so one list serves the slot.
            options = sig.candidates(film, p)
            # Missing slot: evidence for a new fact, plus a degree-profile suspicion that never acts alone.
            scored = [((film, p, o), sig.support(film, p, o)) for o in options]
            queries["missing", (film, p)] = [t for t, _ in _rank(scored)]
            if len(scored) > 1:
                z = dict(zip((t for t, _ in scored), standardize([s for _, s in scored])))
                best, _ = _best(list(z.items()))
                if best is not None and z[best] > 0:
                    suspicion = max(sig.degree_shift(p, degree[p], +1), 0.0)
                    found["missing"].append(Proposal("missing", None, best, z[best] + suspicion, False,
                                                     support=z[best]))

            for o in sorted(sig.c.present(film, p)):
                observed = (film, p, o)
                flagged = observed in sig.flagged
                contra = CONTRADICTION if sig.contradicted(observed) else 0.0

                # Wrong object: the observed object sits below the slot's candidate distribution.
                scored = [(observed, sig.support(*observed))] + [
                    ((film, p, x), sig.support(film, p, x)) for x in options]
                queries["wrong_object", observed] = [t for t, _ in _rank(scored[1:])]
                if len(scored) > 2:
                    z = dict(zip((t for t, _ in scored), standardize([s for _, s in scored])))
                    best, _ = _best([(t, z[t]) for t, _ in scored[1:]])
                    against = contra - z[observed]
                    if best is not None and against > 0 and z[best] > 0:
                        found["wrong_object"].append(Proposal("wrong_object", observed, best, z[best] + against,
                                                              flagged, support=z[best], against=against))

                # Wrong predicate: same object and film, so only role prior and degree profile differ.
                against = contra - log(sig.role_share(film, p, o)) + sig.degree_shift(p, degree[p], -1)
                scored = []
                for q in sorted(predicates):
                    candidate = (film, q, o)
                    if q == p or o in sig.c.present(film, q) or not sig.legal(candidate, ignore=observed):
                        continue
                    scored.append((candidate, log(sig.role_share(film, q, o)) + sig.degree_shift(q, degree[q], +1)))
                queries["wrong_predicate", observed] = [t for t, _ in _rank(scored)]
                best, _ = _best(scored)
                if best is not None:
                    support = dict(scored)[best]
                    # The observed role must be the less typical one; otherwise this is at most an addition.
                    if against > 0 and support + against > 0:
                        found["wrong_predicate"].append(Proposal("wrong_predicate", observed, best,
                                                                 support + against, flagged,
                                                                 support=support, against=against))
        for kind in KINDS:
            proposals.extend(sorted(found[kind], key=lambda x: (-x.score, triple_line(x.candidate)))[:PER_FILM_KIND])
    return proposals, queries


def threshold_key(proposal):
    key = ("flagged_" if proposal.flagged else "") + proposal.kind
    return key if proposal.source == "graph" else f"{proposal.source}:{key}"


def calibrate_proposals(labeled, *, min_precision=0.5):
    """Fit one score threshold per action (kind, flagged, source) on labeled dev proposals.

    The cut maximizes correct minus false edits at dev precision >= min_precision and never splits
    tied scores (benchmark_transe.calibrate). An action with fewer than MIN_POSITIVES correct dev
    proposals, or no qualifying cut, maps to None and abstains.
    """
    groups = defaultdict(list)
    for proposal, ok in labeled:
        groups[threshold_key(proposal)].append((proposal.score, bool(ok)))
    return {key: calibrate(rows, min_precision) if sum(ok for _, ok in rows) >= MIN_POSITIVES else None
            for key, rows in sorted(groups.items())}


def select_repairs(proposals, thresholds, *, delete_cost=2):
    """Turn accepted proposals into predicted_repairs (replacements, additions) with signed costs.

    Keep and absent cost 0 and deletion costs +delete_cost, so a reward is -1 at threshold and grows
    by one per TIER_STEP of margin, capped at delete_cost - 1: no single accepted edit can pay for
    deleting another triple. Highest margin wins; each observed triple gets one replacement and
    each output triple is claimed once, so an addition and a replacement never duplicate.
    """
    if delete_cost < 2:
        raise ValueError("delete_cost must be at least 2 so a reward cannot buy a deletion.")
    accepted = []
    for proposal in proposals:
        threshold = thresholds.get(threshold_key(proposal))
        if threshold is not None and proposal.score >= threshold:
            accepted.append((proposal.score - threshold, proposal))
    accepted.sort(key=lambda item: (-item[0], -item[1].score, triple_line(item[1].candidate)))
    replacements, additions, claimed = {}, {}, set()
    for margin, proposal in accepted:
        if proposal.candidate in claimed or proposal.observed in claimed:
            continue
        cost = -min(delete_cost - 1, 1 + int(margin // TIER_STEP))
        if proposal.observed is None:
            additions[proposal.candidate] = cost
        else:
            replacements[proposal.observed] = {proposal.candidate: cost}
            claimed.add(proposal.observed)
        claimed.add(proposal.candidate)
    return replacements, additions
