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
- **The thresholds are the bottleneck.** The flat accept/reject threshold throws away rankings that are often right. This is exactly what plausibility-based costs, the next planned step, are meant to test.
- **Our CSP is exact.** CP-SAT reached the same optimal cost in all 157 case–scorer pairs and proved it. Our CSP is about 3–6× faster on these components, because CP-SAT pays a fixed cost to build each model.
- **Greedy is not safe.** With the same suggestions, greedy lost 25 correct facts on `film_100` and 64 on `film_1k` (42 with `graph_baseline`), while the CSP lost at most 3.

## 6. Limitations

- There is one run per seed, and there are only 6 test seeds per dataset. Differences of a few triples are within noise, especially on `film_100` (90 errors).
- TuckER was run on `film_100` only.
- The embeddings and AnyBURL use fixed, untuned settings.
- The real components are small, so this run cannot show where exact search becomes slow. That would need synthetic dense components.
- AnyBURL filters the triples it was trained on out of its rankings. Masking keeps the judged credit out of training, so this does not affect scoring held-out credits.

## 7. Reproduce

```
pip install -r requirements.txt -r requirements-transe.txt -r requirements-solvers.txt
python benchmark_scorers.py --datasets film_100 --output data/benchmark/scorers-solvers-v1-film_100
python benchmark_scorers.py --datasets film_1k --scorers graph_baseline transe distmult complex anyburl improved_graph --output data/benchmark/scorers-solvers-v1-film_1k
```

Java 8 or newer is needed for AnyBURL. The jar is in [tools/anyburl/](../tools/anyburl/) under its BSD-3 license.
