"""Two-phase, engine-neutral evidence handoff for LLM-assisted KG repair.

Phase 1, build_queries: graph-only proposals and ontology conflicts become JSON query packets for an
external researcher (human or LLM with public web access). No API is called here.
Phase 2, apply_evidence: researcher records (JSONL) are replayed deterministically. A record is used only
when its source, quote, entity identity and role all pass local checks; everything else is audited.

Checks are lexical and structural (exact label tokens, role cue words, URL shape, ontology types). They
are not semantic verification. Passage existence is checked only when the caller passes
verified_passages, for example from verify_passages() or an independent validator's output.
Lexical checks alone only ever add or confirm. Removing an observed credit needs either an old-fact claim
listed in semantic_approvals (an independent reviewer judged that the passage really contradicts the
observed fact or completely lists the role) or an ontology rule that rejects the observed triple on its
own against an uncontested asserted type.
"""

from collections import defaultdict
import hashlib
import html
import ipaddress
import json
import re
import unicodedata
from urllib.parse import urlsplit

from rdflib import Graph, Literal, URIRef
from rdflib.namespace import OWL, RDF, RDFS, XSD

from compare_repairs import repair_conflicts
from inspect_graph import disjoint_types
from prepare_pilot import triple_line


KINDS = ("missing", "wrong_object", "wrong_predicate")
KIND_OF = {"missing": "missing", "object": "wrong_object", "predicate": "wrong_predicate",
           "wrong_object": "wrong_object", "wrong_predicate": "wrong_predicate"}
MAX_CANDIDATES = 5
MAX_CO_CREDITS = 8
MIN_QUOTE, MAX_QUOTE = 12, 600
EVIDENCE_COST = -1  # same reward as an accepted model proposal in benchmark_transe.accepted
# shortcut: English cue stems per role local name, extend for new vocabularies or languages.
ROLE_CUES = {
    "director": ("direct",), "producer": ("produc",), "production": ("produc", "studio"),
    "writer": ("writ", "screenplay", "script", "story"), "starring": ("star", "cast"),
    "composer": ("music", "score", "compos"), "cinematographer": ("cinematograph", "photograph"),
    "distribution": ("distribut", "released by"),
}
NEGATION_CUES = ("not", "never", "incorrectly", "erroneously", "misattributed", "wrongly", "uncredited")
NOT_NEGATION = ("not only", "not just", "not merely", "never before")  # emphasis, not denial
PARTIAL_CUES = ("include", "includes", "including", "among", "such as", "also", "other", "others", "etc")
# The movie graph was built from DBpedia/Wikidata, so these hosts cannot independently confirm it.
CIRCULAR_HOSTS = ("dbpedia.org", "kg.org")
SHARED_PROVENANCE_HOSTS = ("wikipedia.org", "wikidata.org")
EVIDENCE_FIELDS = {"query_id", "candidate", "source_url", "quote", "labels", "old_fact"}


def tokens(text):
    """Case- and punctuation-insensitive word tokens, padded for whole-phrase matching."""
    text = unicodedata.normalize("NFKC", html.unescape(str(text))).casefold()
    return " " + " ".join(re.findall(r"\w+", text)) + " "


def contains(text, phrase):
    phrase = tokens(phrase)
    return phrase.strip() != "" and phrase in tokens(text)


def local_name(iri):
    return re.split(r"[/#:]", str(iri))[-1]


def labels_of(graph, entity):
    return sorted(str(label) for label in graph.objects(entity, RDFS.label))


def names_of(graph, entity):
    """Labels plus their base form without a trailing disambiguator, e.g. "The Mummy (2017 film)"."""
    labels = labels_of(graph, entity)
    return sorted(set(labels) | {re.sub(r"\s*\([^()]*\)$", "", label) for label in labels} - {""})


def compatible(graph, ontology, entity, expected, *, typed):
    """entity may fill a slot of class expected: typed so, or (if allowed) used so and not disjoint."""
    declared = set(graph.objects(entity, RDF.type))
    if declared & disjoint_types(ontology).get(expected, set()):
        return False
    if expected in declared:
        return True
    if typed:
        return False
    used = {p for p in ontology.subjects(RDFS.range, expected) if (None, p, entity) in graph}
    return bool(used)


def film_dates(graph, ontology, film):
    """Date-like literals on the subject, e.g. a release date, for disambiguation."""
    found = {}
    for predicate, value in graph.predicate_objects(film):
        if isinstance(value, Literal) and (value.datatype in {XSD.date, XSD.gYear, XSD.dateTime}
                                           or "release" in local_name(predicate).casefold()):
            found.setdefault(local_name(predicate), []).append(str(value))
    return {key: sorted(values) for key, values in sorted(found.items())}


def normalize_proposal(proposal):
    if hasattr(proposal, "candidate"):  # hybrid_suggestions.Proposal
        proposal = vars(proposal)
    if isinstance(proposal, dict):
        kind, observed, candidate = proposal["kind"], proposal.get("observed"), proposal["candidate"]
        score, flagged = proposal.get("score"), bool(proposal.get("flagged"))
    else:
        kind, observed, candidate, score = proposal
        flagged = False
    flagged = flagged or kind.startswith("flagged_")
    return KIND_OF[kind.replace("flagged_", "")], observed and tuple(observed), tuple(candidate), score, flagged


def query_key(kind, observed, candidate):
    if kind == "missing":
        return kind, candidate[0], candidate[1], None
    return kind, *observed


def query_id(key):
    kind, *terms = key
    digest = hashlib.sha256("\n".join([kind, *(str(t or "") for t in terms)]).encode()).hexdigest()
    return f"{kind}-{digest[:20]}"


def build_queries(graph, ontology, predicates, proposals, *, limit):
    """Return at most limit JSON-ready query packets, most uncertain first, in a deterministic order.

    predicates maps each repairable role predicate to its single range class (benchmark_transe style).
    proposals are (kind, observed, candidate, score) tuples or dicts with kind, observed, candidate, score
    and flagged. Credits in an existing ontology conflict get a wrong_object query even without a proposal.
    """
    if limit < 0:
        raise ValueError("limit must be non-negative.")
    conflicts, _ = repair_conflicts(graph, ontology, expanded=True)
    in_conflict = {t for witnesses in conflicts for t in witnesses}
    grouped = defaultdict(dict)
    flagged = set()
    for proposal in proposals:
        kind, observed, candidate, score, is_flagged = normalize_proposal(proposal)
        if candidate[1] not in predicates or (observed is not None and observed[1] not in predicates):
            continue
        key = query_key(kind, observed, candidate)
        if is_flagged or observed in in_conflict:
            flagged.add(key)
        score = float("-inf") if score is None else float(score)
        grouped[key][candidate] = max(score, grouped[key].get(candidate, float("-inf")))
    for triple in in_conflict:
        if triple[1] in predicates and isinstance(triple[2], URIRef):
            grouped.setdefault(("wrong_object", *triple), {})
            flagged.add(("wrong_object", *triple))

    def priority(key):
        best = max(grouped[key].values(), default=float("-inf"))
        return key not in flagged, -best, KINDS.index(key[0]), [str(t or "") for t in key[1:]]

    roles = {str(p): str(expected) for p, expected in sorted(predicates.items())}
    packets = []
    for key in sorted(grouped, key=priority)[:limit]:
        kind, subject, predicate, obj = key
        observed = None if kind == "missing" else [str(subject), str(predicate), str(obj)]
        ranked = sorted(grouped[key].items(), key=lambda item: (-item[1], triple_line(item[0])))
        candidates = [
            {"id": f"c{rank}", "triple": [str(t) for t in triple], "object_labels": labels_of(graph, triple[2]),
             "predicate_name": local_name(triple[1])}
            for rank, (triple, _) in enumerate(ranked[:MAX_CANDIDATES], 1)
        ]
        co_credits = sorted({(local_name(p), label) for p in (predicate,) if p in predicates
                             for o in graph.objects(subject, p) if (subject, p, o) != (subject, predicate, obj)
                             for label in labels_of(graph, o) or [str(o)]})[:MAX_CO_CREDITS]
        packets.append({
            "query_id": query_id(key),
            "kind": kind,
            "observed": observed,
            "observed_labels": labels_of(graph, obj) if obj is not None else None,
            "subject": {"iri": str(subject), "labels": labels_of(graph, subject),
                        "dates": film_dates(graph, ontology, subject)},
            "predicate": {"iri": str(predicate), "name": local_name(predicate), "range": roles[str(predicate)]},
            "flagged_by_ontology": key in flagged,
            "candidates": candidates,
            "known_co_credits": [{"role": role, "label": label} for role, label in co_credits],
            "allowed_predicates": roles,
        })
    if len({packet["query_id"] for packet in packets}) != len(packets):
        raise ValueError("Query id collision.")
    return packets


def load_evidence(path):
    """Read JSONL; unparsable lines become records that apply_evidence rejects as malformed."""
    records = []
    with open(path, encoding="utf-8") as handle:
        for number, line in enumerate(handle, 1):
            if line.strip():
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError:
                    records.append({"_invalid_json_line": number})
    return records


def check_source(record):
    """Return (provenance, None) or (None, reason) for the record's citation shape."""
    url, quote = record.get("source_url"), record.get("quote")
    if not isinstance(url, str) or not isinstance(quote, str):
        return None, "missing_source"
    parts = urlsplit(url)
    host = (parts.hostname or "").casefold()
    if parts.scheme != "https" or not host or "." not in host or parts.username or parts.password \
            or is_ip(host):
        return None, "invalid_source_url"
    if any(host == h or host.endswith("." + h) for h in CIRCULAR_HOSTS):
        return None, "circular_source"
    if not MIN_QUOTE <= len(quote.strip()) <= MAX_QUOTE:
        return None, "invalid_quote_length"
    return {"source_url": url, "host": host,
            "shared_provenance_with_dbpedia": any(host == h or host.endswith("." + h)
                                                  for h in SHARED_PROVENANCE_HOSTS),
            "quote_sha256": hashlib.sha256(quote.encode()).hexdigest(),
            "quote_excerpt": quote[:160]}, None


def is_ip(host):
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        return False


def years(text):
    return set(re.findall(r"(?<!\d)(?:18|19|20)\d\d(?!\d)", str(text)))


def subject_bound(graph, subject, url, quote):
    """The quote or URL slug names the subject and names no year only when it includes one of the subject's.

    The year rule stops a base title ("Jamaica Inn") binding a same-titled work from another year.
    """
    slug = tokens(urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1].replace("_", " ").replace("-", " "))
    if not any(contains(quote, name) or slug.startswith(tokens(name)) for name in names_of(graph, subject)):
        return False
    known = set().union(*map(years, labels_of(graph, subject)),
                        *(years(v) for values in film_dates(graph, None, subject).values() for v in values))
    cited = years(quote) | years(slug)
    return not (known and cited and not known & cited)


def negated(quote):
    text = tokens(quote)
    for phrase in NOT_NEGATION:
        text = text.replace(tokens(phrase), " ")
    return any(tokens(cue) in text for cue in NEGATION_CUES)


def role_cued(predicate, quote):
    cues = ROLE_CUES.get(local_name(predicate), (local_name(predicate)[:6].casefold(),))
    text = tokens(quote)
    return any(" " + cue.casefold() in text for cue in cues)


def unique_names(graph, ontology, entity, expected):
    """Names of entity that no other compatible entity shares."""
    found = []
    for name in names_of(graph, entity):
        holders = {s for s in graph.subjects(RDFS.label, None)
                   if any(tokens(other) == tokens(name) for other in names_of(graph, s))}
        if all(s == entity or not compatible(graph, ontology, s, expected, typed=False) for s in holders):
            found.append(name)
    return found


def check_record(graph, ontology, query, record, provenance):
    """Return (candidate triple, None) when identity and role are bound, else (None, reason)."""
    triple = record.get("candidate")
    if not (isinstance(triple, list) and len(triple) == 3 and all(isinstance(t, str) for t in triple)):
        return None, "malformed_candidate"
    subject, predicate, obj = map(URIRef, triple)
    allowed = query.get("allowed_predicates") or {}
    if str(predicate) not in allowed:
        return None, "predicate_not_allowed"
    expected = URIRef(allowed[str(predicate)])
    if ((predicate, RDF.type, OWL.ObjectProperty) not in ontology
            or (predicate, RDFS.range, expected) not in ontology):
        return None, "predicate_not_in_ontology"
    if str(subject) != query["subject"]["iri"]:
        return None, "candidate_outside_query"
    observed = query.get("observed")
    if query["kind"] == "missing" and str(predicate) != query["predicate"]["iri"]:
        return None, "candidate_outside_query"
    # The observed triple itself is in scope, so a source can confirm it.
    if query["kind"] == "wrong_object" and str(predicate) != observed[1]:
        return None, "candidate_outside_query"
    if query["kind"] == "wrong_predicate" and str(obj) != observed[2]:
        return None, "candidate_outside_query"
    for domain in ontology.objects(predicate, RDFS.domain):
        if not compatible(graph, ontology, subject, domain, typed=False):
            return None, "subject_type_mismatch"
    if (obj, None, None) not in graph:
        return None, "unknown_entity"
    # The packet supplied this identity: a shortlisted candidate or the observed triple being confirmed.
    shortlisted = triple in [c.get("triple") for c in query.get("candidates", ())] or triple == observed
    if not compatible(graph, ontology, obj, expected, typed=not shortlisted):
        return None, "object_type_mismatch"
    claimed = (record.get("labels") or {}).get("object") if isinstance(record.get("labels"), dict) else None
    if not shortlisted and claimed is None:
        return None, "new_entity_without_label"
    if claimed is not None and not any(tokens(claimed) == tokens(label) for label in labels_of(graph, obj)):
        return None, "label_mismatch"
    quote = record["quote"]
    mentioned = [name for name in names_of(graph, obj) if contains(quote, name)]
    if not mentioned:
        return None, "quote_lacks_entity"
    if not set(mentioned) & set(unique_names(graph, ontology, obj, expected)):
        return None, "ambiguous_label"
    if not subject_bound(graph, subject, provenance["source_url"], quote):
        return None, "quote_lacks_subject"
    if not role_cued(predicate, quote):
        return None, "quote_lacks_role"
    if negated(quote):  # "was not produced by X" must neither add X nor confirm X
        return None, "quote_negated"
    return (subject, predicate, obj), None


def check_old_fact(graph, ontology, observed, candidate, record):
    """Return (provenance, None) when old-fact evidence passes lexical prefilters, else (None, reason).

    Passing here never authorizes a removal by itself; apply_evidence also requires semantic approval.
    """
    old = record.get("old_fact")
    if old is None:
        return None, "no_old_fact_evidence"
    if not isinstance(old, dict) or old.get("relation") not in {"contradiction", "complete_listing"}:
        return None, "malformed_old_fact"
    provenance, reason = check_source(old)
    if reason:
        return None, "old_fact_" + reason
    quote, old_label = old["quote"], names_of(graph, observed[2])
    if not subject_bound(graph, observed[0], old["source_url"], quote):
        return None, "old_fact_lacks_subject"
    if old["relation"] == "contradiction":
        if not (any(contains(quote, label) for label in old_label) and negated(quote)):
            return None, "old_fact_not_explicit"
    elif not (role_cued(observed[1], quote) and any(contains(quote, name) for name in names_of(graph, candidate[2]))
              and not any(contains(quote, label) for label in old_label)):
        return None, "old_fact_listing_inconsistent"
    elif any(contains(quote, cue) for cue in PARTIAL_CUES):
        return None, "old_fact_listing_partial"
    return provenance, None


def approval_key(query_id, old):
    """The exact old-fact claim an independent semantic reviewer must approve, bound to one query."""
    return query_id, old["relation"], old["source_url"], old["quote"]


def ontology_rejects(graph, ontology, observed):
    """True when observed alone violates the ontology: an object-property literal, or a domain/range clash
    with an asserted rdf:type of its subject or object that is not itself contested by a disjoint type.

    Being one of two credits in an inferred type clash, or clashing with a proposed candidate, is not enough.
    """
    conflicts, _ = repair_conflicts(graph, ontology, expanded=True)
    contested = {w[0][0] for w in conflicts if len(w) == 2 and all(t[1] == RDF.type for t in w)}
    for witnesses in conflicts:
        others = [t for t in witnesses if t != observed]
        if observed not in witnesses:
            continue
        if not others:
            return True
        if all(t[1] == RDF.type and t[0] in (observed[0], observed[2]) and t[0] not in contested for t in others):
            return True
    return False


def candidate_conflicts(graph, ontology, observed, candidate):
    """True when candidate violates the ontology against facts other than observed."""
    trial = Graph()
    trial += graph
    if observed is not None:
        trial.remove(observed)
    trial.add(candidate)
    conflicts, _ = repair_conflicts(trial, ontology, expanded=True)
    return any(candidate in witnesses for witnesses in conflicts)


def apply_evidence(graph, ontology, queries, evidence, replacements, additions, *, verified_passages=None,
                   semantic_approvals=None):
    """Return (replacements, additions, audit) after replaying researcher evidence.

    replacements/additions use the predicted_repairs format and are copied, never mutated. Supported
    candidates become additions; an observed triple is replaced only with explicit old-fact evidence or
    when the ontology rejects keeping it. Confidence or other self-reported fields are ignored.
    verified_passages, if given, is a set of (source_url, quote) pairs whose text was found on the page;
    any other cited passage is then rejected. That is existence only, never meaning.
    semantic_approvals is a separate set of approval_key(query_id, old_fact) tuples from an independent
    reviewer who judged the claim's meaning. Without it (the default) old-fact evidence never removes a credit.
    """
    replacements = {key: dict(value) for key, value in replacements.items()}
    additions = dict(additions)
    audit = {"accepted": [], "abstained": [], "rejected": [],
             "passage_verification": "not_performed" if verified_passages is None else "required",
             "semantic_verification": "not_performed" if semantic_approvals is None else "required"}
    by_id = {}
    for query in queries:
        if query["query_id"] in by_id:
            raise ValueError(f"Duplicate query id {query['query_id']}.")
        by_id[query["query_id"]] = query

    def reject(index, record, reason):
        query = record.get("query_id") if isinstance(record, dict) else None
        audit["rejected"].append({"record": index, "query_id": query if isinstance(query, str) else None,
                                  "reason": reason})

    supported = defaultdict(list)  # query id -> [(candidate, provenance, old-fact provenance or reason)]
    for index, record in enumerate(evidence):
        if not isinstance(record, dict) or "_invalid_json_line" in record:
            reject(index, record, "malformed_record")
            continue
        query = by_id.get(record.get("query_id"))
        if query is None:
            reject(index, record, "unknown_query")
            continue
        provenance, reason = check_source(record)
        if reason:
            reject(index, record, reason)
            continue
        if verified_passages is not None and (record["source_url"], record["quote"]) not in verified_passages:
            reject(index, record, "passage_not_verified")
            continue
        candidate, reason = check_record(graph, ontology, query, record, provenance)
        if reason:
            reject(index, record, reason)
            continue
        if candidate_conflicts(graph, ontology, query["observed"] and tuple(map(URIRef, query["observed"])),
                               candidate):
            reject(index, record, "candidate_violates_ontology")
            continue
        provenance["ignored_fields"] = sorted(set(record) - EVIDENCE_FIELDS)
        provenance["passage_verified"] = None if verified_passages is None else True
        old = None
        if query["observed"] is not None and candidate != tuple(map(URIRef, query["observed"])):
            observed = tuple(map(URIRef, query["observed"]))
            old, old_reason = check_old_fact(graph, ontology, observed, candidate, record)
            fact = record.get("old_fact")
            if old is not None:
                old["relation"] = fact["relation"]
                old["passage_verified"] = None if verified_passages is None else \
                    (fact["source_url"], fact["quote"]) in verified_passages
                old["semantic_approved"] = semantic_approvals is not None \
                    and approval_key(query["query_id"], fact) in semantic_approvals
                if old["passage_verified"] is False:
                    old, old_reason = None, "old_fact_passage_not_verified"
                elif not old["semantic_approved"]:
                    provenance["old_fact_unapproved"] = old
                    old, old_reason = None, "old_fact_not_semantically_approved"
            if old is None and fact is not None:
                provenance["old_fact_rejected"] = old_reason
        supported[query["query_id"]].append((candidate, provenance, old))

    resolved = {}
    for qid in sorted(by_id):
        found = supported.get(qid, [])
        observed = by_id[qid]["observed"] and tuple(map(URIRef, by_id[qid]["observed"]))
        resolved[qid] = (found, observed, any(c == observed for c, _, _ in found),
                         sorted({c for c, _, _ in found if c != observed}))
    # Pooled over all queries on the same observed triple, so query order never decides a replacement.
    confirmed = {observed for _, observed, confirms, _ in resolved.values() if confirms}
    eligible = defaultdict(set)  # observed -> evidence replacements that pass on their own
    for found, observed, confirms, others in resolved.values():
        # An alternative already in the graph is never an edit: predicted_repairs would drop it.
        if observed is not None and not confirms and len(others) == 1 and others[0] not in graph and (
                any(c == others[0] and o is not None for c, _, o in found)
                or ontology_rejects(graph, ontology, observed)):
            eligible[observed].add(others[0])
    for observed in confirmed:
        # Verified support for the observed fact blocks every replacement of it.
        replacements.pop(observed, None)

    for qid, (found, observed, confirms, others) in resolved.items():
        if not found:
            audit["abstained"].append({"query_id": qid, "reason": "no_valid_evidence"})
            continue
        if observed not in confirmed and eligible.get(observed) == set(others) and len(others) == 1:
            candidate = others[0]
            old = next((o for c, _, o in found if c == candidate and o is not None), None)
            replacements[observed] = {candidate: EVIDENCE_COST}
            additions.pop(candidate, None)
            audit["accepted"].append(entry(qid, "replace", observed, candidate, found, old))
            continue
        for candidate in others:
            if candidate in graph:
                audit["abstained"].append({"query_id": qid, "reason": "candidate_already_observed",
                                           "candidate": triple_line(candidate)})
                continue
            if candidate not in {c for choice in replacements.values() for c in choice}:
                additions[candidate] = min(EVIDENCE_COST, additions.get(candidate, 0))
            audit["accepted"].append(entry(qid, "add", observed, candidate, found, None))
        if observed is not None and not confirms:
            reason = ("observed_confirmed" if observed in confirmed
                      else "conflicting_queries" if len(eligible.get(observed, ())) > 1
                      else "multiple_supported_candidates" if len(others) > 1
                      else "candidate_already_observed" if others[0] in graph else "no_old_fact_evidence")
            audit["abstained"].append({"query_id": qid, "reason": "replacement_" + reason,
                                       "kept": triple_line(observed)})
        if confirms:
            audit["accepted"].append(entry(qid, "confirm", observed, observed, found, None))
    return replacements, additions, audit


def entry(qid, action, observed, candidate, found, old):
    return {"query_id": qid, "action": action, "observed": triple_line(observed) if observed else None,
            "candidate": triple_line(candidate),
            "sources": [p for c, p, _ in found if c == candidate], "old_fact_source": old,
            "basis": None if action != "replace" else "semantic_old_fact" if old else "ontology_rule"}


def page_text(raw):
    raw = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", raw)
    return re.sub(r"<[^>]+>", " ", raw)


def verify_passages(evidence, fetch, *, max_fetches=50):
    """Return the (url, quote) pairs whose quote tokens occur in the fetched page text.

    fetch(url) -> str or None is supplied by the caller (with its own cache and rate limit); unfetched
    or unmatched passages are simply absent, so apply_evidence rejects them when this set is passed.
    """
    pairs = set()
    for record in evidence:
        if isinstance(record, dict):
            for item in (record, record.get("old_fact")):
                if isinstance(item, dict) and isinstance(item.get("source_url"), str) \
                        and isinstance(item.get("quote"), str) and check_source(item)[1] is None:
                    pairs.add((item["source_url"], item["quote"]))
    pages, verified = {}, set()
    for url, quote in sorted(pairs):
        if url not in pages:
            if len(pages) >= max_fetches:
                continue
            pages[url] = tokens(page_text(fetch(url) or ""))
        if tokens(quote).strip() and tokens(quote) in pages[url]:
            verified.add((url, quote))
    return verified
