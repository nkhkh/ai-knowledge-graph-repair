# TransE link completion and repair: methodology

This guide explains how a TransE embedding model proposes candidate object links for the movie graph, how those proposals are accepted or rejected, and how the result is graded without leaking the reference. It covers the embedding arm of the [repair experiments](experiments.md). TransE supplies candidates and evidence in place of the hand-curated credit lookup, and the same expanded ontology validator and cost-based solvers (deletion-only, greedy, CSP) pick the final edits. See the [CSP design](design.md).

## 1. The task

**Generalized object-link completion.** Given a head entity and a declared object predicate, rank candidate objects. "Generalized" means the predicates are discovered from the ontology and not hand-picked. `eligible_predicates()` takes every property that has `Film` as its domain, is typed `owl:ObjectProperty`, has exactly one declared range, and has at least 20 IRI-object links in the reference (`MIN_LINKS`). `rdf:type` is not a declared object property, and datatype properties (dates, places, runtimes) have literal objects. Neither is a repair target.

**Repair.** The graph contains damaged links. For each observed link the system keeps it, replaces its object or predicate with a better candidate, or deletes it. For a slot with no link it may add one. TransE ranks the candidates, and the solvers decide which proposals become edits under the validator.

**Declared object predicates.** The ontology declares exactly eight, and all eight are populated in both local graphs. The eight are cinematographer, composer, director, distribution, producer, production, starring, and writer. There is no `country` predicate. The word "country" appears only inside literal place names (for example a `birthPlace` string), and the ontology's `nationality` is a string-valued datatype property whose label reads "country of citizenship". A country-link experiment would need a predicate this dataset does not provide.

| Predicate | Domain → range | `film_100` raw / reference | `film_1k` raw / reference |
|---|---|---:|---:|
| `starring` | Film → Person | 529 / 526 | 5,697 / 5,688 |
| `writer` | Film → Person | 150 / 150 | 1,432 / 1,427 |
| `producer` | Film → Person | 117 / 115 | 1,179 / 1,151 |
| `director` | Film → Person | 90 / 90 | 934 / 931 |
| `composer` | Film → Person | 88 / 87 | 883 / 868 |
| `production` | Film → Company | 66 / 64 | 634 / 611 |
| `distribution` | Film → Company | 84 / 84 | 820 / 819 |
| `cinematographer` | Film → Person | 12 / 12 | 86 / 86 |
| **Total** | | **1,136 / 1,128** | **11,665 / 11,581** |

*Raw* counts come from the imported `data_agg.nt` files. *Reference* counts come from the rule-consistent reference after the [exclusion policy](experiments.md#run-the-multi-seed-film_100-benchmark) removes witness triples (6,158 triples for `film_100`, 54,121 for `film_1k`).

Consequences:

- **Only seven predicates are in scope on `film_100`.** `cinematographer` has 12 reference links, below the 20-link minimum, so the benchmark skips it there. On `film_1k` all eight are eligible.
- Every head is a `Film`. Six predicates take a `Person` and two take a `Company`, and candidate objects are restricted by that type.
- Most of the predicates are one-to-many (several starring and writer links per film). This matters for TransE, covered next.

## 2. TransE and the PyKEEN adapter

**Score.** TransE ([Bordes et al., NIPS 2013](https://proceedings.neurips.cc/paper/5071-translating-embeddings-for-modeling-multi-rela)) embeds entities and relations in $\mathbb{R}^k$ and treats a relation as a translation, $\mathbf{e}_h + \mathbf{e}_r \approx \mathbf{e}_t$. PyKEEN states the score as a negative distance, so higher means more plausible:

$$
f(h,r,t) = -\lVert \mathbf{e}_h + \mathbf{e}_r - \mathbf{e}_t \rVert_p .
$$

**Original training.** Minimize a margin ranking loss over observed triples $S$ and corrupted triples $S'_{(h,r,t)}$:

$$
\mathcal{L} = \sum_{(h,r,t)\in S}\ \sum_{(h',r,t')\in S'_{(h,r,t)}} \big[\gamma + d(\mathbf{e}_h+\mathbf{e}_r,\ \mathbf{e}_t) - d(\mathbf{e}_{h'}+\mathbf{e}_r,\ \mathbf{e}_{t'})\big]_+ .
$$

A corruption replaces the head or the tail, never both. Algorithm 1 in the paper initializes relation vectors uniformly in $\pm 6/\sqrt{k}$, normalizes them once, and re-normalizes every entity vector before each minibatch, so the loss cannot fall by inflating entity norms. Evaluation reports mean rank and Hits@10 in a "raw" and a "filtered" setting, where the filtered setting removes other known true triples.

**PyKEEN** ([Ali et al., JMLR 2021](https://jmlr.org/papers/v22/20-825.html)) provides `pykeen.models.TransE`. Its defaults (from the [documentation](https://pykeen.readthedocs.io/en/stable/api/pykeen.models.TransE.html) and the v1.11.0 source) are dimension 50, L1 norm, entity vectors L2-normalized, `MarginRankingLoss` with margin 1.0, sLCWA training, and `BasicNegativeSampler` with one uniform head-or-tail corruption. The documentation site tracks 1.11.1. `requirements-transe.txt` pins 1.11.0.

**What the project's adapter sets** (`transe_model.py`):

| Setting | Value | Differs from the paper or PyKEEN default |
|---|---|---|
| Norm, margin | L1, 1.0 | Same as the paper and PyKEEN |
| Dimension | 64 | PyKEEN default is 50 |
| Optimizer, learning rate | Adam, 0.01 | The paper uses SGD |
| Negative sampler | `pseudotyped`, 4 per positive, `filtered=True` | See below |
| Batch size | `min(256, number of triples)` | |
| Epochs | 100 by default (`--epochs`) | |
| Device, seed | CPU, `set_random_seed(seed)` and `random_seed=seed` | |
| Training triples | Every triple whose subject, predicate and object are all IRIs | Includes `rdf:type` edges, since a class is an IRI. Literal-valued triples are dropped |

PyKEEN's [pseudo-typed sampler](https://pykeen.readthedocs.io/en/stable/api/pykeen.sampling.PseudoTypedNegativeSampler.html) draws a replacement head only from entities seen as a head with that relation, and a replacement tail only from tails seen with it. The code comment cites [Kotnis and Nastase](https://arxiv.org/abs/1708.06816) for this choice. It keeps corruptions role-compatible, such as a person in place of a person. The PyKEEN documentation warns that filtering matters more with this sampler, and the adapter turns filtering on. `filtered=True` removes sampled negatives that are in the *training* triples, so it does not remove true links that the graph simply lacks. Under the open-world assumption a sampled "negative" can therefore still be a real unrecorded fact.

None of these settings was tuned on the movie graph. The dimension, learning rate, epochs and negatives per positive are constants, and the benchmark's dev split is used only to fit thresholds.

**A structural limit.** PyKEEN's documentation notes that TransE cannot model one-to-many, many-to-one, or many-to-many relations, since several different objects must all satisfy $\mathbf{e}_h + \mathbf{e}_r \approx \mathbf{e}_{t}$. Five of the eight movie predicates are of that kind, so expect them to rank less sharply than `director`. Report results per predicate (the benchmark writes `predicate.csv` for this).

**Alternatives.** PyKEEN also ships DistMult ([Yang et al., 2015](https://arxiv.org/abs/1412.6575)), ComplEx ([Trouillon et al., 2016](https://arxiv.org/abs/1606.06357)), and RotatE ([Sun et al., 2019](https://arxiv.org/abs/1902.10197)). This benchmark does not run them. The benchmark's non-embedding comparison arm is a co-occurrence ranker (see [§4](#4-paired-seed-protocol)).

## 3. Observed-link masking

An observed link may itself be damaged. If the embedding trains on it, the model can memorize the damage and score the wrong triple highly. The benchmark therefore judges each observed link with a model that did not see it.

1. **Observed links (k-fold hold-out).** All observed IRI-object links of the eligible predicates are shuffled with the case seed and split into `--folds` folds (default 5). For each fold, those links are removed from the graph, a fresh model is trained on the rest, and the held-out links are scored. The model seed is `seed * 100 + fold + 1`. Each held-out link gets two queries: its object against type-compatible alternatives, and its predicate against the other eligible predicates.
2. **Missing slots (full model).** For every (film, predicate) slot, a model trained on the whole damaged graph scores a bounded list of candidate objects. There is no observed link to memorize here.
3. **Candidate filtering.** Candidates already linked to that film by that predicate in the damaged graph are removed, so completion never "rediscovers" an existing link. The list is capped at 250 objects, ordered by how many films credit them. It draws on entities near the film (credited on films that share an entity with it) and the 100 most popular objects of the role. Type compatibility uses the damaged graph. An original outside the capped list cannot be ranked, so candidate recall bounds every Hits@k below.

So one case trains 1 + 5 TransE models. `runs.csv` reports training, scoring and solver time separately ([§9](#9-results)).

The masking in step 1 is not a held-out test set. The held-out links are the possibly-damaged graph's own links, and the injected edits are what grading later looks for.

## 4. Paired seed protocol

The defaults of `benchmark_transe.py` are:

- **Cases.** One edit-free control, then seeds 0–3 on *calibration* films and seeds 4–9 on *test* films. The film split is 40% calibration and 60% test, shuffled with a seed derived from the reference size (36/53 films on `film_100`, 357/535 on `film_1k`). Each dataset is run and calibrated separately.
- **Damage.** Three kinds, with 5 edits each on `film_100` and 20 each on `film_1k` per case: `missing` (an object link is removed), `wrong_object` (the object is replaced by another of the same role), and `wrong_predicate` (the predicate is replaced by another). Each edit is on a different film.
- **Arms.** Every case builds one damaged graph, and each arm consumes that same graph:
  - `validate`: no proposals, only the validator's own repair of existing violations;
  - `graph_baseline`: a non-learned co-occurrence, role-popularity and cross-role ranker that never credits a triple for itself;
  - `transe`: the model above.
  Each of the three is solved by `deletion_only`, `greedy` and `csp`.
- **Pairing.** Compare arms and solvers on the same seed. The TransE seed derives from the case seed, so two TransE variants with the same seed differ only in what you change. With ten seeds, report the per-seed values or their spread, not only a mean, and do not claim an effect smaller than the seed-to-seed spread.

The dev and test seeds and films are disjoint. People and companies are not split, so a director can appear in both partitions. The run's `config.json` records `films_shared_between_splits` and `originals_shared_between_splits`. Entity overlap is not measured.

**Selection bias to disclose.** Edits are sampled only from *recoverable* credits, those whose object is also credited on another film. This restriction gives the graph-only methods at least one co-credit to work from. It does not show that the excluded objects lack other graph evidence. The share of recoverable credits is recorded as `recoverable_credit_share` (11.2% on `film_100`, 39.3% on `film_1k`). Results do not describe the credits left out.

**Seeds are not independent samples.** The same credit can be drawn again under another seed. The 90 test edits on `film_100` use 43 distinct originals, and the 360 on `film_1k` use 305. Each case trains one TransE model per fold, so seed-to-seed spread mixes damage and training noise, and no model is retrained on the same damaged graph.

## 5. Planning and generalization in an open world

The repair plan is a set of edits. Two features of the setting limit what a plan can claim.

**A missing link is not a false link.** The movie graph is an incomplete sample of what is true. A proposed addition the reference lacks is *unverified*, not *wrong*, and declining to add records insufficient evidence, not a belief that the link is false. The benchmark's grading cannot tell these cases apart ([§7](#7-no-gold-leakage-the-validator-and-add-versus-no-add)), so its addition precision is a lower bound.

**A plan must generalize beyond the graphs it was tuned on.** Thresholds are fit on the calibration split and applied unchanged to the test split. What the code supports is transfer across seeds and across films within one dataset. It does not test transfer from `film_100` to `film_1k`, since each dataset is calibrated on its own. Such a test would need a threshold fit on one dataset and applied to the other. That mapping from "planning generalization" to these tests is this document's reading of the term. Replace it if the project defines it differently.

## 6. Calibrating decisions on dev corruptions

**Background.** A TransE score is a distance, not a probability, and it is not comparable across predicates. [Tabacof and Costabello](https://arxiv.org/abs/1912.10000) ("Probability Calibration for Knowledge Graph Embedding Models", ICLR 2020) show that popular embeddings are uncalibrated. They fix this with Platt scaling or isotonic regression, using ground-truth negatives when available and synthetic corruptions otherwise. They stress that calibration needs a base rate of positives, stated or implied by the data. [Safavi, Koutra and Meij](https://arxiv.org/abs/2004.01168) ("Evaluating the Calibration of Knowledge Graph Embeddings for Trustworthy Link Prediction", EMNLP 2020) find that these techniques work in a closed-world evaluation and much less well in an open-world one, where an unobserved triple is unlabeled and not false. The movie graph is the open-world case.

**What the code does.** It does not fit probabilities. It thresholds a score gap on dev data (`calibrate()`), and its own docstring calls the scores "ranks of evidence, not probabilities."

1. *Score.* For each query, the best alternative to the observed triple (or the best candidate, for a missing slot) is compared by a robust gap: the difference of median/MAD z-scores within the query. For a missing slot the gap is the best candidate's z-score. The gap is not comparable across kinds or predicates.
2. *Proposal kinds.* There are five: `missing`, `object`, `predicate`, `flagged_object`, `flagged_predicate`. A *flagged* observed link takes part in a violation the expanded validator finds in the damaged graph. Flagged links get their own thresholds.
3. *Dev labels.* A dev proposal is correct if it equals the original triple that an injected edit removed or overwrote. All other proposals count as false on dev, including real but unrecorded links, so dev precision is conservative on that point.
4. *Threshold.* Sort the dev proposals of a kind by gap. Choose the cut that maximizes correct minus false proposals (`2 * correct - count`) among cuts whose prefix precision is at least `--min-precision` (default 0.5) and whose net is positive. Cuts fall only between distinct gap values, so tied gaps are never split. The threshold is the gap at the cut. If no cut qualifies the kind is disabled and its proposals never reach the solver. `diagnose()` includes prefixes that split tied gaps, so its best precision can exceed the precision of any allowed cut.
5. *Frozen use.* Thresholds are computed on the calibration split only, written to `config.json`, then applied to every case, test included. A proposal with gap at or above its kind's threshold is accepted at a flat cost of -1 for every accepted proposal. The flat cost makes one confident replacement cheaper than keeping the observed triple (0) but never able to pay for deleting an intact triple (+2). Costs are relative to keeping an observed triple or leaving a slot absent, both 0. Each observed triple keeps only its accepted proposal with the largest margin over threshold, and an addition that duplicates a replacement target is dropped.

**Limits on what this can promise.**

- *Small dev sets.* With the defaults, `film_100` has 4 calibration seeds × 5 edits = 20 positives per damage kind. Thresholds fitted on about 20 positives are noisy, and `flagged_*` kinds have fewer. `film_1k` has 80.
- *Selected on the data it is scored on.* Dev precision at the chosen cut is optimistic, since the cut was picked to look good there. The test split is the estimate to report.
- *Base-rate shift.* The dev edits are three injector kinds at a fixed rate. A real graph has a different mix and rate of errors, so a threshold that holds `min_precision` on dev gives no guarantee elsewhere.
- *Synthetic is not natural.* The reference has 33 natural validator findings in the original `film_100`. The injected errors may be easier or harder than natural ones.
- *One-to-many predicates.* TransE separates several true objects less sharply for `starring` and `writer`. A global threshold per kind trades recall on those predicates for precision overall.
- *A precision ceiling.* A threshold cannot raise recall without lowering precision. Report the precision–coverage curve, not a single operating point. `diagnose()` gives only the best prefix.
- *Not probabilities.* A reliability diagram, Brier score and expected calibration error ([Guo et al., 2017](https://arxiv.org/abs/1706.04599)) need calibrated probabilities. Adding a Platt or isotonic step on the dev gaps would be a separate change, and the open-world caveat from Safavi et al. would apply to it.

## 7. No gold leakage, the validator, and add versus no-add

### No gold leakage

| Component | Reads | Does not read |
|---|---|---|
| Scorers (`graph_baseline`, `transe`) | The damaged graph, or folds of it | The reference, the edit list, the fold's held links when scoring them |
| Candidate lists, `flagged` set | The damaged graph and the ontology | The reference |
| Threshold fitting | Dev proposals labeled by the dev edit list | Any test case |
| Solvers and validator | The damaged graph, the ontology, the accepted proposals | The reference |
| Grading, damage creation | The reference and the edit list | |

Reference-derived inputs to disclose, none of which reach the scorers' per-link evidence:

- *Which predicates are eligible* (at least 20 reference links), which is metadata about the dataset.
- *The film split and the recoverable-credit selection*, which decide where damage is placed.
- *The oracle scorer* used in the tests exists only to check the pipeline and is not a benchmark arm.

In the existing benchmark, `reference_lookup` evidence is derived from the reference and is a conditional result. The TransE benchmark has no such evidence arm and should stay graph-only. If lookup evidence is ever added, report it separately.

### Triple validator

Proposals do not become edits unless they pass the expanded ontology validator, in `predicted_repairs.py`:

1. Pairs of triples that the validator finds incompatible are computed over the fixed triples plus every candidate, so a candidate cannot be chosen alongside a triple it conflicts with. The rules include endpoint types and disjoint types.
2. A candidate already present in the graph is dropped, and two variables cannot select the same output triple.
3. A prediction alone cannot make an intact triple editable. Only an observed triple with a proposal, or one in an existing violation, gets a variable.
4. After solving, the repaired graph is rebuilt and validated again. A remaining violation raises an error.

The tests also check that additions to a functional property exclude each other and that additions to a multi-valued property coexist.

### Add versus no-add

Each slot defaults to "no-add" at cost 0. A missing-slot proposal is added only when its kind has a threshold and its gap reaches it, and then the solver decides with the validator. A valid add does not conflict with other values of a multi-valued predicate, so the score, the validator, and the costs decide, not exclusion. For an observed triple the choices are keep (0), delete (2, the default `delete_cost`), or its single best above-threshold alternative at a negative cost. `edit_audit.csv` records, for every injected edit, whether the original was in the candidate list, its oracle rank and whether the frozen threshold fired. The benchmark does not record how often "no-add" held back a true link outside the injected edits.

### What counts as ground truth

| Label | Meaning and where it appears |
|---|---|
| **Genuine, injected** | The triple equals the original that the injector removed or overwrote. Used for `recovered_*`, the oracle rank, and dev labels. It is true about the experiment, not about the world. |
| **Reference-true addition** | An added triple that is in the reference. Because the damaged graph already holds every other reference fact, these are restored injected originals. |
| **Reference-absent addition** | An added triple the reference lacks. The grader counts it as `false_additions`, but it may be a wrong link or a true link the reference does not record. Treat `addition_precision` as a lower bound. |
| **Rule-rejected** | The validator excludes it. This shows an ontology violation, not falsehood. |

The reference is the KGI-Bench integration target derived from DBpedia, and it is neither complete nor audited. Telling wrong additions from unrecorded true ones needs independent evidence. The repository's [external credit evidence](../data/external_credit_evidence.nt) shows the form such evidence takes, with a source per edit. No manual audit of reference-absent additions was done, so every false addition below is an automatic count.

**Metric boundaries.** Hits@1/5/10 use a *pessimistic* rank (ties count against the target) over a *capped candidate list*, up to 250 objects for an object query or the other predicates for a predicate query. They are not comparable to full-ranking filtered Hits@k in the literature, and [Berrendorf et al.](https://arxiv.org/abs/2002.06914) show such scores are hard to compare across datasets. For the predicate query, chance is about one in seven (`film_100`) or one in eight (`film_1k`), so read it against that. MRR is not computed. `in_candidates` is candidate recall, and `in_vocabulary` is the share of targets whose entities and relation the model has seen.

## 8. Environment

PyKEEN 1.11.0 and PyTorch 2.8.0 were tested on macOS arm64 with Python 3.9.6. From a repository checkout with the [benchmark data installed](../README.md#dataset-provenance), use the existing virtual environment or create a separate one for PyTorch.

```sh
.venv/bin/python -m pip install -r requirements.txt -r requirements-transe.txt
.venv/bin/python -m unittest discover -v
```

`benchmark_transe.py --help` lists the dataset, seed, masking fold, epoch, and precision-floor options. Choose a fresh output directory for each run.

## 9. Results

Test seeds are 4–9 (6 cases per dataset), so `film_100` has 90 test edits (30 per damage kind) and `film_1k` has 360 (120 per kind). The results were checked against the per-case and per-edit records. [Summary](../data/benchmark/transE-generalized-v1/summary.csv) · [Configuration](../data/benchmark/transE-generalized-v1/config.json) · [Per-predicate metrics](../data/benchmark/transE-generalized-v1/predicate.csv) · [Per-case runs](../data/benchmark/transE-generalized-v1/runs.csv) · [Per-edit audit](../data/benchmark/transE-generalized-v1/edit_audit.csv)

**Reproduce.** The defaults match the saved run: 100 epochs, dimension 64, 5 folds, calibration seeds 0–3, test seeds 4–9, precision floor 0.5, 5 edits per kind on `film_100` and 20 on `film_1k`. Choose an output directory that does not exist.

```sh
.venv/bin/python benchmark_transe.py --output data/benchmark/transE-generalized-rerun
```

Exact repeats were not tested. Numbers on other hardware or library versions may differ.

### Two ways to read the ranking

- **Held-out oracle slot.** The grader knows which slot was damaged and reads the rank of the original in that slot's query. Observed links are scored by a model that did not train on them, and missing slots by the full model. `oracle_hits@k` is the share of all injected edits whose original ranks within `k`, so candidate recall bounds it. Ties count against the target.
- **Autonomous edit.** The pipeline must find damaged slots itself. A slot only becomes an edit if its gap clears the frozen threshold and the solver accepts it under the validator. `detected_hits@k` adds the threshold to the oracle rank, and `recovered` counts originals that are back in the repaired graph with the injected triple gone.

### Dev thresholds and decision calibration

Thresholds are score-gap cutoffs. They were chosen to balance correct and false proposals on dev, and they are not probabilities ([§6](#6-calibrating-decisions-on-dev-corruptions)). Cells show the threshold, then dev correct/proposals and the best prefix precision from `diagnose()`. "off" means no cut reached 0.5 precision with positive net.

| Kind | `film_100` graph | `film_100` TransE | `film_1k` graph | `film_1k` TransE |
|---|---|---|---|---|
| `missing` | off (2/2,492, 0.003) | off (2/2,492, 0.014) | off (10/28,544, 0.001) | off (6/28,544, 0.004) |
| `object` | off (2/4,386, 0.001) | off (4/4,386, 0.001) | off (12/45,881, 0.000) | off (8/45,881, 0.002) |
| `predicate` | off (6/4,386, 1.0 at 1) | off (3/4,386, 0.007) | off (38/45,881, 0.167) | off (13/45,881, 0.003) |
| `flagged_object` | off (1/58, 0.125) | off (1/58, 0.333) | off (0/363, 0.0) | off (0/363, 0.0) |
| `flagged_predicate` | **3.0** (9/58, 1.0 at 1) | **4.81** (5/58, 1.0 at 1) | **7.0** (28/363, 0.643) | off (11/363, 0.081) |

Only `flagged_predicate` is enabled. No missing-slot or wrong-object proposals reached the solver. TransE has no enabled kind on `film_1k`, so its repair there equals the validator alone.

### Ranking and coverage by damage family (test split)

Cells are the share of all injected edits for TransE and the graph heuristic (`T / G`). `in_candidates` is candidate recall, which is the same for both scorers because candidates come from the damaged graph. The predicate query has 7 (`film_100`) or 8 (`film_1k`) options, so chance Hits@1 is roughly 14% or 12.5%. Object and missing queries rank up to 250 candidates.

| Dataset | Family | Edits | In candidates | Oracle Hits@1 | Oracle Hits@5 | Oracle Hits@10 | Detected Hits@1 |
|---|---|---:|---:|---|---|---|---|
| `film_100` | `missing` | 30 | 73.3% | 10.0 / 16.7 | 23.3 / 26.7 | 26.7 / 26.7 | 0 / 0 |
| `film_100` | `wrong_object` | 30 | 60.0% | 10.0 / 3.3 | 13.3 / 13.3 | 16.7 / 16.7 | 0 / 0 |
| `film_100` | `wrong_predicate` | 30 | 100% | 6.7 / 70.0 | 83.3 / 86.7 | 100 / 100 | 0 / 30.0 |
| `film_1k` | `missing` | 120 | 58.3% | 13.3 / 10.8 | 19.2 / 26.7 | 25.8 / 35.0 | 0 / 0 |
| `film_1k` | `wrong_object` | 120 | 58.3% | 9.2 / 12.5 | 20.8 / 25.8 | 25.8 / 36.7 | 0 / 0 |
| `film_1k` | `wrong_predicate` | 120 | 100% | 23.3 / 65.0 | 80.8 / 74.2 | 100 / 100 | 0 / 21.7 |

Reading the table:

- **Candidate recall caps object-level ranking.** 27–42% of originals for `missing` and `wrong_object` are outside the 250-object list, so both scorers miss them whatever the model learns.
- **Object rankings vary with the metric.** TransE sometimes leads at Hits@1. On `film_1k` the heuristic leads at Hits@10 for both object families.
- **Predicate queries separate the scorers.** The heuristic puts the original first in 65–70% of cases. TransE is below chance on `film_100` at Hits@1 (2 of 30) and above chance on `film_1k` (23.3%). At Hits@5 it reaches 83.3% and 80.8%, close to or above the heuristic.
- **Detection is where TransE stops.** A TransE ranking of 23.3% at Hits@1 on `film_1k` never becomes an enabled threshold, so its detected Hits@1 is zero. The heuristic's detected Hits@1 of 30.0% and 21.7% come only from validator-flagged links.

### Repair outcomes (test split)

Solvers are `greedy` and `csp`. `deletion_only` never adds, recovers 0 edits and loses 0 intact reference facts for every arm and dataset. It removes 14 corrupt triples on `film_100` and 52 on `film_1k`, which the validator alone also removes. "Added" is true/false against the reference, and a false addition is reference-absent, so it may be an unrecorded true link ([§7](#what-counts-as-ground-truth)). "Intact lost" counts reference facts that were not injected originals and were deleted.

| Dataset | Arm | Solver | Recovered / edits | Added (true / false) | Intact lost |
|---|---|---|---:|---:|---:|
| `film_100` | validator | `csp` | 0 / 90 | 0 (0 / 0) | 0 |
| `film_100` | validator | `greedy` | 0 / 90 | 0 (0 / 0) | 25 |
| `film_100` | graph heuristic | `csp` | **9 / 90** | 14 (9 / 5) | 1 |
| `film_100` | graph heuristic | `greedy` | 5 / 90 | 15 (5 / 10) | 25 |
| `film_100` | TransE | `csp` | 0 / 90 | 3 (0 / 3) | 0 |
| `film_100` | TransE | `greedy` | 0 / 90 | 3 (0 / 3) | 0 |
| `film_1k` | validator | `csp` | 0 / 360 | 0 (0 / 0) | 0 |
| `film_1k` | validator | `greedy` | 0 / 360 | 0 (0 / 0) | 64 |
| `film_1k` | graph heuristic | `csp` | **26 / 360** | 35 (26 / 9) | 3 |
| `film_1k` | graph heuristic | `greedy` | 23 / 360 | 35 (23 / 12) | 42 |
| `film_1k` | TransE | `csp` | 0 / 360 | 0 (0 / 0) | 0 |
| `film_1k` | TransE | `greedy` | 0 / 360 | 0 (0 / 0) | 64 |

- **Zero recovery for TransE.** It recovers 0 of 450 test edits across both datasets. On `film_1k` it proposes nothing because no kind is enabled. On `film_100` it accepts 6 replacements, and the solvers add 3 triples that the reference lacks, none of them an injected original.
- **The heuristic's gains are all `wrong_predicate`.** It recovers 9/30 (`film_100`) and 26/120 (`film_1k`) of those edits and 0 of the other families. `csp` recovers 10.0% and 7.2% of all test edits. Per-seed `csp` recoveries range 0–3 of 15 on `film_100` and 2–6 of 60 on `film_1k`, so the seed spread is large against the means.
- **Addition precision is a lower bound.** The heuristic's `csp` precision is 64.3% (`film_100`) and 74.3% (`film_1k`). On the calibration split, which the thresholds were fitted on, it is 90.0% and 85.7%. The `film_100` test figure rests on 14 additions.
- **Solver choice matters for intact facts.** `greedy` deletes many intact reference facts, even with no proposals (25 and 64 for the validator alone). `csp` keeps the loss at 0–3. The validator never recovers an original and removes only injected triples under `csp`.
- **Clean controls.** All 18 control runs (two datasets, three arms, three solvers) accepted 0 proposals, added 0 triples, removed 0 triples and left 0 violations.
- **Calibration split.** The heuristic's `csp` recovers 9/60 on `film_100` and 24/240 on `film_1k`, TransE 1/60 and 0/240. These are in-sample.

### Cost

Median per case on the test split (`runs.csv`). TransE training covers all six models of a case.

| Dataset | Arm | Training | Scoring | Solver (`csp`) |
|---|---|---:|---:|---:|
| `film_100` | TransE | 9.1 s | 0.6 s | 0.3 ms |
| `film_100` | graph heuristic | 0.4 s | 0.7 s | 0.3 ms |
| `film_1k` | TransE | 92.2 s | 16.3 s | 3.4 ms |
| `film_1k` | graph heuristic | 4.4 s | 19.5 s | 3.5 ms |

### Limitations

- **Source and scope.** The reference is the KGI-Bench integration target derived from DBpedia, and the damage is injected in three synthetic kinds on credit predicates only. `film_100` covers 7 predicates and `film_1k` covers 8. The results do not describe natural errors, other predicates or other ontologies.
- **Selected credits.** Edits come from credits whose object is also credited on another film (11.2% of `film_100` credits and 39.3% of `film_1k` credits). The results describe that subset only.
- **Candidate selection.** The near-film and popular-role pools, with a 250-object cap, omit 27–42% of the original objects from ranking. The run did not isolate the effect of the cap from how the pools were built.
- **Small samples and repeated originals.** `film_100` has 90 test edits from 43 distinct originals. The seeds share a reference graph and can damage the same fact, so the 90 edits are not independent observations.
- **Ties.** Hits@k counts ties against the target. Scorers with tied scores, such as the heuristic's count-based ones, can look worse than they are.
- **Thresholds.** One precision floor (0.5), one TransE configuration and no tuning. Thresholds fitted on 20 (`film_100`) or 80 (`film_1k`) positives per kind are noisy, and a different floor or a Platt-style probability step could enable other kinds.
- **Evaluation scope.** Metrics use the capped candidate list and a pessimistic rank. They do not compare with full-ranking filtered Hits@k in the literature ([§7](#what-counts-as-ground-truth)).

## References

- Bordes, Usunier, García-Durán, Weston, Yakhnenko. [Translating Embeddings for Modeling Multi-relational Data](https://proceedings.neurips.cc/paper/5071-translating-embeddings-for-modeling-multi-rela). NIPS 2013, pp. 2787–2795.
- Ali, Berrendorf, Hoyt, Vermue, Sharifzadeh, Tresp, Lehmann. [PyKEEN 1.0: A Python Library for Training and Evaluating Knowledge Graph Embeddings](https://jmlr.org/papers/v22/20-825.html). JMLR 22(82), 2021. PyKEEN [TransE](https://pykeen.readthedocs.io/en/stable/api/pykeen.models.TransE.html), [BasicNegativeSampler](https://pykeen.readthedocs.io/en/stable/api/pykeen.sampling.BasicNegativeSampler.html) and [PseudoTypedNegativeSampler](https://pykeen.readthedocs.io/en/stable/api/pykeen.sampling.PseudoTypedNegativeSampler.html) documentation.
- Kotnis, Nastase. [Analysis of the Impact of Negative Sampling on Link Prediction in Knowledge Graphs](https://arxiv.org/abs/1708.06816). 2017.
- Tabacof, Costabello. [Probability Calibration for Knowledge Graph Embedding Models](https://arxiv.org/abs/1912.10000). ICLR 2020.
- Safavi, Koutra, Meij. [Evaluating the Calibration of Knowledge Graph Embeddings for Trustworthy Link Prediction](https://arxiv.org/abs/2004.01168). EMNLP 2020.
- Guo, Pleiss, Sun, Weinberger. [On Calibration of Modern Neural Networks](https://arxiv.org/abs/1706.04599). ICML 2017.
- Berrendorf, Faerman, Vermue, Tresp. [On the Ambiguity of Rank-Based Evaluation of Entity Alignment or Link Prediction Methods](https://arxiv.org/abs/2002.06914). 2020.
- Yang et al. [DistMult](https://arxiv.org/abs/1412.6575), 2015. Trouillon et al. [ComplEx](https://arxiv.org/abs/1606.06357), 2016. Sun et al. [RotatE](https://arxiv.org/abs/1902.10197), 2019.
