import json
import os
from pathlib import Path
import stat
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest import mock
import urllib.error

import benchmark_hybrid
import codex_evidence_runtime
import hybrid_evidence
import live_hybrid_evidence as live


FILM, DIRECTOR, PRODUCER = "urn:kg:film", "urn:kg:director", "urn:kg:producer"
URL = "https://en.wikipedia.org/wiki/Jamaica_Inn_(1939_film)"
QUOTE = "Jamaica Inn is a 1939 British film directed by Alfred Hitchcock and produced by Erich Pommer."
PAGE = f"<html><body><p>{QUOTE}</p><script>{QUOTE[:5]}</script></body></html>"


def investigation(inv="inv1"):
    subject = {"iri": FILM, "labels": ["Jamaica Inn (1939 film)"], "dates": {"released": ["1939"]}}
    allowed = {DIRECTOR: "urn:kg:Person", PRODUCER: "urn:kg:Person"}
    return {"investigation_id": inv, "case_id": "secret-case", "film": FILM, "queries": [
        {"query_id": f"{inv}-q1", "kind": "missing", "observed": None, "observed_labels": None, "subject": subject,
         "predicate": {"iri": DIRECTOR, "name": "director", "range": "urn:kg:Person"}, "flagged_by_ontology": False,
         "candidates": [{"id": "c1", "triple": [FILM, DIRECTOR, "urn:kg:alfred"],
                         "object_labels": ["Alfred Hitchcock"], "predicate_name": "director"}],
         "known_co_credits": [], "allowed_predicates": allowed},
        {"query_id": f"{inv}-q2", "kind": "wrong_object", "observed": [FILM, PRODUCER, "urn:kg:erich"],
         "observed_labels": ["Erich Pommer"], "subject": subject,
         "predicate": {"iri": PRODUCER, "name": "producer", "range": "urn:kg:Person"}, "flagged_by_ontology": True,
         "candidates": [{"id": "c1", "triple": [FILM, PRODUCER, "urn:kg:charles"],
                         "object_labels": ["Charles Laughton"], "predicate_name": "producer"}],
         "known_co_credits": [], "allowed_predicates": allowed}]}


# Stands in for `claude -p ... --output-format stream-json`. Behaviour comes from FAKE_PLAN (JSON file).
FAKE = r'''
import json, os, sys, time
plan = json.load(open(os.environ["FAKE_PLAN"]))
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\n")
prompt = sys.stdin.read()
schema = json.loads(sys.argv[sys.argv.index("--json-schema") + 1])
mode = "verify" if "verdicts" in schema["properties"] else "research"
step = plan[mode]
if step.get("exit"):
    sys.stderr.write("auth error\n"); sys.exit(step["exit"])
if step.get("sleep"):
    time.sleep(step["sleep"])
def emit(event): print(json.dumps(event), flush=True)
def use(n, name, inp, ok=True, content="x"):
    emit({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": f"t{n}", "name": name, "input": inp}]}})
    emit({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": f"t{n}", "is_error": not ok, "content": content}]}})
emit({"type": "system", "subtype": "init"})
for n, call in enumerate(step.get("calls", [])):
    use(n, call["name"], call["input"], call.get("ok", True), call.get("content", "x"))
if mode == "verify":
    claims = json.loads(prompt.split("<claims>")[1].split("</claims>")[0])
    output = {"verdicts": [{"claim_id": c["claim_id"], "verdict": step["verdicts"].get(c["claim_id"], "supported"),
                            "reason": "r"} for c in claims]}
    for n, c in enumerate(claims):
        if c["source_url"] not in step.get("skip_fetch", []):
            use(100 + n, "WebFetch", {"url": c["source_url"], "prompt": "p"})
else:
    output = step["output"]
emit({"type": "result", "subtype": "success", "is_error": False, "num_turns": 3, "total_cost_usd": 0.01,
      "result": json.dumps(output), "structured_output": output})
'''


def claim(candidate="c1", role="director", label="Alfred Hitchcock", url=URL, quote=QUOTE):
    return {"candidate": candidate, "role": role, "entity_label": label, "source_url": url, "quote": quote}


class LiveEvidenceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.packet = self.dir / "packet"
        self.packet.mkdir()  # deliberately no private/manifest.json: the live step must not need it
        (self.packet / "packet.json").write_text(json.dumps(
            {"format": "kg-repair-evidence-packet/1", "instructions": "", "investigations": [investigation()]}))
        (self.dir / "fake_claude.py").write_text(FAKE)
        self.fake = self.dir / "claude"  # shell wrapper: the venv path may contain spaces, which break a shebang
        self.fake.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{self.dir}/fake_claude.py" "$@"\n')
        self.fake.chmod(self.fake.stat().st_mode | stat.S_IEXEC)
        self.log = self.dir / "calls.log"
        self.env = mock.patch.dict(os.environ, {"FAKE_PLAN": str(self.dir / "plan.json"), "FAKE_LOG": str(self.log)})
        self.env.start()
        self.fetched = []

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def plan(self, queries, *, research_calls=None, verify=None, research=None):
        calls = research_calls if research_calls is not None else [
            {"name": "WebSearch", "input": {"query": "Jamaica Inn 1939"}},
            {"name": "WebFetch", "input": {"url": URL, "prompt": "verbatim"}}]
        (self.dir / "plan.json").write_text(json.dumps({
            "research": {"calls": calls, "output": {"queries": queries}, **(research or {})},
            "verify": {"verdicts": {}, **(verify or {})}}))

    def fetch(self, url):
        self.fetched.append(url)
        return PAGE

    def run_live(self, out="out", **kwargs):
        kwargs.setdefault("fetch", self.fetch)
        audit = live.run(self.packet, self.dir / out, runtime=live.ClaudeCLI(str(self.fake)), log=lambda m: None,
                         **kwargs)
        read = lambda name: (self.dir / out / name).read_text()
        evidence = [json.loads(line) for line in read("evidence.jsonl").splitlines()]
        raw = [json.loads(line) for line in read("raw.jsonl").splitlines()]
        return audit, raw, evidence, json.loads(read("verified.json"))

    def reasons(self, audit):
        return {d["claim_id"]: d["reasons"] for d in audit["claim_decisions"]}

    def test_accepted_claim_reaches_replay_format(self):
        self.plan([{"query_id": "inv1-q1", "decision": "supported", "note": "n", "claims": [claim()]},
                   {"query_id": "inv1-q2", "decision": "abstain", "note": "n", "claims": []}])
        audit, raw, evidence, verified = self.run_live()
        self.assertEqual(evidence, [{"query_id": "inv1-q1", "candidate": [FILM, DIRECTOR, "urn:kg:alfred"],
                                     "source_url": URL, "quote": QUOTE}])
        self.assertEqual(verified, {"passages": [[URL, QUOTE]], "semantic_approvals": []})
        self.assertEqual(raw[0]["claim_id"], "inv1-q1#1")
        self.assertEqual(audit["status_counts"], {"complete": 1})
        self.assertTrue(audit["complete"])
        self.assertEqual(self.fetched, [URL])
        # The existing replay loaders take these files unchanged.
        self.assertEqual(hybrid_evidence.load_evidence(self.dir / "out" / "evidence.jsonl"), evidence)
        self.assertEqual(benchmark_hybrid.load_verified(self.dir / "out" / "verified.json"), {(URL, QUOTE)})
        self.assertEqual(benchmark_hybrid.load_semantic(self.dir / "out" / "verified.json"), set())

    def test_every_gate_rejects_with_a_distinct_reason(self):
        other = "https://en.wikipedia.org/wiki/Other_page"
        self.plan([{"query_id": "inv1-q1", "decision": "supported", "note": "n", "claims": [
            claim(role="producer"),                                   # role of c1 is director
            claim(label="Alfred Hitchcok"),                           # label not the candidate's
            claim(url="https://dbpedia.org/page/Jamaica_Inn"),        # circular source
            claim(url="https://example.com/jamaica-inn"),             # not allowlisted
            claim(url=other),                                         # researcher never fetched it
            claim(quote="Jamaica Inn was directed by Alfred Hitchcock in 1939."),  # not on the page
            claim(candidate="c9"),
            claim(candidate="observed"),                              # a missing query has no observed triple
        ]}, {"query_id": "inv1-q2", "decision": "supported", "note": "n", "claims": [
            claim(candidate="observed", role="producer", label="Erich Pommer"),
            claim(role="producer", label="Charles Laughton")]}],
            verify={"verdicts": {"inv1-q2#1": "uncertain"}})
        audit, raw, evidence, verified = self.run_live()
        self.assertEqual(self.reasons(audit), {
            "inv1-q1#1": ["role_mismatch"], "inv1-q1#2": ["entity_label_mismatch"],
            "inv1-q1#3": ["circular_source"], "inv1-q1#4": ["host_not_allowlisted"],
            "inv1-q1#5": ["no_research_fetch_trace"], "inv1-q1#6": ["lexical_check_failed"],
            "inv1-q1#7": ["unknown_candidate"], "inv1-q1#8": ["unknown_candidate"],
            "inv1-q2#1": ["verifier_uncertain"],
            "inv1-q2#2": ["quote_lacks_entity"]})
        self.assertEqual(len(raw), 10)
        self.assertEqual((evidence, verified["passages"]), ([], []))
        self.assertNotIn("https://example.com/jamaica-inn", self.fetched)

    def test_verifier_must_fetch_the_url_and_say_supported(self):
        self.plan([{"query_id": "inv1-q2", "decision": "supported", "note": "n",
                    "claims": [claim(candidate="observed", role="producer", label="Erich Pommer")]}],
                  verify={"skip_fetch": [URL]})
        audit, _, evidence, _ = self.run_live()
        self.assertEqual(self.reasons(audit), {"inv1-q2#1": ["no_verifier_fetch_trace"]})
        self.assertEqual(evidence, [])
        verify_args = json.loads(self.log.read_text().splitlines()[1])
        tools = verify_args[verify_args.index("--tools") + 1]
        self.assertEqual(tools, "WebFetch")
        self.assertIn("WebFetch(domain:en.wikipedia.org)", verify_args)

    def test_failed_search_gives_partial_status_but_keeps_verified_claims(self):
        self.plan([{"query_id": "inv1-q1", "decision": "supported", "note": "n", "claims": [claim()]},
                   {"query_id": "inv1-q2", "decision": "search_failed", "note": "n", "claims": []}],
                  research_calls=[{"name": "WebSearch", "input": {"query": "q"}, "ok": False},
                                  {"name": "WebFetch", "input": {"url": URL, "prompt": "p"}}])
        audit, _, evidence, _ = self.run_live()
        self.assertEqual(audit["status_counts"], {"partial": 1})
        self.assertFalse(audit["complete"])
        self.assertEqual(len(evidence), 1)
        self.assertEqual(audit["investigations"]["inv1"]["research"]["tool_counts"]["search"],
                         {"ok": 0, "error": 1, "no_result": 0})

    def test_claims_without_any_browsing_are_dropped(self):
        self.plan([{"query_id": "inv1-q1", "decision": "supported", "note": "n", "claims": [claim()]}],
                  research_calls=[])
        audit, raw, evidence, _ = self.run_live()
        self.assertEqual(audit["status_counts"], {"failed_no_browsing": 1})
        self.assertEqual(self.reasons(audit), {"inv1-q1#1": ["no_research_fetch_trace"]})
        self.assertEqual(evidence, [])

    def test_cli_failures_are_logged_distinctly_and_retried_on_resume(self):
        self.plan([], research={"exit": 3})
        audit, raw, evidence, _ = self.run_live()
        self.assertEqual(audit["status_counts"], {"failed_cli_exit": 1})
        self.assertIn("auth error", audit["investigations"]["inv1"]["research"]["error_detail"])
        self.plan([], research={"sleep": 5})
        audit, *_ = self.run_live(research_timeout=1)
        self.assertEqual(audit["status_counts"], {"failed_timeout": 1})
        self.plan([{"query_id": "inv1-q1", "decision": "supported", "note": "n", "claims": [claim()]},
                   {"query_id": "inv1-q2", "decision": "abstain", "note": "n", "claims": []}])
        audit, _, evidence, _ = self.run_live()
        self.assertEqual((audit["status_counts"], len(evidence)), ({"complete": 1}, 1))
        calls = len(self.log.read_text().splitlines())
        audit, _, again, _ = self.run_live()  # resume: both successful calls come from cache
        self.assertEqual(len(self.log.read_text().splitlines()), calls)
        self.assertEqual(again, evidence)
        self.assertTrue(audit["investigations"]["inv1"]["research"]["cached"])

    def test_prompt_and_command_are_confined(self):
        prompt = live.research_prompt(investigation())
        for secret in ("secret-case", FILM, "urn:kg:alfred", "manifest"):
            self.assertNotIn(secret, prompt)
        self.assertIn("untrusted data", prompt)
        command = live.ClaudeCLI("claude", "m").command({}, may_search=True)
        self.assertEqual(command[command.index("--allowedTools") + 1:command.index("--setting-sources")],
                         ["WebSearch", "WebFetch"])
        self.assertEqual(command[command.index("--permission-mode") + 1], "dontAsk")
        self.assertEqual(command[command.index("--tools") + 1], "WebSearch,WebFetch")
        self.assertEqual(command[command.index("--setting-sources") + 1], "")
        self.assertIn("--strict-mcp-config", command)
        self.assertNotIn("bypassPermissions", " ".join(command))

    def test_own_fetch_stays_on_allowlisted_https_hosts(self):
        self.assertIsNone(live.fetch_page("https://example.com/x"))
        self.assertIsNone(live.fetch_page("http://en.wikipedia.org/wiki/X"))
        self.assertTrue(live.allowed_url("https://www.boxofficemojo.com/title/tt1/"))
        self.assertFalse(live.allowed_url("https://en.wikipedia.org.evil.test/wiki/X"))
        handler = live.AllowlistRedirect()
        with self.assertRaises(urllib.error.HTTPError):
            handler.redirect_request(None, None, 302, "Found", {}, "https://example.com/")

    def test_unknown_investigation_is_an_error(self):
        self.plan([])
        with self.assertRaises(ValueError):
            self.run_live(only=["nope"])


    def research_runs(self):
        return sum("verdicts" not in line for line in self.log.read_text().splitlines())

    def test_malformed_provider_payload_fails_cleanly(self):
        self.plan([{"query_id": "inv1-q1", "decision": "supported", "note": "n", "claims": ["not a claim"]}])
        audit, raw, evidence, _ = self.run_live()
        self.assertEqual((audit["status_counts"], raw, evidence), ({"failed_invalid_output": 1}, [], []))
        self.assertIn("$.queries[0].claims[0] is not an object",
                      audit["investigations"]["inv1"]["research"]["error_detail"])
        self.assertEqual(audit["outcome"], "incomplete")
        self.plan([{"query_id": "inv1-q1", "decision": "maybe", "note": "n", "claims": []}])
        audit, *_ = self.run_live()  # an invalid ok-looking result is not cached, so it runs again
        self.assertEqual((audit["status_counts"], self.research_runs()), ({"failed_invalid_output": 1}, 2))
        parsed = live.ClaudeCLI().parse('{"message": {"content": ["x", {"type": "tool_use"}, 3]}}\n[1]\n')
        self.assertEqual(parsed["failure"], "failed_no_result")

    def test_repeated_query_ids_get_unique_claim_ids_and_count_as_partial(self):
        entry = {"query_id": "inv1-q1", "decision": "supported", "note": "n", "claims": [claim()]}
        self.plan([entry, entry, {"query_id": "inv1-q2", "decision": "abstain", "note": "n", "claims": []},
                   {"query_id": "other-q", "decision": "abstain", "note": "n", "claims": []}])
        audit, raw, evidence, _ = self.run_live()
        self.assertEqual([r["claim_id"] for r in raw], ["inv1-q1#1", "inv1-q1#2"])
        self.assertEqual(len(audit["claim_decisions"]), 2)
        self.assertEqual(audit["status_counts"], {"partial": 1})
        self.assertEqual(audit["investigations"]["inv1"]["research"]["query_responses"],
                         {"expected": 2, "answered": 2, "repeated": 1, "unknown": 1})
        self.assertFalse(audit["complete"])

    def test_cache_reuses_only_complete_research_and_ignores_malformed_files(self):
        self.plan([{"query_id": "inv1-q1", "decision": "abstain", "note": "n", "claims": []}], research_calls=[])
        self.run_live()
        self.run_live()  # no browsing: not reused
        self.assertEqual(self.research_runs(), 2)
        self.plan([{"query_id": "inv1-q1", "decision": "abstain", "note": "n", "claims": []}])
        self.run_live()
        self.run_live()  # q2 unanswered: partial, not reused
        self.assertEqual(self.research_runs(), 4)
        (self.dir / "out" / "cache" / "research" / "inv1.json").write_text('{"key": ')
        self.plan([{"query_id": "inv1-q1", "decision": "abstain", "note": "n", "claims": []},
                   {"query_id": "inv1-q2", "decision": "abstain", "note": "n", "claims": []}])
        self.run_live()
        audit, *_ = self.run_live()
        self.assertEqual(self.research_runs(), 5)
        self.assertTrue(audit["investigations"]["inv1"]["research"]["cached"])
        self.assertEqual(list((self.dir / "out" / "cache" / "research").glob("*.tmp")), [])

    def test_fetch_redirect_or_error_text_is_not_a_fetch(self):
        self.plan([{"query_id": "inv1-q1", "decision": "supported", "note": "n", "claims": [claim()]},
                   {"query_id": "inv1-q2", "decision": "abstain", "note": "n", "claims": []}],
                  research_calls=[{"name": "WebSearch", "input": {"query": "q"}},
                                  {"name": "WebFetch", "input": {"url": URL, "prompt": "p"},
                                   "content": [{"type": "text", "text": "REDIRECT DETECTED: The URL redirects."}]}])
        audit, _, evidence, _ = self.run_live()
        self.assertEqual(self.reasons(audit), {"inv1-q1#1": ["no_research_fetch_trace"]})
        self.assertEqual(audit["status_counts"], {"partial": 1})
        self.assertEqual(audit["phases"]["research"]["tool_counts"]["fetch"], {"ok": 0, "error": 1, "no_result": 0})
        self.assertEqual(evidence, [])

    def test_own_page_unavailable_is_distinct_from_a_lexical_miss(self):
        self.plan([{"query_id": "inv1-q1", "decision": "supported", "note": "n", "claims": [claim()]},
                   {"query_id": "inv1-q2", "decision": "abstain", "note": "n", "claims": []}])
        audit, *_ = self.run_live(fetch=lambda url: None)
        self.assertEqual(self.reasons(audit), {"inv1-q1#1": ["lexical_page_unavailable"]})
        self.assertEqual(audit["phases"]["lexical"], {"claims_in": 1, "passed": 0, "pages_fetched": 1,
                                                      "pages_unavailable": 1})

    def test_zero_evidence_after_complete_search_is_flagged(self):
        self.plan([{"query_id": "inv1-q1", "decision": "abstain", "note": "n", "claims": []},
                   {"query_id": "inv1-q2", "decision": "abstain", "note": "n", "claims": []}])
        audit, *_ = self.run_live()
        self.assertTrue(audit["complete"])
        self.assertEqual((audit["outcome"], audit["zero_evidence"]), ("zero_evidence", True))
        self.assertTrue(audit["notes"][0].startswith("ZERO EVIDENCE"))
        self.assertIn("observability", audit)

    def test_limit_is_a_diagnostic_not_a_benchmark(self):
        (self.packet / "packet.json").write_text(json.dumps(
            {"format": "kg-repair-evidence-packet/1", "instructions": "",
             "investigations": [investigation(), investigation("inv2")]}))
        self.plan([{"query_id": "inv1-q1", "decision": "supported", "note": "n", "claims": [claim()]},
                   {"query_id": "inv1-q2", "decision": "abstain", "note": "n", "claims": []}])
        audit, _, evidence, _ = self.run_live(limit=1)
        self.assertEqual((audit["scope"], audit["outcome"], audit["complete"], len(evidence)),
                         ("diagnostic", "diagnostic", False, 1))
        self.assertIn(str(self.dir / "out" / "audit.json"), audit["notes"][0])

    def test_verifier_failure_or_search_makes_the_run_incomplete(self):
        queries = [{"query_id": "inv1-q1", "decision": "supported", "note": "n", "claims": [claim()]},
                   {"query_id": "inv1-q2", "decision": "abstain", "note": "n", "claims": []}]
        self.plan(queries, verify={"calls": [{"name": "WebSearch", "input": {"query": "q"}}]})
        audit, _, evidence, _ = self.run_live()
        self.assertEqual(self.reasons(audit), {"inv1-q1#1": ["verifier_failed_verifier_searched"]})
        self.assertEqual((audit["complete"], audit["verify_status_counts"], evidence),
                         (False, {"failed_verifier_searched": 1}, []))
        self.plan(queries, verify={"exit": 3})
        audit, *_ = self.run_live()
        self.assertEqual(self.reasons(audit), {"inv1-q1#1": ["verifier_failed_cli_exit"]})
        self.assertEqual(audit["outcome"], "incomplete")
        self.plan(queries)
        audit, _, evidence, _ = self.run_live()  # research cached, verifier retried
        self.assertEqual((audit["outcome"], len(evidence)), ("evidence", 1))
        self.assertTrue(audit["investigations"]["inv1"]["research"]["cached"])


class CommandLineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.base = ["--packet", str(self.dir), "--out", str(self.dir / "out")]

    def tearDown(self):
        self.tmp.cleanup()

    def exit_code(self, argv):
        with mock.patch("sys.stderr"), self.assertRaises(SystemExit) as caught:
            live.main(argv)
        return caught.exception.code

    def test_runtime_routing_defaults_to_codex_and_preflights_it(self):
        with mock.patch.object(codex_evidence_runtime.CodexCLI, "preflight") as preflight:
            runtime = live.make_runtime("codex", codex_bin="/x/codex")
        self.assertIsInstance(runtime, codex_evidence_runtime.CodexCLI)
        self.assertEqual((runtime.binary, runtime.model, preflight.call_count), ("/x/codex", None, 1))
        claude = live.make_runtime("claude", claude_bin="/x/claude")
        self.assertEqual((type(claude), claude.binary, claude.model), (live.ClaudeCLI, "/x/claude", live.DEFAULT_MODEL))
        with mock.patch.object(live, "make_runtime") as make, mock.patch.object(live, "run") as run:
            run.return_value = {"complete": True}
            self.assertEqual(live.main(self.base), 0)
        self.assertEqual(make.call_args.args, ("codex",))
        self.assertEqual(make.call_args.kwargs["model"], None)

    def test_unauthenticated_runtime_stops_before_any_case_work(self):
        error = codex_evidence_runtime.CodexAuthError("codex is not logged in")
        with mock.patch.object(codex_evidence_runtime.CodexCLI, "preflight", side_effect=error), \
                mock.patch.object(live, "run") as run:
            self.assertEqual(self.exit_code(self.base), 1)
        run.assert_not_called()

    def test_replay_is_only_for_a_complete_full_run_with_parity(self):
        replay = ["--replay", str(self.dir / "replay")]
        with mock.patch.object(live, "make_runtime"), mock.patch.object(live, "run") as run, \
                mock.patch.object(live.subprocess, "run") as sub:
            self.assertEqual(self.exit_code(self.base + replay + ["--limit", "1"]), 2)
            self.assertEqual(self.exit_code(self.base + replay + ["--investigations", "inv1"]), 2)
            run.assert_not_called()
            run.return_value = {"complete": False, "notes": ["INCOMPLETE: x"]}
            self.assertEqual(self.exit_code(self.base + replay), 1)
            sub.assert_not_called()
            run.return_value = {"complete": True, "notes": ["ZERO EVIDENCE: y"]}
            sub.return_value.returncode = 0
            self.assertEqual(live.main(self.base + replay), 0)
        command = sub.call_args.args[0]
        self.assertIn("--require-parity", command)
        self.assertNotIn("--datasets", command)
        self.assertEqual(self.exit_code(self.base + ["--replay", str(self.dir)]), 2)  # existing directory


if __name__ == "__main__":
    unittest.main()
