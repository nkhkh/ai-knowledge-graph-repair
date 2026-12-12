# Hybrid graph and evidence repair: methodology

This guide explains how graph-derived suggestions and externally researched evidence feed one repair pipeline on the movie graph, how the benchmark keeps researchers blind to the damage, and how to replay the run. It extends the [TransE benchmark](transe-repair.md) and reuses its damage, split, grader and CSP solver. See the [CSP design](design.md) for the solver itself.

To research the saved packet with GPT in one command, using your existing ChatGPT sign-in and no API key, go to [section 10](#10-gpt-researched-variants).

## 1. The pipeline

One damaged graph per case feeds three arms. Every arm hands signed-cost proposals to the same `csp` solver in `predicted_repairs.py` and is graded against the same reference. ([benchmark_hybrid.py](../benchmark_hybrid.py), [predicted_repairs.py](../predicted_repairs.py))

| Arm | Proposals | Thresholds |
|---|---|---|
| `graph_baseline` | Co-occurrence ranking from `benchmark_transe.py` | Calibrated on calibration seeds, matches the saved TransE run |
| `improved_graph` | `hybrid_suggestions.analyze` | One threshold per action, calibrated on calibration seeds |
| `improved_evidence` | `improved_graph` proposals, then `hybrid_evidence.apply_evidence` on the researched packet | Same as `improved_graph` |

([benchmark_hybrid.py](../benchmark_hybrid.py), [hybrid_suggestions.py](../hybrid_suggestions.py), [hybrid_evidence.py](../hybrid_evidence.py))

The work runs in two phases with an external step between them.

1. **`prepare`** builds a blind packet of queries from the damaged graphs. It calls no API and fetches no page.
2. **Research** happens outside the repository. A human or an LLM with public web access reads `packet.json` and writes JSONL records. `live_hybrid_evidence.py` automates this step with a logged-in model CLI ([section 10](#10-gpt-researched-variants)).
3. **`replay`** replays the records deterministically, reruns the three arms and writes the grades.

The benchmark never fetches a page. Passage verification and semantic approval arrive as files from outside the benchmark. ([benchmark_hybrid.py](../benchmark_hybrid.py), [hybrid_evidence.py](../hybrid_evidence.py))

## 2. Scope: datasets, splits and error kinds

- **Datasets.** The whole benchmark runs on both `film_100` and `film_1k`, each calibrated and replayed on its own. ([benchmark_hybrid.py](../benchmark_hybrid.py))
- **Cases.** Each dataset has one edit-free control, four calibration seeds (0–3) on 40% of the films, and six held-out seeds (4–9) on the other 60%. These are the defaults of `benchmark_transe.py`, and the replay refuses settings that differ from the packet's. ([transe-repair.md](transe-repair.md#4-paired-seed-protocol), [benchmark_hybrid.py](../benchmark_hybrid.py))
- **Error kinds.** Each case injects `missing` (a credit removed), `wrong_object` (the object swapped for another of the same role) and `wrong_predicate` (the role swapped), with 5 edits per kind on `film_100` and 20 on `film_1k`. ([transe-repair.md](transe-repair.md#4-paired-seed-protocol))
- **Edit sampling.** Edits come from credits whose object also appears on another film, so the results describe that subset. ([transe-repair.md](transe-repair.md#4-paired-seed-protocol))
- **Packet allocation.** `prepare` picks 3 films per kind and dataset from the held-out cases, rotating round-robin across cases, plus 1 control film per dataset. The picks use only graph proposals, flagged ones first, then by score, so no gold edit influences them. A kind with too few held-out films falls back to the control case, which measures collateral damage. The kind label of a film is the kind of its graph proposals, so a film chosen for `wrong_object` may carry a different gold edit. The prepared packet holds 20 investigations and 80 queries. ([benchmark_hybrid.py](../benchmark_hybrid.py), [packet.json](../data/benchmark/hybrid-v1-packet/packet.json))
- **Query mix in the packet.** 37 `wrong_object`, 32 `missing` and 11 `wrong_predicate` queries. 24 are flagged by an ontology conflict. 76 list one candidate and 4 list none. Each investigation holds at most 4 queries. ([packet.json](../data/benchmark/hybrid-v1-packet/packet.json))

## 3. Graph suggestions and costs

`hybrid_suggestions.py` reads only the damaged graph and the ontology. It keeps three steps apart: detection signals, bounded type-legal candidate lists, and frozen per-action thresholds that become signed costs. ([hybrid_suggestions.py](../hybrid_suggestions.py))

**Score inputs.** Every score excludes the triple's own credit.

- **Candidate support** is `log1p(co-credit weight) + log(role share) + 0.25 * log1p(other films crediting the object)`. Co-credit weight sums the object's credits on films that share an entity with this film. Role share is the smoothed fraction of the object's other credits that use this predicate. ([hybrid_suggestions.py](../hybrid_suggestions.py))
- **Evidence against an observed triple** adds 3.0 when the graph's other types contradict its domain or range, subtracts the observed object's standardized support among the slot's candidates (`wrong_object`), or uses the object's low role share and a log-likelihood drop in the film's role degree (`wrong_predicate`). ([hybrid_suggestions.py](../hybrid_suggestions.py))
- **Missing slots** score the best candidate's standardized support plus a degree-profile suspicion that never acts alone. ([hybrid_suggestions.py](../hybrid_suggestions.py))
- **Replacement needs both sides.** A well-supported new fact without evidence against the observed one can only become an addition, so legitimate co-credits survive. A tie between the best two candidates abstains, and each film keeps its top 2 proposals per kind. ([hybrid_suggestions.py](../hybrid_suggestions.py))

**Role thresholds.** `calibrate_proposals` fits one score cut per action, keyed by kind, ontology-flagged status and source. The cut maximizes correct minus false proposals at dev precision of at least 0.5 and never splits tied scores. An action with fewer than 3 correct dev proposals or no qualifying cut abstains. ([hybrid_suggestions.py](../hybrid_suggestions.py), [benchmark_transe.py](../benchmark_transe.py))

**Calibration on held-out, with no oracle.** Thresholds come from calibration seeds only and are frozen before any held-out proposal is scored. Held-out grading reads the reference after the repairs exist. The replay recomputes the thresholds and fails if they differ from the packet's prepare run. ([benchmark_hybrid.py](../benchmark_hybrid.py))

The prepared packet's thresholds enable only the two predicate-swap actions on both datasets. Graph evidence alone proposes nothing for `missing` and `wrong_object` slots, so the evidence arm is the only route to those repairs. The values are `wrong_predicate` 3.92 and flagged 2.60 on `film_100`, and 6.84 and 4.67 on `film_1k`. ([manifest.json](../data/benchmark/hybrid-v1-packet/private/manifest.json))

**Costs.** Keeping a triple and leaving a slot absent cost 0. Deleting costs +2. An accepted proposal costs `-min(delete_cost - 1, 1 + margin tier)` with one tier per score unit over the threshold. The default `delete_cost` of 2 caps every reward at -1, so the actual default cost is a flat -1 and no accepted edit can pay for deleting another triple. Each observed triple takes one replacement, and each output triple is claimed once. Evidence uses the same `EVIDENCE_COST` of -1. ([hybrid_suggestions.py](../hybrid_suggestions.py), [hybrid_evidence.py](../hybrid_evidence.py))

## 4. Evidence phase

**Phase 1, query packets.** `build_queries` turns proposals and existing ontology conflicts into JSON packets. Each packet holds the observed triple and labels, the subject's labels and dates, up to 5 candidates with labels, up to 8 known co-credits in the same role, and the allowed predicates with their ranges. Ontology-flagged queries come first. ([hybrid_evidence.py](../hybrid_evidence.py))

**Researcher records.** One JSON object per line with `query_id`, `candidate`, `source_url`, `quote` (12–600 characters), optional `labels.object` and optional `old_fact` with a `relation` of `contradiction` or `complete_listing`. Other fields, such as a confidence, are logged as ignored. A researcher writes nothing for a query it cannot support. ([benchmark_hybrid.py](../benchmark_hybrid.py), [hybrid_evidence.py](../hybrid_evidence.py))

**Phase 2, local checks.** A record counts only when all of these pass. The rest is audited with a reason.

| Check | Rejection reason (examples) |
|---|---|
| Source is https, has a real host, is no IP address and carries no credentials | `invalid_source_url` |
| Host is not `dbpedia.org` or `kg.org` | `circular_source` |
| Candidate is in the query's scope, ontology-typed and not conflicting with the graph | `candidate_outside_query`, `object_type_mismatch`, `candidate_violates_ontology` |
| Object is a known entity, with an exact unambiguous label when it is not a listed candidate | `new_entity_without_label`, `label_mismatch`, `ambiguous_label` |
| Quote names the object, names the film without a conflicting year, and carries a role cue word | `quote_lacks_entity`, `quote_lacks_subject`, `quote_lacks_role` |
| Quote carries no negation | `quote_negated` |

([hybrid_evidence.py](../hybrid_evidence.py), [test_hybrid_evidence.py](../test_hybrid_evidence.py))

These checks are lexical and structural. They show a quote and a triple line up. They do not show the quote means what the triple says.

**Incomplete co-credits.** Films often have several credits in one role, and a source that names one new person says nothing about the existing one.

- A supported candidate becomes an addition and the observed credit stays. ([hybrid_evidence.py](../hybrid_evidence.py), [test_hybrid_evidence.py](../test_hybrid_evidence.py))
- An observed credit is replaced only with approved old-fact evidence or when the ontology rejects it on its own against an uncontested asserted type. Being one side of an inferred type clash between two credits is not enough. ([hybrid_evidence.py](../hybrid_evidence.py))
- A `contradiction` quote must name the observed object and carry a negation. A `complete_listing` quote must carry the role cue, name the candidate, omit the observed object and contain no partial-list cue such as "include", "among", "such as" or "etc". ([hybrid_evidence.py](../hybrid_evidence.py))
- Verified support for the observed triple blocks any replacement of it. Several supported candidates for one slot make the query abstain. ([hybrid_evidence.py](../hybrid_evidence.py), [test_hybrid_evidence.py](../test_hybrid_evidence.py))

**Page verification and semantic approval.** These are two separate gates supplied in one `verified.json`.

- **Page verification** (`passages`) lists the `(source_url, quote)` pairs whose quote tokens occur in the fetched page text. It confirms the passage exists. `verify_passages` computes it from a caller-supplied `fetch` function. `--evidence` requires `--verified`, so a researcher's own records never apply unverified. ([hybrid_evidence.py](../hybrid_evidence.py), [benchmark_hybrid.py](../benchmark_hybrid.py))
- **Semantic approval** (`semantic_approvals`) lists `[query_id, relation, source_url, quote]` claims that a reviewer other than the researcher judged to contradict the observed fact or to list the role completely. Each approval is bound to one query. Without approvals, old-fact evidence never removes a credit. ([hybrid_evidence.py](../hybrid_evidence.py), [test_benchmark_hybrid.py](../test_benchmark_hybrid.py))

The code checks the file format and the exact claim key. It cannot check that the approver was independent, so the reviewer's independence is a protocol requirement.

## 5. Blind packet

- **Opaque ids.** Case ids, investigation ids and query ids are salted hashes. Dataset, case, split, seed, group and original query ids live in `private/manifest.json`. The packet holds only damaged-graph content and a tested absence of `calibration`, `seed-`, `film_100`, `split` and `control`. ([benchmark_hybrid.py](../benchmark_hybrid.py), [test_benchmark_hybrid.py](../test_benchmark_hybrid.py))
- **Researchers receive `packet.json` only.** They get no manifest and no evaluator output. The replay checks the packet's hash against the manifest and rebuilds each investigation's queries from the damaged graph, so a changed packet fails. ([benchmark_hybrid.py](../benchmark_hybrid.py))
- **One film per investigation.** The instructions tell the researcher to research each film separately and to carry nothing between investigations. ([packet.json](../data/benchmark/hybrid-v1-packet/packet.json))
- **Routing.** A record naming no packet query is never applied. A file where no record matches the packet fails. ([benchmark_hybrid.py](../benchmark_hybrid.py), [test_benchmark_hybrid.py](../test_benchmark_hybrid.py))
- **A new `prepare` changes the packet.** The salt is random, so rerunning `prepare` yields a different opaque packet. Replays use the saved packet. ([benchmark_hybrid.py](../benchmark_hybrid.py))

## 6. Metric scope ladder

The audit table has one row per gold edit and each flag widens or narrows what a number describes. The ladder runs from broad to narrow.

| Flag | A gold edit counts when |
|---|---|
| `investigated` | Its film was sent for research. Applies to every arm. |
| `queried_slot` | A packet query exists for its exact slot and kind. A `missing` slot is (film, predicate). The other kinds are the kind plus the injected triple. A film has at most 4 queries. |
| `in_packet_candidates` | The original is one of the candidates listed in that same-slot query. |
| `in_candidates` | The original is in the arm's graph shortlist for the slot. The evidence arm adds accepted verified add or replace candidates from the same-slot query. |
| `in_verified_evidence` | Evidence arm only. An accepted add or replace from the same-slot query equals the original. A confirmation of the observed triple is recorded as `evidence_confirmed_observed` and earns no recall. |
| `original_present` | The original is in the repaired graph, even if the injected triple stayed. |
| `recovered` | The original is present and the injected triple is gone. |

([benchmark_hybrid.py](../benchmark_hybrid.py), [test_benchmark_hybrid.py](../test_benchmark_hybrid.py))

Evidence for another kind, another slot or another film earns nothing. The graph arms see the same investigated flags and never receive evidence credit. `summary.csv` reports each rate overall, restricted to investigated edits (`investigated_` prefix) and per kind. Rates over all gold edits describe the whole held-out domain. Rates over investigated edits describe the 20 researched films only. ([benchmark_hybrid.py](../benchmark_hybrid.py))

Case-level columns count recovered edits, additions that are in or absent from the reference, removed corrupt triples, intact reference facts lost, remaining violations and a `clean` flag for control cases. ([benchmark_hybrid.py](../benchmark_hybrid.py))

## 7. Provenance, the closed reference and synthetic damage

- **Shared provenance.** The movie graph was built from DBpedia and Wikidata. A Wikipedia or Wikidata quote that agrees with the graph repeats the source of the graph. Those hosts are allowed and flagged `shared_provenance_with_dbpedia`, and `dbpedia.org` and `kg.org` are rejected. `provenance.json` counts accepted sources and accepted entries that rest only on these hosts. ([hybrid_evidence.py](../hybrid_evidence.py), [benchmark_hybrid.py](../benchmark_hybrid.py))
- **Sources are primarily Wikipedia.** In the current `evidence.jsonl`, 47 of 50 records cite `en.wikipedia.org` and 3 cite Box Office Mojo, so agreement between the evidence arm and the reference measures how well the pipeline retrieves and binds Wikipedia text. It gives weaker proof of truth than an independent source would. Box Office Mojo has limited coverage here, mainly distributors, so non-Wikipedia confirmation is rare. ([hybrid_evidence.py](../hybrid_evidence.py), [provenance.json](../data/benchmark/hybrid-v1-sources/provenance.json))
- **Closed reference.** Grading compares against the curated reference. An added triple the reference lacks is reference-absent. Whether it is true in the world is unknown, and a verified true credit that the reference omits counts against the arm. ([transe-repair.md](transe-repair.md#what-counts-as-ground-truth))
- **Hidden synthetic damage.** Researchers cannot see which triples were injected. An injected `wrong_object` triple can be a real credit the reference omits, and a source may confirm it. The audit records a confirmation separately from a recovery. ([benchmark_hybrid.py](../benchmark_hybrid.py))
- **Collateral.** The control investigations carry no injected damage. Any accepted edit there is collateral, visible in the `clean` flag and in `triples_added`. ([benchmark_hybrid.py](../benchmark_hybrid.py))

## 8. Reproduce

Use the repository's virtual environment with the [benchmark data installed](../README.md#dataset-provenance). The unit tests cover suggestions, evidence replay, routing, scope flags and a small end-to-end prepare and replay.

```sh
.venv/bin/python -m unittest test_hybrid_suggestions test_hybrid_evidence test_benchmark_hybrid -v
```

Prepare writes a blind packet and its private manifest to a new directory. Hand researchers `packet.json` only. The saved packet is [data/benchmark/hybrid-v1-packet](../data/benchmark/hybrid-v1-packet/packet.json).

```sh
.venv/bin/python benchmark_hybrid.py prepare --output data/benchmark/hybrid-v1-packet
```

Replay the researched evidence. It needs the saved packet, the researcher's JSONL, the independent verification file and an output directory that does not exist yet. `--require-parity` fails the run unless saved baseline cases were compared, and any baseline mismatch fails it regardless.

```sh
.venv/bin/python benchmark_hybrid.py replay --packet data/benchmark/hybrid-v1-packet --evidence data/benchmark/hybrid-v1-sources/evidence.jsonl --verified data/benchmark/hybrid-v1-sources/verified.json --require-parity --output data/benchmark/hybrid-v1-rerun
```

The replay writes `runs.csv`, `summary.csv`, `predicate.csv`, `edit_audit.csv`, `parity.csv`, `evidence_audit.json`, `provenance.json` and `config.json`. Parity compares the `graph_baseline` `csp` rows with the saved [TransE run](../data/benchmark/transE-generalized-v1/runs.csv) on 14 count columns. Without `--evidence` only the two graph arms run. ([benchmark_hybrid.py](../benchmark_hybrid.py))

## 9. Results

These are the measured results of the corrected replay, saved in [data/benchmark/hybrid-v1-corrected](../data/benchmark/hybrid-v1-corrected/). The first replay, saved in [data/benchmark/hybrid-v1](../data/benchmark/hybrid-v1/), ran an adapter with two since-fixed defects. It stays as a historical record, summarized in [what changed since the first replay](#what-changed-since-the-first-replay).

**Inputs.** The corrected replay used the saved packet, [evidence.jsonl](../data/benchmark/hybrid-v1-sources/evidence.jsonl) and [verified.json](../data/benchmark/hybrid-v1-sources/verified.json), with `--require-parity`. `config.json` records these SHA-256 values: packet `00d89ed3…6375f`, evidence `61595d29…9fb97`, verified passages `98c3191f…8da9`, semantic approvals `4f53cda1…2b945` (an empty approval list). They are identical to the first replay's, so the two replays differ only in the adapter code. The replay supplied no semantic approvals. The command is the one in [section 8](#8-reproduce) with `--output data/benchmark/hybrid-v1-corrected`, and it took about 16 minutes (971 s). ([config.json](../data/benchmark/hybrid-v1-corrected/config.json), [run.log](../data/benchmark/hybrid-v1-corrected/run.log))

**Parity.** All 22 saved TransE cases matched (11 per dataset, 0 mismatches), so `graph_baseline` reproduces the saved run exactly. ([parity.csv](../data/benchmark/hybrid-v1-corrected/parity.csv), [config.json](../data/benchmark/hybrid-v1-corrected/config.json))

### Held-out totals (seeds 4–9, six cases per dataset)

`film_100` has 90 gold edits and `film_1k` has 360. Every cell is a sum over the six held-out cases from `runs.csv`. ([runs.csv](../data/benchmark/hybrid-v1-corrected/runs.csv), [summary.csv](../data/benchmark/hybrid-v1-corrected/summary.csv))

| Dataset | Arm | Recovered | Added | In reference | Reference-absent | Corrupt removed | Intact lost | Violations |
|---|---|---|---|---|---|---|---|---|
| `film_100` | `graph_baseline` | 9 | 14 | 9 | 5 | 14 | 1 | 0 |
| `film_100` | `improved_graph` | 14 | 16 | 14 | 2 | 16 | 2 | 0 |
| `film_100` | `improved_evidence` | 14 | 16 | 14 | 2 | 16 | 2 | 0 |
| `film_1k` | `graph_baseline` | 26 | 35 | 26 | 9 | 52 | 3 | 0 |
| `film_1k` | `improved_graph` | 32 | 35 | 32 | 3 | 52 | 0 | 0 |
| `film_1k` | `improved_evidence` | 33 | 36 | 33 | 3 | 52 | 0 | 0 |

- **Exact recovery over all gold edits.** `film_100`: 9/90 (10.0%) baseline, 14/90 (15.6%) for both improved arms. `film_1k`: 26/360 (7.2%) baseline, 32/360 (8.9%) improved graph, 33/360 (9.2%) improved evidence. Over both datasets the three arms recover 35, 46 and 47 of 450 (7.8%, 10.2%, 10.4%).
- **Graph gain over the baseline.** The improved graph arm recovers 5 more edits on `film_100` and 6 more on `film_1k`, and adds fewer reference-absent triples (2 against 5, and 3 against 9). It lost 2 intact reference facts on `film_100` against the baseline's 1, so the gain is not free of collateral there.
- **Evidence over the graph.** The evidence arm recovers one more edit than the graph arm in total (47 against 46). `film_100` is identical to the graph arm. On `film_1k` the one extra recovery is a `cinematographer` edit that the graph arm abstained on ([investigated subset](#investigated-subset)). The extra added triple is that recovery, so the evidence arm adds no collateral over the improved graph on either dataset: reference-absent additions (2 and 3), removed corrupt triples (16 and 52), lost intact facts (2 and 0) and violations match the graph arm in every row. The effect is one edit, so it is not an estimate of an evidence gain.
- **Other kinds.** The `missing` and `wrong_object` slots were not recovered by any arm on either dataset, and all exact recoveries are `wrong_predicate` edits (`film_1k`: 26, 32 and 33 of 120). This matches the enabled thresholds in [section 3](#3-graph-suggestions-and-costs).
- **Reading reference-absent.** A reference-absent addition is absent from the curated reference. It is not shown false in the world ([section 7](#7-provenance-the-closed-reference-and-synthetic-damage)).

### Zero violations and control

No arm left an ontology violation in any case (`remaining_violations` is 0 in every row of `runs.csv`). On both datasets all three arms returned the edit-free control unchanged, `clean` true, with no additions or removals. Each control carried 4 evidence queries, with 3 and 2 records on `film_100` and `film_1k`. Evidence accepted 2 queries per control, both confirmations of the observed triple, so no control triple changed. ([runs.csv](../data/benchmark/hybrid-v1-corrected/runs.csv), [evidence_audit.json](../data/benchmark/hybrid-v1-corrected/evidence_audit.json))

### Investigated subset

Held-out researched films hold 5 gold edits on `film_100` and 6 on `film_1k`, 11 in all. These counts are the denominators of the `investigated_` rates, so each edit moves a rate by 20% or 17%. ([edit_audit.csv](../data/benchmark/hybrid-v1-corrected/edit_audit.csv))

| Dataset | Gold | Queried slot | Original in packet candidates | Verified evidence equals original | Recovered: baseline | Recovered: graph | Recovered: evidence |
|---|---|---|---|---|---|---|---|
| `film_100` | 5 | 4 | 4 | 4 | 3 | 4 | 4 |
| `film_1k` | 6 | 5 | 3 | 2 | 4 | 2 | 3 |

- **What the counts mean.** Packets reached 9 exact slots of the 11 gold edits, and the original was a listed candidate for 7. Verified evidence selected the original for 6 edits. All 6 are `wrong_predicate` edits. No gold edit is flagged `evidence_confirmed_observed`, so no recovery here rests on a confirmation.
- **Mostly redundant with the graph.** On 5 of the 6 verified edits the graph arm had already recovered the original. The one exception is a `cinematographer` edit on `film_1k`, where the graph arm abstained and evidence recovered it.
- **No loss.** On a `film_1k` `distribution` edit the graph arm recovered the original, which is not in the verified evidence. The corrected evidence arm keeps that graph recovery, which the first replay lost.
- **Baseline on the subset.** The baseline recovered 7 investigated edits, the graph arm 6 and the evidence arm 7. On `film_1k` the baseline recovered more than the improved arms (4 of 6 against 2 and 3). With 6 edits this is a count, not an estimate.

### Evidence audit

50 records were routed (0 unroutable) onto 47 of the 80 queries. 46 passages were verified and there were no semantic approvals. Every query was either accepted or abstained: the replay accepted 25 queries (19 `confirm`, 6 `replace`), abstained on 55 and rejected 18 records. A `confirm` records that a source supports the observed triple and changes nothing. A `replace` swaps the observed triple for the candidate. No accepted action was an addition. The 18 rejections were 10 `ambiguous_label`, 4 `candidate_violates_ontology`, 2 `quote_lacks_role`, 1 `quote_lacks_subject` and 1 `quote_lacks_entity`. The 58 logged abstentions were 48 `no_valid_evidence`, 7 `candidate_already_observed` and 3 `replacement_candidate_already_observed`. ([evidence_audit.json](../data/benchmark/hybrid-v1-corrected/evidence_audit.json), [provenance.json](../data/benchmark/hybrid-v1-corrected/provenance.json))

### Sources: shared provenance against independent

All 25 accepted entries (19 confirmations and 6 replacements) cite `en.wikipedia.org`, so 25 of 25 are `shared_provenance_with_dbpedia` and none rests on an independent source. The three Box Office Mojo records in `evidence.jsonl` produced no accepted action. The evidence result therefore measures how well the pipeline retrieves and binds Wikipedia text. It is not independent confirmation, and the 19 confirmations in particular repeat the graph's own source family. ([provenance.json](../data/benchmark/hybrid-v1-corrected/provenance.json))

### What changed since the first replay

The first replay ran an adapter with two bugs, since confirmed and fixed:

1. **Known confirmation misclassified as new.** A confirmation of a known entity was treated as a new entity without a label, so its record was rejected as `new_entity_without_label`.
2. **Overwritten replacement.** An already-present alternative overwrote an actionable replacement.

The corrected replay reran the same frozen inputs through the fixed adapter. The packet, evidence file, verified passages and approvals carry the same SHA-256 values and no new research ran, so the differences come from the adapter alone. The corrected outcome is a property of this adapter on these files. It says nothing about what a different researcher or model would return ([section 11](#11-limitations)).

| Evidence-arm quantity | First replay | Corrected replay |
|---|---|---|
| Accepted queries | 9 (all `replace`) | 25 (19 `confirm`, 6 `replace`) |
| Abstained queries | 71 | 55 |
| Rejected records | 37 (27 `new_entity_without_label`) | 18 (none `new_entity_without_label`) |
| Recovered, `film_100` / `film_1k` | 14 / 32 (46) | 14 / 33 (47) |
| Added, `film_100` / `film_1k` | 16 / 34 | 16 / 36 |
| Reference-absent, `film_100` / `film_1k` | 2 / 2 | 2 / 3 |
| Investigated recovered, `film_1k` | 2 of 6 | 3 of 6 |

- **Graph and baseline arms did not change.** They stay at 35 and 46 recovered over both datasets, as before, since neither reads evidence. Parity with the saved TransE run still holds for all 22 cases.
- **First replay: no net effect.** There the evidence arm recovered 46, the same as the graph arm. On `film_1k` it gained the `cinematographer` edit, lost the `distribution` edit that the graph arm had recovered, and removed one reference-absent addition. The gain and loss cancelled.
- **Corrected replay: one extra recovery.** The `cinematographer` gain remains and the `distribution` loss does not, so the evidence arm sits one edit above the graph arm. The first replay's one fewer reference-absent addition on `film_1k` is gone, and both arms add 3.
- **No claim beyond that.** All 47 and 46 figures come from one frozen evidence file, all of the evidence cites one shared provenance family, and the effect is a single edit on 11 investigated gold edits. This is not evidence that public evidence helps.

## 10. GPT-researched variants

Two GPT variants researched the same saved packet and went through the same replay as [section 9](#9-results). Both ran on 2026-12-12. They are separate results with separate files, and neither changes the corrected frozen replay of section 9.

### Run GPT research in one command

The default runtime of [live_hybrid_evidence.py](../live_hybrid_evidence.py) is the `codex` CLI under your existing ChatGPT sign-in. You supply no API key. Preflight stops the run when `codex login status` shows no ChatGPT login, or when `CODEX_API_KEY` or `OPENAI_API_KEY` is set, so the run does not use a paid key. No other provider is tried when the Codex runtime fails. One command researches the packet, verifies the claims and replays the accepted evidence. ([live_hybrid_evidence.py](../live_hybrid_evidence.py), [codex_evidence_runtime.py](../codex_evidence_runtime.py))

```sh
.venv/bin/python live_hybrid_evidence.py --runtime codex --model gpt-6.2-sol --packet data/benchmark/hybrid-v1-packet --out data/benchmark/hybrid-gpt-live-sources-rerun --concurrency 3 --replay data/benchmark/hybrid-gpt-live-rerun
```

- **Use a new `--out`.** The command above writes `raw.jsonl`, `evidence.jsonl`, `verified.json`, `audit.json` and a `cache/` of every model call into `hybrid-gpt-live-sources-rerun`, and the replay into `hybrid-gpt-live-rerun`, which must not exist yet. The archived run used `--out data/benchmark/hybrid-gpt-live-sources` and its replay wrote [data/benchmark/hybrid-gpt-live](../data/benchmark/hybrid-gpt-live/), so the new names leave the archive intact. Pointing `--out` at the archive reuses its cached model calls (same prompt, model and a complete, valid result), so it asks the model nothing new, and it rewrites the archive's `raw.jsonl`, `evidence.jsonl`, `verified.json` and `audit.json`. The page check still refetches live pages.
- **`--replay` is for the full run only.** It refuses `--limit` and `--investigations`, and it does not replay a run whose research or verification did not complete. It then runs `benchmark_hybrid.py replay --require-parity` on the packet's default settings.
- **A rerun is a new sample.** A new run returns different claims, so its numbers can differ from the ones below. The archived run took 470.5 s for research and verification at concurrency 3, and its replay scored 22 cases in about 12 minutes. The Codex stream carries no per-call price, so `cost_usd` is empty.
- **Account portability is not shown.** The archived run executed where `codex` was already signed in with a ChatGPT login, and that environment differed from the parent shell that launched the work. These files do not show how preflight behaves under another account or machine. Run `codex login status` first. Preflight prints its reason and exits with status 1 when the login is unusable.

To replay the archived evidence with no model call, use the saved files and a new output directory. The same command with `hybrid-gpt-connected-sources` replays the connected variant.

```sh
.venv/bin/python benchmark_hybrid.py replay --packet data/benchmark/hybrid-v1-packet --evidence data/benchmark/hybrid-gpt-live-sources/evidence.jsonl --verified data/benchmark/hybrid-gpt-live-sources/verified.json --require-parity --output data/benchmark/hybrid-gpt-live-replay
```

### Variant A: automated live GPT run

The saved result is [data/benchmark/hybrid-gpt-live](../data/benchmark/hybrid-gpt-live/) with its [audit.json](../data/benchmark/hybrid-gpt-live-sources/audit.json) and [raw.jsonl](../data/benchmark/hybrid-gpt-live-sources/raw.jsonl). The runtime was `gpt-6.2-sol` through Codex. The run covered all 20 investigations and all 80 queries, and every research and verification call completed. The researcher made 105 searches, 48 page opens and 9 find-in-page calls. Every claim came under a `supported` query decision. The verifier made 7 page opens and no search. ([audit.json](../data/benchmark/hybrid-gpt-live-sources/audit.json), [run.log](../data/benchmark/hybrid-gpt-live-sources/run.log))

**Claims through the gates.** 32 raw claims came back. Each gate drops some and records a reason in `audit.json`.

| Gate | In | Out | Dropped for |
|---|---|---|---|
| Researcher | 80 queries | 32 raw claims | None. All queries answered |
| Local prechecks | 32 | 10 | 16 `no_research_fetch_trace`, 5 `quote_lacks_entity`, 1 `host_not_allowlisted` |
| Our own page fetch and quote check | 10 | 6 | 3 `lexical_check_failed`, 1 `lexical_page_unavailable` |
| Fresh verifier call | 6 | 5 | 1 `verifier_uncertain` |
| Replay adapter | 5 | 3 | 2 rejected: 1 `ambiguous_label`, 1 `quote_lacks_role` |

The 3 graph-eligible entries are 2 `confirm` and 1 `replace`. All cite `en.wikipedia.org`, so all 3 are shared provenance. The replay abstained on 77 of the 80 queries. ([audit.json](../data/benchmark/hybrid-gpt-live-sources/audit.json), [provenance.json](../data/benchmark/hybrid-gpt-live/provenance.json), [evidence_audit.json](../data/benchmark/hybrid-gpt-live/evidence_audit.json))

**Outcome.** On both datasets the live evidence arm equals the improved graph arm in every column of the held-out totals below. The recovery is 14 + 32 = 46 in both. The evidence arm made no exact gain, and it did no harm: it added, removed and lost nothing that the graph arm did not. Parity with the saved TransE run holds for all 22 cases, every case has zero remaining violations, and both controls come back unchanged with no evidence records. The one gold edit where verified evidence equals the original is a `film_100` `starring` edit that the graph arm had already recovered. ([runs.csv](../data/benchmark/hybrid-gpt-live/runs.csv), [edit_audit.csv](../data/benchmark/hybrid-gpt-live/edit_audit.csv), [parity.csv](../data/benchmark/hybrid-gpt-live/parity.csv))

**The bottleneck is the exact-open rule.** The largest loss is at the first local gate. A claim passes only if the researcher's own tool trace shows a completed page open of that exact URL. 16 claims failed this check. 12 of them cite `en.wikipedia.org`. Three more unopened claims failed an earlier check first, so 19 of the 32 cited URLs have no open in the trace. The five accepted claims were all opened. The trace is also weak evidence by itself, as the next table shows. The data supports no remedy yet. Having the researcher cite only pages it opened, or retrying a claim whose page was never opened, are possible future changes. Neither is implemented or tested here, and loosening the rule would drop the check that the cited page was read.

**Three different checks.** They answer different questions and the summary should not merge them.

| Check | What it shows | What it does not show |
|---|---|---|
| Source trace | The researcher's tool stream has an `open_page` event for the exact URL | The stream has no page text and no success flag, and the hosted tool may serve OpenAI's cached copy |
| Actual page check | Our own HTTPS fetch of an allowlisted host contains the quote's token sequence, independent of the model | That the quote means the credit, or that the page is about this film |
| Fresh verdict | A new call to the same model opened only the cited URL, left its own open event in the trace and judged film, entity and role as `supported`, `unsupported` or `uncertain` | Independence from the researcher: it is the same model, with shared blind spots. Its domain restriction is accepted by the config parser, but server-side enforcement is not independently proven |

A fresh verdict is not a semantic approval. `semantic_approvals` is always empty here, so old-fact evidence never removes a credit. ([codex_evidence_runtime.py](../codex_evidence_runtime.py), [live_hybrid_evidence.py](../live_hybrid_evidence.py))

### Variant B: connected GPT research reviewed by Claude

The saved result is [data/benchmark/hybrid-gpt-connected](../data/benchmark/hybrid-gpt-connected/), built from the files in [hybrid-gpt-connected-sources](../data/benchmark/hybrid-gpt-connected-sources/). It is not the headless engine above. GPT-6.2 Sol researched through the T3 subscription as manual orchestrated agent phases, and Claude reviewer agents re-fetched every cited URL and audited each claim. The files say the reviewers were independent of the researcher. The code cannot check that. ([provenance.json](../data/benchmark/hybrid-gpt-connected-sources/provenance.json), [build_evidence.py](../data/benchmark/hybrid-gpt-connected-sources/build_evidence.py))

**From claims to records.** The researcher returned 37 raw claims ([raw-a.jsonl](../data/benchmark/hybrid-gpt-connected-sources/raw-a.jsonl), [raw-b.jsonl](../data/benchmark/hybrid-gpt-connected-sources/raw-b.jsonl)). The reviewers accepted 32 and rejected 5 (2 for a region-scoped distributor, 1 passage not on the refetched page, 1 passage not verbatim, 1 candidate outside the query). They also wrote 12 resolved records ([resolved-a.jsonl](../data/benchmark/hybrid-gpt-connected-sources/resolved-a.jsonl), [resolved-b.jsonl](../data/benchmark/hybrid-gpt-connected-sources/resolved-b.jsonl)). `evidence.jsonl` holds 32 + 12 = 44 records, so 12 of the 44 replayed records are reviewer-written, not GPT output. They cover 38 queries and cite 36 verified passages. The replay routed all 44, accepted 28 entries (21 `confirm`, 5 `replace`, 2 `add`), rejected 16 records and abstained on 52 queries. ([evidence_audit.json](../data/benchmark/hybrid-gpt-connected/evidence_audit.json), [provenance.json](../data/benchmark/hybrid-gpt-connected/provenance.json))

**Sources.** 19 of the 28 accepted entries rest only on Wikipedia, shared provenance with the graph. The other 9 cite no Wikipedia or Wikidata source: 2 Rotten Tomatoes, 2 YouTube, and 1 each Letterboxd, Los Angeles Times, The Annapurna Express, Variety and BBFC. Verified passages on those hosts are all this shows. The files do not establish that a host is independent of the graph's sources or authoritative for a credit, and two of the nine are YouTube uploads.

**Outcome.** Film_100 equals the improved graph arm. On `film_1k` the evidence arm recovers 33 against 32, adds 38 triples against 35 and holds 5 reference-absent additions against 3. The recovery total is 14 + 33 = 47, one more than the improved graph arm's 46. ([runs.csv](../data/benchmark/hybrid-gpt-connected/runs.csv), [edit_audit.csv](../data/benchmark/hybrid-gpt-connected/edit_audit.csv))

- **One recovery.** It is the `cinematographer` edit on `film_1k` seed 7, the same edit the corrected frozen evidence recovers. The graph arm did not recover it.
- **Two reference-absent additions.** They are two accepted `add` actions on `missing` queries in `film_1k` seed 4, one citing Wikipedia and one citing The Annapurna Express. The reference lacks them, which does not show them false ([section 7](#7-provenance-the-closed-reference-and-synthetic-damage)).
- **No extra loss or violation.** Intact reference facts lost and remaining violations match the graph arm. Both controls come back unchanged, each with 2 accepted confirmations of the observed triple. Parity holds for all 22 cases.
- **Investigated subset.** Verified evidence equals the original for 5 of the 11 gold edits on researched films, 4 on `film_100` and 1 on `film_1k`. The evidence arm recovers 7 of the 11, the graph arm 6.

### Side by side

Held-out sums over both datasets (seeds 4–9, 450 gold edits), from each `runs.csv`. The corrected frozen row is the replay of [section 9](#9-results), which reused an earlier evidence file. It is neither variant.

| Arm or evidence source | Recovered | Added | Reference-absent | Intact lost |
|---|---|---|---|---|
| `graph_baseline` | 35 | 49 | 14 | 4 |
| `improved_graph` | 46 | 51 | 5 | 2 |
| Corrected frozen evidence | 47 | 52 | 5 | 2 |
| Variant A, live GPT | 46 | 51 | 5 | 2 |
| Variant B, connected GPT and Claude | 47 | 54 | 7 | 2 |

([hybrid-v1-corrected](../data/benchmark/hybrid-v1-corrected/runs.csv), [hybrid-gpt-live](../data/benchmark/hybrid-gpt-live/runs.csv), [hybrid-gpt-connected](../data/benchmark/hybrid-gpt-connected/runs.csv))

- **One edit of 450.** Variant B's 47 against 46 is one edit, and Variant A's 46 matches the graph arm. Each variant is one run of one researcher on one packet, so these numbers are not a significance test and do not show that evidence helps or fails to help.
- **Hashes.** `config.json` of each result records the evidence and verified-passage hashes. The packet appears as `00d89ed3…6375f` (canonical digest) there and as `7bcfbaae…77ff77` (the bytes of `packet.json`) in the sources' `audit.json` and `provenance.json`. They are two digests of one packet.
- **What was checked.** This section's counts were recomputed from the saved files, and the archived-replay command above reproduced both saved results: `runs.csv` (outside the timing columns), `edit_audit.csv`, `parity.csv`, `evidence_audit.json` and `provenance.json` came out identical. No cited page was refetched when writing it, so the page and verdict statements rest on the archived audits.

## 11. Limitations

- **Small researched sample.** The packet holds 20 investigations and 80 queries, so the evidence arm's investigated rates rest on few edits. The seeds share one reference and can damage the same fact. ([packet.json](../data/benchmark/hybrid-v1-packet/packet.json), [transe-repair.md](transe-repair.md#4-paired-seed-protocol))
- **Selected credits and synthetic damage.** Results describe recoverable credits under three injected error kinds, not natural errors or other predicates. ([transe-repair.md](transe-repair.md#4-paired-seed-protocol))
- **Lexical evidence checks.** Role cues are English stems for the eight movie roles and extend by hand. ([hybrid_evidence.py](../hybrid_evidence.py))
- **Thresholds on small dev sets.** Dev sets of about 20 positives per kind on `film_100` give noisy cuts, and an action with fewer than 3 positives abstains. ([transe-repair.md](transe-repair.md#6-calibrating-decisions-on-dev-corruptions), [hybrid_suggestions.py](../hybrid_suggestions.py))
- **One frozen evidence file, one provenance family.** The corrected replay rests on 11 investigated gold edits and one evidence file, and all 25 accepted entries cite Wikipedia. Its single extra recovery over the graph arm does not support a claim that public evidence helps, and the 19 confirmations repeat the graph's own source family rather than add independent proof. The archived first replay ran an adapter with two since-fixed defects. ([evidence_audit.json](../data/benchmark/hybrid-v1-corrected/evidence_audit.json), [provenance.json](../data/benchmark/hybrid-v1-corrected/provenance.json))
- **Researcher variability.** Different researchers or models return different records for one packet, so the evidence file is part of the experiment and its hash belongs with any reported number. ([benchmark_hybrid.py](../benchmark_hybrid.py))
- **GPT variants are single runs.** Each [section 10](#10-gpt-researched-variants) variant is one run of one researcher. The live run rests on a first gate that kept 10 of 32 claims, and the connected run includes 12 reviewer-written records and relies on reviewer independence that the code cannot check. Neither supports a claim about significance or about public evidence in general. ([evidence_audit.json](../data/benchmark/hybrid-gpt-live/evidence_audit.json), [provenance.json](../data/benchmark/hybrid-gpt-connected-sources/provenance.json))

## 12. Controlled test with known corrections

The controlled test reuses the six held-out cases and clean control on each dataset. It checks that their injected triples and the improved graph arm's repair metrics match the archived replay. The graph scorer uses its saved calibration thresholds. The same CSP and ontology validator run in every arm, with cost `−1` for a proposed edit, `0` for keeping a fact or leaving it absent, and `+2` for deleting an observed fact.

| Arm | What CSP receives |
|---|---|
| Improved graph | The ordinary proposals from the damaged graph and ontology. |
| Graph plus correct facts | The ordinary proposals and each reference triple that was removed or overwritten. New facts are offered as additions, except when a graph replacement already offers the same triple. This arm supplies no new instructions to remove an observed triple. |
| Correct actions only | The correct addition for each missing link and the correct replacement for each overwritten link, with no graph proposals. Keep, delete, and leave-absent choices remain available where applicable. |
| Graph plus correct actions | The ordinary proposals and all correct additions or replacements at the same cost. Existing graph candidates are listed first within a shared replacement domain. |

The correct facts and actions come from the benchmark's injection records. These arms measure what the solver does when given that information. Exact recovery still requires the reference triple to be present and, for an overwritten link, the injected triple to be gone. The per-edit audit also records whether the original is present even if the injected triple survives. [Experiment code](../benchmark_oracle.py) · [Frozen hybrid baseline](../data/benchmark/hybrid-v1-corrected/summary.csv)

```sh
.venv/bin/python benchmark_oracle.py --output data/benchmark/hybrid-oracle-v1-rerun
```

| Arm | `film_100` exact | `film_1k` exact | Exact overall | Originals present | Intact facts lost |
|---|---:|---:|---:|---:|---:|
| Improved graph | 14 / 90 | 32 / 360 | 46 / 450 | 46 | 2 |
| Graph plus correct facts | 46 / 90 | 172 / 360 | 218 / 450 | 450 | 2 |
| Correct actions only | 90 / 90 | 360 / 360 | 450 / 450 | 450 | 0 |
| Graph plus correct actions | 90 / 90 | 357 / 360 | 447 / 450 | 447 | 2 |

The improved graph arm matched the archived results on all 14 cases. All 56 repairs passed the ontology validator, and the eight clean-control outputs stayed unchanged. The correct-actions-only arm reached cost `−1` per injected edit, the lowest possible cost under those choices, and returned the full reference every time. [Summary](../data/benchmark/hybrid-oracle-v1/summary.csv) · [Per-case results](../data/benchmark/hybrid-oracle-v1/runs.csv) · [Parity](../data/benchmark/hybrid-oracle-v1/parity.csv)

Giving CSP the correct facts restored all 450 originals, but 232 injected triples survived. This arm resolved all 150 missing links and 68 of 150 wrong-relationship edits. All 150 wrong-object triples stayed in place alongside the restored facts. Entity types alone permit those wrong objects, and the solver received no new option to replace them. [Per-edit audit](../data/benchmark/hybrid-oracle-v1/edit_audit.csv)

With the correct actions alongside the graph proposals, all 150 wrong-object edits and 147 of 150 wrong-relationship edits were repaired. Each miss had two options costing `−1` for the same observed triple. In a follow-up, we moved the correct option first in each of those three domains and left the choices and costs unchanged. All three cases then recovered 60 of 60 edits at the original total cost of `−60`. The objective treats the competing repairs as equally good. [Tie diagnostic](../data/benchmark/hybrid-oracle-v1/tie_audit.csv)

The mixed arm lost two intact facts and added five triples absent from the curated reference. The correct-actions-only arm lost zero intact facts and made zero reference-absent additions. The controlled test verifies that the representation can express and select all prescribed repairs on these synthetic cases. The mixed arm also shows how equally scored or unnecessary proposals affect the final repair. [Summary](../data/benchmark/hybrid-oracle-v1/summary.csv)
