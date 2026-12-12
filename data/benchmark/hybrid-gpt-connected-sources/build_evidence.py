"""Rebuild evidence.jsonl, verified.json and provenance.json from the archived GPT researcher / Claude reviewer files.

Researcher: GPT-6.2 Sol via T3 subscription, manual orchestrated research phases (not the headless engine).
Approval is per exact record (query_id, triple, source_url, quote) from the reviewer audits, never a bare
(url, quote) allowlist. Every approved record must cite a verified passage and a frozen-packet query whose
subject (and, for wrong_object, predicate) it keeps.
Run: python data/benchmark/hybrid-gpt-connected-sources/build_evidence.py
"""
import hashlib
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
PACKET = HERE.parent / "hybrid-v1-packet" / "packet.json"
RESOLVED_KEY = {"a": "resolved_records", "b": "resolutions"}
EXPECTED = {"a": (17, 7), "b": (15, 5)}


def jsonl(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def key(query_id, triple, url, quote):
    return query_id, tuple(triple), url, quote


def rkey(record):
    return key(record["query_id"], record["candidate"], record["source_url"], record["quote"])


def akey(entry):
    return key(entry["query_id"], entry.get("triple") or entry["candidate"], entry["source_url"], entry["quote"])


def approved(side, queries):
    raw, resolved = jsonl(HERE / f"raw-{side}.jsonl"), jsonl(HERE / f"resolved-{side}.jsonl")
    audit = json.loads((HERE / f"verified-audit-{side}.json").read_text(encoding="utf-8"))
    verified = json.loads((HERE / f"verified-{side}.json").read_text(encoding="utf-8"))
    passages = {tuple(p) for p in verified["passages"]}
    assert verified["semantic_approvals"] == [], side
    ok_raw, ok_res = {akey(e) for e in audit["accepted"]}, {akey(e) for e in audit[RESOLVED_KEY[side]]}
    rejected = {akey(e) for e in audit["rejected"]}
    assert len(ok_raw) == len(audit["accepted"]) and not ok_raw & rejected, side
    assert {rkey(r) for r in raw} == ok_raw | rejected, f"{side}: audit does not cover raw exactly"
    assert ok_res == {rkey(r) for r in resolved}, f"{side}: resolved file and audit differ"
    kept = [r for r in raw if rkey(r) in ok_raw] + resolved
    assert (len(kept) - len(resolved), len(resolved)) == EXPECTED[side], (side, len(kept))
    for r in kept:
        assert (r["source_url"], r["quote"]) in passages, f"unverified passage: {r['query_id']}"
        assert len(r["candidate"]) == 3 and "old_fact" not in r, r["query_id"]
        q = queries[r["query_id"]]  # KeyError = query id not in the frozen packet
        assert r["candidate"][0] == q["subject"]["iri"], f"subject outside query: {r['query_id']}"
        if q["kind"] in ("wrong_object", "missing"):
            assert r["candidate"][1] == q["predicate"]["iri"], f"predicate outside query: {r['query_id']}"
    return raw, resolved, kept, passages, audit


def main():
    packet = json.loads(PACKET.read_text(encoding="utf-8"))
    queries = {q["query_id"]: q for inv in packet["investigations"] for q in inv["queries"]}
    evidence, passages, sides = [], set(), {}
    for side in "ab":
        raw, resolved, kept, verified, audit = approved(side, queries)
        evidence += kept
        passages |= verified
        sides[side] = {"raw_records": len(raw), "approved_raw": len(kept) - len(resolved),
                       "resolved_records": len(resolved), "approved_records": len(kept),
                       "rejected_raw": [{"query_id": e["query_id"], "candidate": e["triple"],
                                         "source_url": e["source_url"], "reason": e["reason"]}
                                        for e in audit["rejected"]]}
    keys = [rkey(r) for r in evidence]
    duplicates = len(keys) - len(set(keys))
    assert len(evidence) == 44 and duplicates == 0, (len(evidence), duplicates)
    with (HERE / "evidence.jsonl").open("w", encoding="utf-8") as stream:
        stream.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in evidence)
    (HERE / "verified.json").write_text(json.dumps(
        {"passages": sorted(map(list, passages)), "semantic_approvals": []}, indent=1, ensure_ascii=False) + "\n",
        encoding="utf-8")
    files = sorted(p.name for p in HERE.iterdir() if p.is_file() and p.name != "provenance.json")
    (HERE / "provenance.json").write_text(json.dumps({
        "researcher": "GPT-6.2 Sol (T3 subscription), manual agent research phases via orchestrator; not the "
                      "headless direct automated engine. 37 raw claims over 80 packet queries.",
        "reviewer": "independent Claude research-reviewer agents (re-fetched every cited URL, per-claim audit).",
        "rule": "evidence.jsonl = raw records whose exact (query_id, triple, source_url, quote) the reviewer audit "
                "accepted, plus reviewer-resolved records; each cites a verified passage and a frozen-packet query "
                "with the same subject. verified.json = union of reviewer passages; semantic_approvals empty "
                "(no old_fact approved).",
        "packet_sha256": hashlib.sha256(PACKET.read_bytes()).hexdigest(),
        "evidence_records": len(evidence), "duplicates_removed": duplicates,
        "queries_with_evidence": len({r["query_id"] for r in evidence}),
        "verified_passages": len(passages), "sides": sides,
        "sha256": {name: hashlib.sha256((HERE / name).read_bytes()).hexdigest() for name in files}},
        indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in json.loads((HERE / "provenance.json").read_text()).items()
                      if k not in ("sides", "sha256")}
                     | {s: {k: v for k, v in d.items() if k != "rejected_raw"} for s, d in sides.items()}, indent=1))


if __name__ == "__main__":
    main()
