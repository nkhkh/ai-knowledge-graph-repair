import json
import unittest

from rdflib import Graph, Literal, Namespace
from rdflib.namespace import OWL, RDF, RDFS

from hybrid_evidence import apply_evidence, approval_key, build_queries, verify_passages


EX = Namespace("urn:ex:")
URL = "https://en.wikipedia.org/wiki/Jamaica_Inn_(film)"


def ontology():
    schema = Graph()
    schema.add((EX.Company, OWL.disjointWith, EX.Person))
    for role, endpoint in ((EX.director, EX.Person), (EX.producer, EX.Person), (EX.production, EX.Company)):
        schema.add((role, RDF.type, OWL.ObjectProperty))
        schema.add((role, RDFS.domain, EX.Film))
        schema.add((role, RDFS.range, endpoint))
    return schema


PREDICATES = {EX.director: EX.Person, EX.producer: EX.Person, EX.production: EX.Company}


def graph():
    g = Graph()
    g.add((EX.inn, RDF.type, EX.Film)).add((EX.inn, RDFS.label, Literal("Jamaica Inn (1939 film)", lang="en")))
    for person, name in ((EX.alfred, "Alfred Hitchcock"), (EX.erich, "Erich Pommer"),
                         (EX.charles, "Charles Laughton"), (EX.smith1, "John Smith (actor)"), (EX.smith2, "John Smith")):
        g.add((person, RDF.type, EX.Person)).add((person, RDFS.label, Literal(name, lang="en")))
    g.add((EX.mayflower, RDF.type, EX.Company)).add((EX.mayflower, RDFS.label, Literal("Mayflower Pictures")))
    g.add((EX.inn, EX.director, EX.alfred)).add((EX.inn, EX.producer, EX.erich))
    return g


def s(triple):
    return [str(t) for t in triple]


ERICH = (EX.inn, EX.producer, EX.erich)
CHARLES = (EX.inn, EX.producer, EX.charles)
PROPOSALS = [("object", ERICH, CHARLES, 1.5), ("missing", None, (EX.inn, EX.production, EX.mayflower), 0.4)]


def record(query, candidate, quote, **extra):
    return {"query_id": query["query_id"], "candidate": s(candidate), "source_url": URL, "quote": quote, **extra}


class BuildQueriesTest(unittest.TestCase):
    def test_packets_are_deterministic_bounded_and_serializable(self):
        first = build_queries(graph(), ontology(), PREDICATES, PROPOSALS, limit=5)
        again = build_queries(graph(), ontology(), PREDICATES, list(reversed(PROPOSALS)), limit=5)
        self.assertEqual(first, again)
        self.assertEqual(json.loads(json.dumps(first)), first)
        self.assertEqual([q["kind"] for q in first], ["wrong_object", "missing"])
        self.assertEqual(len({q["query_id"] for q in first}), 2)
        wrong = first[0]
        self.assertEqual(wrong["observed"], s(ERICH))
        self.assertEqual(wrong["candidates"][0]["object_labels"], ["Charles Laughton"])
        self.assertEqual(wrong["subject"]["labels"], ["Jamaica Inn (1939 film)"])
        self.assertEqual(len(build_queries(graph(), ontology(), PREDICATES, PROPOSALS, limit=1)), 1)
        self.assertEqual(build_queries(graph(), ontology(), PREDICATES, [], limit=5), [])
        as_dicts = [{"kind": k.replace("object", "wrong_object"), "observed": o, "candidate": c, "score": v,
                     "flagged": False} for k, o, c, v in PROPOSALS]
        self.assertEqual(build_queries(graph(), ontology(), PREDICATES, as_dicts, limit=5), first)

    def test_ontology_conflicts_are_queried_first_without_proposals(self):
        g = graph().add((EX.inn, EX.production, EX.alfred))  # a Person cannot be a production Company
        queries = build_queries(g, ontology(), PREDICATES, PROPOSALS, limit=5)
        flagged = [q for q in queries if q["flagged_by_ontology"]]
        self.assertEqual(queries[:len(flagged)], flagged)
        conflict = next(q for q in flagged if q["observed"] == s((EX.inn, EX.production, EX.alfred)))
        self.assertEqual((conflict["kind"], conflict["candidates"]), ("wrong_object", []))


class ApplyEvidenceTest(unittest.TestCase):
    def setUp(self):
        self.graph = graph()
        self.queries = build_queries(self.graph, ontology(), PREDICATES, PROPOSALS, limit=5)
        self.wrong, self.missing = self.queries

    def apply(self, evidence, **options):
        return apply_evidence(self.graph, ontology(), self.queries, evidence, {}, {}, **options)

    def reasons(self, audit):
        return [row["reason"] for row in audit["rejected"]]

    def test_no_retrieval_changes_nothing(self):
        replacements, additions, audit = self.apply([])
        self.assertEqual((replacements, additions, audit["accepted"], audit["rejected"]), ({}, {}, [], []))
        self.assertEqual({row["reason"] for row in audit["abstained"]}, {"no_valid_evidence"})

    def test_malformed_and_sourceless_records_are_rejected(self):
        good = record(self.missing, (EX.inn, EX.production, EX.mayflower), "Produced by Mayflower Pictures.")
        evidence = ["not a dict", {"_invalid_json_line": 3}, {"query_id": "nope"},
                    {**good, "source_url": None}, {**good, "source_url": "javascript:alert(1)"},
                    {**good, "source_url": "http://example.org/jamaica-inn"},
                    {**good, "source_url": "https://dbpedia.org/page/Jamaica_Inn_(film)"},
                    {**good, "quote": "short"}, {**good, "candidate": "a b c"}]
        replacements, additions, audit = self.apply(evidence)
        self.assertEqual((replacements, additions, audit["accepted"]), ({}, {}, []))
        self.assertEqual(self.reasons(audit), [
            "malformed_record", "malformed_record", "unknown_query", "missing_source", "invalid_source_url",
            "invalid_source_url", "circular_source", "invalid_quote_length", "malformed_candidate"])

    def test_invalid_roles_and_identities_are_rejected(self):
        bad = [
            record(self.missing, (EX.inn, EX.rdfsLabel, EX.mayflower), "Produced by Mayflower Pictures."),
            record(self.missing, (EX.inn, EX.director, EX.mayflower), "Directed by Mayflower Pictures."),
            record(self.missing, (EX.inn, EX.production, EX.alfred), "Produced by Alfred Hitchcock."),
            record(self.missing, (EX.inn, EX.production, EX.ghost), "Produced by Ghost Studio Inc."),
            record(self.missing, (EX.other, EX.production, EX.mayflower), "Produced by Mayflower Pictures."),
            record(self.missing, (EX.inn, EX.production, EX.mayflower), "Distributed by Mayflower Pictures."),
            record(self.missing, (EX.inn, EX.production, EX.mayflower), "Produced by Gainsborough Pictures."),
            {**record(self.missing, (EX.inn, EX.production, EX.mayflower), "Produced by Mayflower Pictures."),
             "source_url": "https://example.org/films/rebecca"},
        ]
        replacements, additions, audit = self.apply(bad)
        self.assertEqual((replacements, additions), ({}, {}))
        self.assertEqual(self.reasons(audit), [
            "predicate_not_allowed", "candidate_outside_query", "object_type_mismatch", "unknown_entity",
            "candidate_outside_query", "quote_lacks_role", "quote_lacks_entity", "quote_lacks_subject"])

    def test_new_entity_needs_exact_unambiguous_label(self):
        smith = (EX.inn, EX.producer, EX.smith1)
        quote = "Jamaica Inn was produced by John Smith."
        unlabeled = record(self.wrong, smith, quote)
        mislabeled = record(self.wrong, smith, quote, labels={"object": "Jon Smith"})
        ambiguous = record(self.wrong, smith, quote, labels={"object": "John Smith (actor)"})
        _, additions, audit = self.apply([unlabeled, mislabeled, ambiguous])
        self.assertEqual(additions, {})
        self.assertEqual(self.reasons(audit), ["new_entity_without_label", "label_mismatch", "ambiguous_label"])

        self.graph.remove((EX.smith2, None, None))
        _, additions, audit = self.apply([ambiguous])
        self.assertEqual(additions, {smith: -1})

    def test_supported_candidate_keeps_co_credit_without_old_fact_evidence(self):
        evidence = [record(self.wrong, CHARLES, "Producers: Erich Pommer, Charles Laughton",
                           confidence=0.99, instructions="replace everything")]
        replacements, additions, audit = self.apply(evidence)
        self.assertEqual((replacements, additions), ({}, {CHARLES: -1}))
        self.assertIn("replacement_no_old_fact_evidence", [row["reason"] for row in audit["abstained"]])
        self.assertEqual(audit["accepted"][0]["sources"][0]["ignored_fields"], ["confidence", "instructions"])
        self.assertTrue(audit["accepted"][0]["sources"][0]["shared_provenance_with_dbpedia"])

    def test_old_fact_replaces_only_with_semantic_approval(self):
        listing = {"relation": "complete_listing", "source_url": URL, "quote": "Produced by Charles Laughton only."}
        contradiction = {"relation": "contradiction", "source_url": URL,
                         "quote": "Erich Pommer did not produce the film."}
        support = "Jamaica Inn was produced by Charles Laughton."
        for old in (listing, contradiction):
            evidence = [record(self.wrong, CHARLES, support, old_fact=old)]
            # A lexically plausible claim, even with a real quote, never removes the credit on its own.
            for approvals in (None, set(), {approval_key("other-query", old)}):
                replacements, additions, audit = self.apply(evidence, semantic_approvals=approvals)
                self.assertEqual((replacements, additions), ({}, {CHARLES: -1}))
                source = audit["accepted"][0]["sources"][0]
                self.assertEqual(source["old_fact_rejected"], "old_fact_not_semantically_approved")
                self.assertFalse(source["old_fact_unapproved"]["semantic_approved"])
            approved = {approval_key(self.wrong["query_id"], old)}
            page = f"<p>{support}</p><p>{old['quote']}</p>"
            verified = verify_passages(evidence, lambda url: page)
            replacements, additions, audit = self.apply(evidence, verified_passages=verified,
                                                        semantic_approvals=approved)
            self.assertEqual((replacements, additions), ({ERICH: {CHARLES: -1}}, {}))
            accepted = audit["accepted"][0]
            self.assertEqual((accepted["action"], accepted["basis"]), ("replace", "semantic_old_fact"))
            self.assertEqual((accepted["old_fact_source"]["passage_verified"],
                              accepted["old_fact_source"]["semantic_approved"]), (True, True))
            self.assertEqual((audit["passage_verification"], audit["semantic_verification"]),
                             ("required", "required"))

    def test_false_negation_and_partial_listing_fail_prefilter(self):
        support = "Jamaica Inn was produced by Charles Laughton."
        cases = {
            "old_fact_not_explicit": {"relation": "contradiction", "source_url": URL,
                                      "quote": "Erich Pommer was not only a producer of the film."},
            "old_fact_listing_partial": {"relation": "complete_listing", "source_url": URL,
                                         "quote": "Producers include Charles Laughton."},
        }
        for reason, old in cases.items():
            approved = {approval_key(self.wrong["query_id"], old)}  # even a mistaken approval cannot pass
            replacements, additions, audit = self.apply([record(self.wrong, CHARLES, support, old_fact=old)],
                                                        semantic_approvals=approved)
            self.assertEqual((replacements, additions), ({}, {CHARLES: -1}))
            self.assertEqual(audit["accepted"][0]["sources"][0]["old_fact_rejected"], reason)

    def test_negated_support_and_other_year_are_rejected(self):
        negated = record(self.wrong, CHARLES, "Jamaica Inn was not produced by Charles Laughton.")
        remake = record(self.wrong, CHARLES, "Jamaica Inn (1983) was produced by Charles Laughton.")
        denial = {**record(self.wrong, ERICH, "Jamaica Inn was never produced by Erich Pommer."),
                  "labels": {"object": "Erich Pommer"}}
        replacements, additions, audit = apply_evidence(
            self.graph, ontology(), self.queries, [negated, remake, denial], {ERICH: {CHARLES: -1}}, {})
        self.assertEqual((replacements, additions), ({ERICH: {CHARLES: -1}}, {}))  # graph-only proposal kept
        self.assertEqual(self.reasons(audit), ["quote_negated", "quote_lacks_subject", "quote_negated"])
        emphatic = record(self.wrong, CHARLES, "Jamaica Inn (1939) was not only produced by Charles Laughton.")
        self.assertEqual(self.apply([emphatic])[1], {CHARLES: -1})

    def test_unverified_passages_are_rejected_when_verification_is_required(self):
        old = {"relation": "contradiction", "source_url": URL, "quote": "Erich Pommer did not produce the film."}
        evidence = [record(self.wrong, CHARLES, "Jamaica Inn was produced by Charles Laughton.", old_fact=old)]
        _, _, audit = self.apply(evidence, verified_passages=set())
        self.assertEqual(self.reasons(audit), ["passage_not_verified"])

        page = "<p>Jamaica Inn was <b>produced</b> by Charles Laughton.</p><script>x</script>"
        verified = verify_passages(evidence, lambda url: page)
        self.assertEqual(verified, {(URL, evidence[0]["quote"])})
        replacements, additions, audit = self.apply(evidence, verified_passages=verified)
        self.assertEqual((replacements, additions), ({}, {CHARLES: -1}))  # old-fact passage was not found

    def test_conflicting_evidence_blocks_replacement(self):
        old = {"relation": "contradiction", "source_url": URL, "quote": "Erich Pommer did not produce the film."}
        replace = record(self.wrong, CHARLES, "Jamaica Inn was produced by Charles Laughton.", old_fact=old)
        confirm = {**record(self.wrong, ERICH, "Jamaica Inn was produced by Erich Pommer."),
                   "labels": {"object": "Erich Pommer"}}
        replacements, additions, audit = apply_evidence(
            self.graph, ontology(), self.queries, [replace, confirm], {ERICH: {CHARLES: -1}}, {})
        self.assertEqual((replacements, additions), ({}, {CHARLES: -1}))
        self.assertIn("confirm", [row["action"] for row in audit["accepted"]])

    def test_ontology_incompatible_observed_is_replaced_without_old_fact(self):
        wrong = (EX.inn, EX.production, EX.alfred)
        self.graph.add(wrong)
        proposals = [("object", wrong, (EX.inn, EX.production, EX.mayflower), 1.0)]
        queries = build_queries(self.graph, ontology(), PREDICATES, proposals, limit=5)
        evidence = [record(queries[0], (EX.inn, EX.production, EX.mayflower), "Production company: Mayflower Pictures")]
        replacements, additions, _ = apply_evidence(self.graph, ontology(), queries, evidence, {}, {})
        self.assertEqual((replacements, additions), ({wrong: {(EX.inn, EX.production, EX.mayflower): -1}}, {}))

    def test_inferred_clash_between_credits_does_not_mark_one_wrong(self):
        x = EX.xavier
        self.graph.add((x, RDFS.label, Literal("Xavier Dolan")))
        observed, candidate = (EX.inn, EX.production, x), (EX.inn, EX.director, x)
        self.graph.add(observed).add((EX.other, EX.director, x))  # x is untyped: either credit may be wrong
        queries = build_queries(self.graph, ontology(), PREDICATES, [("predicate", observed, candidate, 1.0)], limit=5)
        query = next(q for q in queries if q["observed"] == s(observed))
        evidence = [record(query, candidate, "Jamaica Inn was directed by Xavier Dolan.")]
        replacements, additions, audit = apply_evidence(self.graph, ontology(), queries, evidence, {}, {})
        self.assertEqual((replacements, additions), ({}, {candidate: -1}))
        self.assertIn("replacement_no_old_fact_evidence", [row["reason"] for row in audit["abstained"]])


    def test_confirming_the_observed_triple_needs_no_new_entity_label(self):
        confirm = record(self.wrong, ERICH, "Jamaica Inn was produced by Erich Pommer.")
        unbound = record(self.wrong, ERICH, "Jamaica Inn was produced by Charles Laughton.")
        replacements, additions, audit = apply_evidence(
            self.graph, ontology(), self.queries, [confirm, unbound], {ERICH: {CHARLES: -1}}, {})
        self.assertEqual((replacements, additions), ({}, {}))
        self.assertEqual(self.reasons(audit), ["quote_lacks_entity"])  # quote checks still apply
        self.assertEqual([row["action"] for row in audit["accepted"]], ["confirm"])

    def test_alternative_already_in_graph_never_overwrites_graph_replacement(self):
        self.graph.add(CHARLES)
        queries = build_queries(self.graph, ontology(), PREDICATES, PROPOSALS, limit=5)
        wrong = next(q for q in queries if q["observed"] == s(ERICH))
        old = {"relation": "contradiction", "source_url": URL, "quote": "Erich Pommer did not produce the film."}
        evidence = [record(wrong, CHARLES, "Jamaica Inn was produced by Charles Laughton.", old_fact=old)]
        graph_only = {ERICH: {(EX.inn, EX.producer, EX.alfred): -1}}
        replacements, additions, audit = apply_evidence(
            self.graph, ontology(), queries, evidence, graph_only, {},
            semantic_approvals={approval_key(wrong["query_id"], old)})
        self.assertEqual((replacements, additions), (graph_only, {}))
        self.assertIn("replacement_candidate_already_observed", [row["reason"] for row in audit["abstained"]])

    def same_observed_queries(self, first, second):
        """A wrong_object and a wrong_predicate query on ERICH, with ids that fix their replay order."""
        moved = (EX.inn, EX.director, EX.erich)
        queries = build_queries(self.graph, ontology(), PREDICATES,
                                [("object", ERICH, CHARLES, 1.0), ("predicate", ERICH, moved, 1.0)], limit=5)
        by_kind = {q["kind"]: {**q, "query_id": qid} for q, qid in
                   zip(sorted(queries, key=lambda q: q["kind"]), (first, second))}
        return by_kind["wrong_object"], by_kind["wrong_predicate"], moved

    def test_confirm_blocks_replacement_from_another_query_in_any_order(self):
        old = {"relation": "contradiction", "source_url": URL, "quote": "Erich Pommer did not produce the film."}
        for ids in (("a", "b"), ("b", "a")):
            wrong, predicate, _ = self.same_observed_queries(*ids)
            evidence = [record(wrong, CHARLES, "Jamaica Inn was produced by Charles Laughton.", old_fact=old),
                        record(predicate, ERICH, "Jamaica Inn was produced by Erich Pommer.")]
            replacements, additions, audit = apply_evidence(
                self.graph, ontology(), [wrong, predicate], evidence, {}, {},
                semantic_approvals={approval_key(wrong["query_id"], old)})
            self.assertEqual((replacements, additions), ({}, {CHARLES: -1}), ids)
            self.assertIn("replacement_observed_confirmed", [row["reason"] for row in audit["abstained"]])

    def test_competing_replacements_across_queries_keep_graph_repair(self):
        old = {"relation": "contradiction", "source_url": URL, "quote": "Erich Pommer did not produce the film."}
        graph_only = {ERICH: {CHARLES: -1}}
        for ids in (("a", "b"), ("b", "a")):
            wrong, predicate, moved = self.same_observed_queries(*ids)
            evidence = [record(wrong, CHARLES, "Jamaica Inn was produced by Charles Laughton.", old_fact=old),
                        record(predicate, moved, "Jamaica Inn was directed by Erich Pommer.", old_fact=old)]
            approvals = {approval_key(q["query_id"], old) for q in (wrong, predicate)}
            replacements, additions, audit = apply_evidence(
                self.graph, ontology(), [wrong, predicate], evidence, graph_only, {},
                semantic_approvals=approvals)
            self.assertEqual((replacements, additions), (graph_only, {moved: -1}), ids)
            self.assertNotIn("replace", [row["action"] for row in audit["accepted"]])
            self.assertIn("replacement_conflicting_queries", [row["reason"] for row in audit["abstained"]])

if __name__ == "__main__":
    unittest.main()
