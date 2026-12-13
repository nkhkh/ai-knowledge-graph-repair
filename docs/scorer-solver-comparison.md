# Scorer and solver comparison

This experiment asks two separate questions in one benchmark run:

1. **Which scorer suggests better repairs?** Each scorer works alone, using only the damaged graph.
2. **Is our CSP solver exact and fast enough?** We compare it with Google OR-Tools CP-SAT. Both solvers get the same repair model.

Run it with `benchmark_scorers.py`. The code reuses the error injection, candidate lists, masking, calibration and grading from the [TransE benchmark](transe-repair.md) and the [hybrid benchmark](hybrid-repair.md).

## 1. What is compared

| Scorer | Kind | Source |
|---|---|---|
| `validate` | No suggestions; the validator only. This is the floor. | existing |
| `graph_baseline` | Counting: how often a person has had a role | existing (`benchmark_transe.py`) |
| `improved_graph` | Counting with co-credit support | existing (`hybrid_suggestions.py`) |
| `transe` | Embedding (PyKEEN) | existing |
| `distmult` | Embedding (PyKEEN) | new |
| `complex` | Embedding (PyKEEN) | new |
| `tucker` | Embedding (PyKEEN) | new, `film_100` only |
| `anyburl` | Rule learning (AnyBURL 23-1x, Java) | new (`anyburl_scorer.py`) |

Each scorer's suggestions go through four solvers: `deletion_only`, `greedy`, `csp` (ours) and `cpsat`.

## 2. Fairness rules

- **Same data for every scorer.** The damaged graphs and seeds are shared: seeds 0–3 tune the thresholds and seeds 4–9 are the test split.
- **Same candidates and masking.** Every scorer gets the same candidate list of up to 250, and the same 5-fold masking, so no scorer ever sees the credit it judges.
- **Same costs.** The flat costs are unchanged: accept −1, keep 0, delete +2. The threshold calibration is unchanged too, with a minimum precision of 0.5.
- **Untuned embeddings.** They use dimension 64, 100 epochs, Adam with learning rate 0.01, and 4 negatives per positive. TransE keeps its margin loss; the others use PyKEEN's default loss.
- **AnyBURL** learns rules for 30 s per fold. It has no random seed.
- **No outside data.** Nothing is pre-trained and no lookups are used, so every model learns from the damaged graph only.
- **Same model for both solvers.** CSP and CP-SAT get the same domains, costs and clash pairs, and each output triple can be claimed only once. CP-SAT runs single-threaded with a 10 s limit. A run fails if the two solvers ever disagree on cost.

## 3. Results on `film_100` (test seeds 4–9, 90 injected errors)

### Repair quality (CSP)

| Scorer | Recovered | Wrong relationship | Wrong person | Missing | False additions | Correct facts lost |
|---|---:|---:|---:|---:|---:|---:|
| validate | 0 | 0 | 0 | 0 | 0 | 0 |
| graph_baseline | 9 | 9 | 0 | 0 | 5 | 1 |
| **improved_graph** | **14** | 14 | 0 | 0 | 2 | 2 |
| transe | 0 | 0 | 0 | 0 | 2 | 0 |
| distmult | 0 | 0 | 0 | 0 | 0 | 0 |
| complex | 0 | 0 | 0 | 0 | 0 | 0 |
| tucker | 0 | 0 | 0 | 0 | 0 | 0 |
| anyburl | 4 | 4 | 0 | 0 | 3 | 1 |

### Ranking quality (correct answer ranked first, oracle position)

| Scorer | Missing | Wrong person | Wrong relationship |
|---|---:|---:|---:|
| graph_baseline | 0.17 | 0.03 | **0.70** |
| transe | 0.10 | 0.10 | 0.17 |
| distmult | 0.10 | 0.10 | 0.10 |
| complex | 0.00 | 0.00 | 0.03 |
| tucker | 0.03 | 0.00 | 0.07 |
| anyburl | **0.20** | 0.10 | 0.43 |

### CSP vs CP-SAT

| | Value |
|---|---|
| Case–scorer pairs compared | 84 |
| Same optimal cost | 84 / 84 |
| Same recovered triples | 84 / 84 |
| CP-SAT proved optimal | 84 / 84 |
| Median solve time, CSP | 0.3–0.6 ms |
| Median solve time, CP-SAT | 2.5–3.8 ms |

### Training time per case (median)

| Scorer | Seconds |
|---|---:|
| transe | 16 |
| distmult | 17 |
| complex | 31 |
| anyburl | 197 |
| tucker | 404 |

## 4. Results on `film_1k` (test seeds 4–9, 360 injected errors)

TuckER is excluded: at 404 s per case on `film_100`, it would need about 11 hours on `film_1k`, and it recovered nothing on `film_100`.

### Repair quality (CSP)

| Scorer | Recovered | Wrong relationship | Wrong person | Missing | False additions | Correct facts lost |
|---|---:|---:|---:|---:|---:|---:|
| validate | 0 | 0 | 0 | 0 | 0 | 0 |
| graph_baseline | 26 | 26 | 0 | 0 | 9 | 3 |
| **improved_graph** | **32** | 32 | 0 | 0 | 3 | 0 |
| transe | 0 | 0 | 0 | 0 | 0 | 0 |
| distmult | 0 | 0 | 0 | 0 | 0 | 0 |
| complex | 0 | 0 | 0 | 0 | 0 | 0 |
| anyburl | 0 | 0 | 0 | 0 | 0 | 0 |

The counting scorers match the earlier [TransE](transe-repair.md) and [hybrid](hybrid-repair.md) runs (26 and 32).

### Ranking quality (correct answer ranked first, oracle position)

| Scorer | Missing | Wrong person | Wrong relationship |
|---|---:|---:|---:|
| graph_baseline | 0.11 | 0.13 | **0.65** |
| anyburl | **0.23** | **0.19** | 0.55 |
| distmult | 0.19 | 0.18 | 0.34 |
| transe | 0.14 | 0.04 | 0.24 |
| complex | 0.14 | 0.10 | 0.01 |

### Why the learned scorers recover nothing

Calibration needs precision of at least 0.5 on seeds 0–3 before a proposal kind is switched on. On `film_1k`:

- **AnyBURL** came closest. Its best precision on validator-flagged wrong relationships was 0.45 (19 correct among its top 42), just under the floor, so every AnyBURL proposal was switched off.
- **DistMult** passed only at its single top flagged proposal (precision 1.0 at 1). That threshold accepted nothing on the test seeds.
- **TransE and ComplEx** never reached 0.5 for any kind.

### CSP vs CP-SAT

| | Value |
|---|---|
| Case–scorer pairs compared | 73 |
| Same optimal cost | 73 / 73 |
| Same recovered triples | 73 / 73 |
| CP-SAT proved optimal | 73 / 73 |
| Median solve time, CSP | 3.3–4.8 ms |
| Median solve time, CP-SAT | 11.5–15.7 ms |

### Training time per case (median)

| Scorer | Seconds |
|---|---:|
| transe | 166 |
| distmult | 202 |
| anyburl | 205 |
| complex | 388 |

## 5. What the results mean

- **The counting scorers are still the best.** `improved_graph` recovers the most errors on both datasets (14 and 32), and AnyBURL is the only learned scorer that recovers any (4 on `film_100`). Every recovery is a wrong-relationship error.
- **On the bigger graph, the learned scorers rank better, but that doesn't turn into repairs.** On `film_1k`, AnyBURL ranks the correct answer first more often than the counting baseline for missing credits (0.23 vs 0.11) and wrong people (0.19 vs 0.13). DistMult is close behind. A better ranking alone is not enough: a proposal must also be confident enough to pass the precision floor.
- **AnyBURL is the strongest learned scorer.** It ranks best among the learned scorers on both datasets, and on `film_1k` it was 0.05 below the precision floor.
- **A different embedding doesn't fix TransE's problem.** DistMult ranks better than TransE on `film_1k`, but none of the embeddings recover anything, and ComplEx and TuckER rank worse.
- **The thresholds are the bottleneck.** The flat accept/reject threshold throws away rankings that are often right. Section 6 tests replacing it with plausibility-based costs.
- **Our CSP is exact.** CP-SAT reached the same optimal cost in all 157 case–scorer pairs and proved it. Our CSP is about 3–6× faster on these components, because CP-SAT pays a fixed cost to build each model.
- **Greedy is not safe.** With the same suggestions, greedy lost 25 correct facts on `film_100` and 64 on `film_1k` (42 with `graph_baseline`), while the CSP lost at most 3.

## 6. Plausibility-based costs (replay from saved scores)

The run above was repeated once with every scored suggestion saved (`scores-<dataset>.pkl.gz`, gitignored). [replay_costs.py](../replay_costs.py) then re-decides those same suggestions under four policies, with no retraining, and solves each case with the CSP:

- **A. Threshold 0.5:** the current method. The replay checks that it reproduces the saved run row by row, and stops if it doesn't.
- **B. Soft costs:** no on/off threshold. A logistic regression fitted on calibration seeds 0–3 turns each suggestion's score into a probability *p* of being correct, for each scorer and kind of suggestion. A suggestion is offered to the CSP only if *p* > 0.5, with a gain of round(100·(2*p*−1)). The keep/delete costs are scaled by 100 to match.
- **C. AnyBURL + graph_baseline combined:** like B, but the probability comes from both scorers' scores and whether they agree.
- **D. Threshold 0.45 and 0.4:** a sensitivity check on the precision floor. It is chosen after seeing the results, so it is not a fair method.

Results on the test seeds (recovered / false additions / correct facts lost):

| Scorer | `film_100` A. 0.5 | `film_100` B. soft | `film_1k` A. 0.5 | `film_1k` B. soft |
|---|---|---|---|---|
| graph_baseline | 9 / 5 / 1 | 7 / 1 / 0 | 26 / 9 / 3 | 22 / 6 / 0 |
| improved_graph | 14 / 2 / 2 | 12 / 0 / 0 | 32 / 3 / 0 | **37** / 13 / 1 |
| anyburl | 5 / 9 / 7 | 2 / 7 / 6 | 0 / 0 / 0 | **5** / 4 / 1 |
| anyburl + graph_baseline (C) | – | 6 / 7 / 5 | – | 17 / 5 / 2 |
| transe | 0 / 2 / 0 | 0 / 2 / 1 | 0 / 0 / 0 | 0 / 0 / 0 |
| distmult | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 1 / 0 |
| complex | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |

D (thresholds 0.45 and 0.4) gave exactly the same numbers as A for every scorer on both datasets, so lowering the floor alone changes nothing.

What this shows:

- **Soft costs let AnyBURL make repairs on `film_1k`.** It goes from 0 to 5, all wrong-relationship errors. No threshold, even 0.4, did this, because a threshold is set per kind of suggestion, while soft costs judge each suggestion by its own score.
- **For the counting scorers it is a trade.** On `film_1k`, `improved_graph` recovers 5 more (37 vs 32) but adds 10 more false facts. `graph_baseline` recovers 4 fewer but loses no correct facts. On `film_100`, soft costs are strictly more cautious.
- **Combining AnyBURL with the counting baseline does not beat the counting baseline alone** (17 vs 22 on `film_1k`, 6 vs 7 on `film_100`).
  On `film_1k` test seeds, for flagged role changes (where every fix comes from), the combined model accepted only suggestions both scorers agreed on: 29, of which 17 were correct. It rejected every suggestion only one scorer made, because on the calibration seeds those were rarely right (5% for counting-only, 2% for AnyBURL-only). That also dropped the 5 correct fixes the counting scorer makes where AnyBURL picks a different role. AnyBURL adds almost no correct role changes the counting scorer misses, so agreement makes the repairs more precise (59% vs 47% of accepted suggestions) but fewer.
- **The embeddings stay at 0 under every policy.** Their scores carry too little signal for any cost model to use.
- **Every recovery is still a wrong-relationship error.** Missing credits and wrong people are limited by the candidate list, not by the costs.

The AnyBURL numbers here come from a new AnyBURL run (it has no random seed). That is why it recovers 5 on `film_100` here and 4 in Section 3. All policies in this section use the same saved run, so they compare fairly with each other.

## 7. Limitations

- There is one run per seed, and there are only 6 test seeds per dataset. Differences of a few triples are within noise, especially on `film_100` (90 errors).
- TuckER was run on `film_100` only.
- The embeddings and AnyBURL use fixed, untuned settings.
- The real components are small, so this run cannot show where exact search becomes slow. That would need synthetic dense components.
- AnyBURL filters the triples it was trained on out of its rankings. Masking keeps the judged credit out of training, so this does not affect scoring held-out credits.

## 8. Reproduce

```
pip install -r requirements.txt -r requirements-transe.txt -r requirements-solvers.txt
python benchmark_scorers.py --datasets film_100 --output data/benchmark/scorers-solvers-v1-film_100
python benchmark_scorers.py --datasets film_1k --scorers graph_baseline transe distmult complex anyburl improved_graph --output data/benchmark/scorers-solvers-v1-film_1k
```

Java 8 or newer is needed for AnyBURL. The jar is in [tools/anyburl/](../tools/anyburl/) under its BSD-3 license.

To replay the saved scores under the cost policies of Section 6:

```
python benchmark_scorers.py --datasets film_1k --scorers graph_baseline transe distmult complex anyburl improved_graph --output data/benchmark/scorers-solvers-saved-film_1k
python replay_costs.py data/benchmark/scorers-solvers-saved-film_1k --dataset film_1k --output data/benchmark/cost-replay-film_1k
```

Only replay score files written by this benchmark: they are Python pickles, and loading a pickle can run code. The saved score files of this run are not in git (27 MB). Download them from Zenodo (<https://zenodo.org/records/25150799>), place each in its folder above, and check them before replaying:

```
0862ce7a6108bdc22f00ecc9fe247beac0cae9b6a4918f8ba2456aa064c4f262  data/benchmark/scorers-solvers-saved-film_100/scores-film_100.pkl.gz
4b9fae0770186b3c2e978078e902e5dd34245e84f89c71748f18a5afd46e9f7f  data/benchmark/scorers-solvers-saved-film_1k/scores-film_1k.pkl.gz
```

Check with `sha256sum -c` on the lines above, saved to a file. Don't load a file whose checksum differs.
