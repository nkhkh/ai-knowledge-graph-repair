"""Rebuild evidence.jsonl, verified.json and provenance.json from the archived researcher/verifier files here.

Approval is per exact record (query_id, candidate, source_url, quote), taken from the verifier audits, never from a
bare (url, quote) allowlist: the same passage can be approved for one claim and rejected for another.
Run: python data/benchmark/hybrid-v1-sources/build_evidence.py
"""
import hashlib
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent


def jsonl(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def key(record):
    return record["query_id"], tuple(record["candidate"]), record["source_url"], record["quote"]


def approved(side):
    raw, resolved = jsonl(HERE / f"raw-{side}.jsonl"), jsonl(HERE / f"resolved-{side}.jsonl")
    audit = json.loads((HERE / f"verified-audit-{side}.json").read_text(encoding="utf-8"))
    passages = {tuple(p) for p in json.loads((HERE / f"verified-{side}.json").read_text(encoding="utf-8"))["passages"]}
    ok_raw = set()
    for entry in audit["raw_records"]:
        if entry["decision"] not in ("accept", "accepted"):
            continue
        # Audit a cites raw lines by index (no quote); audit b repeats the full record.
        record = raw[entry["raw_line"]] if "raw_line" in entry else entry
        assert (record["query_id"], record["candidate"], record["source_url"]) == (
            entry["query_id"], entry["candidate"], entry["source_url"]), entry
        ok_raw.add(key(record))
    ok_resolved = set()
    for entry in audit["note_candidates"]:
        if entry["decision"] != "resolved":
            continue
        obj = entry.get("iri") or entry["candidate"][2]
        matches = [r for r in resolved if r["query_id"] == entry["query_id"] and r["candidate"][2] == obj
                   and ("quote" not in entry or (r["source_url"], r["quote"]) == (entry["source_url"], entry["quote"]))]
        assert len(matches) == 1, entry
        ok_resolved.add(key(matches[0]))
    kept = [r for r in raw if key(r) in ok_raw] + [r for r in resolved if key(r) in ok_resolved]
    assert len(kept) == len(ok_raw) + len(ok_resolved), side
    assert all((r["source_url"], r["quote"]) in passages for r in kept), "approved record cites unverified passage"
    assert all(len(r["candidate"]) == 3 for r in kept) and not any("old_fact" in r for r in kept)
    return raw, resolved, kept, passages, audit


def main():
    evidence, passages, sides = [], set(), {}
    for side in "ab":
        raw, resolved, kept, verified, audit = approved(side)
        evidence += kept
        passages |= verified
        notes = json.loads((HERE / f"notes-{side}.json").read_text(encoding="utf-8"))
        sides[side] = {"raw_records": len(raw), "resolved_records": len(resolved), "approved_records": len(kept),
                       "rejected_raw": [{"query_id": e["query_id"], "candidate": e["candidate"],
                                         "source_url": e["source_url"], "reason": e["reason"]}
                                        for e in audit["raw_records"] if e["decision"] not in ("accept", "accepted")],
                       "researcher_queries": len(notes["queries"]),
                       "researcher_status": {s: sum(q["status"] == s for q in notes["queries"])
                                             for s in sorted({q["status"] for q in notes["queries"]})},
                       "semantic_approvals": len(json.loads((HERE / f"verified-{side}.json").read_text())
                                                 .get("semantic_approvals", []))}
    assert len({key(r) for r in evidence}) == len(evidence), "duplicate approved record"
    with (HERE / "evidence.jsonl").open("w", encoding="utf-8") as stream:
        stream.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in evidence)
    (HERE / "verified.json").write_text(json.dumps(
        {"passages": sorted(map(list, passages)), "semantic_approvals": []}, indent=1, ensure_ascii=False) + "\n",
        encoding="utf-8")
    files = sorted(p.name for p in HERE.iterdir() if p.is_file() and p.name != "provenance.json")
    (HERE / "provenance.json").write_text(json.dumps({
        "rule": "evidence.jsonl = raw/resolved records whose exact (query_id, candidate, source_url, quote) the "
                "verifier audit approved; verified.json = union of verifier passages, semantic_approvals empty "
                "(no old_fact approved; no source alters an existing fact).",
        "evidence_records": len(evidence),
        "queries_with_evidence": len({r["query_id"] for r in evidence}),
        "verified_passages": len(passages), "sides": sides,
        "sha256": {name: hashlib.sha256((HERE / name).read_bytes()).hexdigest() for name in files}},
        indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in json.loads((HERE / "provenance.json").read_text()).items() if k != "sides"}
                     | {s: {k: v for k, v in d.items() if k != "rejected_raw"} for s, d in sides.items()}, indent=1))


if __name__ == "__main__":
    main()
