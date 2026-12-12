# Lightweight Knowledge Graph Repair

An Applied AI project investigating whether joint constraint optimization restores damaged movie credits more accurately or at lower edit cost than greedy repair. Each editable triple may be kept, replaced with an evidence-supported correction, or deleted. The first experiments cover wrong credit relationships, wrong people, and conflicting entity types.

## Project guide

1. [Understand the movie graph](docs/dataset.md) through real triples, the ontology, and examples from the imported RDF.
2. [Follow a conflict through the repair system](docs/design.md) from rule checking to a minimum-cost repair decision.
3. [Walk through the CSP](docs/csp.md) using the seven editable triples from the pilot.
4. [Read the experiment plan](docs/experiments.md) for reference preparation, error injection, baselines, and metrics.
5. [Read the TransE methodology and results](docs/transe-repair.md) for embedding-based link completion, calibration, leakage rules, and the `film_100` and `film_1k` benchmark. Run it with `benchmark_transe.py` ([reproduction command](docs/transe-repair.md#9-results)).
6. [Read the hybrid repair guide](docs/hybrid-repair.md) for graph suggestions plus externally researched evidence through one CSP, the blind packet, and the replay. Run it with `benchmark_hybrid.py` ([reproduction command](docs/hybrid-repair.md#8-reproduce), [one-command GPT run](docs/hybrid-repair.md#10-gpt-researched-variants)).
7. [See how CSP repairs graphs when given the correct facts or actions](docs/hybrid-repair.md#12-controlled-test-with-known-corrections).
8. [Compare seven scorers and two solvers](docs/scorer-solver-comparison.md): TransE, DistMult, ComplEx, TuckER, AnyBURL and the counting scorers, each solved by our CSP and by OR-Tools CP-SAT. Run it with `benchmark_scorers.py`.

The repository contains the dataset setup, an inspection command with examples and validation, and a reproducible three-edit pilot. The pilot also includes three repair methods and an evaluator.

## Run the inspection

From the repository root, with Python 3.9 or newer:

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python inspect_graph.py film_100 --explain --validate
python inspect_graph.py film_1k
```

The expected counts are 6,195 distinct triples for `film_100` and 54,427 for `film_1k`, with 25 predicates in each. Add `--explain` to print example assertions or `--validate` to report disjoint explicit types and incompatible movie-credit endpoints. Validation reports the source graph's existing conflicts without editing the RDF. The command exits successfully when it completes the report, even if it finds conflicts.

## Validate against the movie ontology

```sh
python validate_ontology.py data/raw/film_100/data_agg.nt
```

This command reports explicit and inferred type conflicts, object and datatype range violations, and conflicting values for functional properties. See the [validator guide and results](docs/ontology-validation.md) for reproduction commands, source findings, and the scope of the validator.

## Generate the three-edit pilot

```sh
python prepare_pilot.py
```

The command writes `reference.nt`, `damaged.nt`, and `manifest.json` to `data/pilot/film_100/`. It validates the reference and checks the rule violations after each injection. Use `--output <new-directory>` to repeat the run alongside the existing files. The reference and manifest are for evaluation, so only supply `damaged.nt` to the repair code. See the [experiment plan](docs/experiments.md) for the exclusion policy and pilot edits.

## Compare pilot repairs

```sh
python compare_repairs.py
```

Run after generating the pilot. The comparison writes three repaired N-Triples graphs and a JSON report to `data/pilot/film_100-comparison/`. Use `--output <new-directory>` for a repeat. The repair code uses the damaged graph, ontology, and [curated pilot credits](data/pilot_credit_evidence.nt). The evaluator uses the clean reference and manifest. See the [pilot implementation](docs/design.md#pilot-implementation) for the algorithms and costs.

Use `--validator expanded` with a fresh output directory to apply the expanded movie ontology checks to all three repairs. The [CSP implementation guide](docs/csp.md#5-run-the-csp-with-the-expanded-validator) shows the command and explains how the comparison handles existing reference conflicts.

The [repair baselines guide](docs/repair-baselines.md) explains deletion-only and greedy repair, their research precedents, and the expanded comparison results.

## Run the multi-seed benchmark

```sh
python benchmark_repairs.py --output data/benchmark/film_100
```

The default run compares all three repair methods on 31 graphs under two evidence settings and writes aggregate and per-case reports. See the [benchmark procedure](docs/experiments.md#run-the-multi-seed-film_100-benchmark).

Use `--layout-pairs` to run the [matched dispersed and clustered experiment](docs/experiments.md#matched-dispersed-and-clustered-repairs) in a fresh output directory. Add `--external-evidence` to run the [source-cited lookup experiment](docs/experiments.md#small-external-credit-lookup-experiment) and save a per-edit audit.

Use `--dataset film_1k` and `--budgets` to repeat the benchmark on the larger graph. The [scale experiment](docs/experiments.md#scale-experiment-on-film_1k) gives the matched settings and saved results.

The [large-batch update benchmark](docs/experiments.md#larger-repair-batches-after-valid-updates) uses `stress_repairs.py` to test recovery and preservation after valid runtime updates.

## Project report

The first version of the project report is a marimo notebook that rebuilds every table and figure from the saved `data/benchmark/*/summary.csv` files and checks the numbers quoted in the text:

```sh
.venv/bin/marimo run notebooks/project_report.py
```

A static export is saved at [reports/project-report-v1.html](reports/project-report-v1.html). After rerunning benchmarks, regenerate it with `.venv/bin/marimo export html notebooks/project_report.py -o reports/project-report-v1.html -f`.

## Dataset provenance

Both N-Triples files are final-stage cumulative reference graphs (`split_3/kg/reference/data_agg.nt`) from the KGI-Bench-Movie [Zenodo release v1.2.0](https://doi.org/10.5281/zenodo.20591150), licensed CC BY 4.0. The Turtle ontology comes from [ScaDS/KGI-Bench at commit `5d09460`](https://github.com/ScaDS/KGI-Bench/blob/5d094603ee18331161c5e05770ccb7047420285a/benchmarks/kgi-bench-movie/ontology/movie-ontology.ttl).

The Git repository tracks provenance and checksums. The downloaded data and ontology live under `data/raw/` and `data/schema/` locally. For a fresh checkout, download `inc_movie_kg_datasets.tar.gz` (about 207 MB) from the versioned release and put it in the repository root temporarily. Then run:

```sh
mkdir -p data/raw/film_100 data/raw/film_1k data/schema
for size in film_100 film_1k; do
    member="datasets/$size/split_3/kg/reference/data_agg.nt"
    tar -xOf inc_movie_kg_datasets.tar.gz "$member" > "data/raw/$size/data_agg.nt" || exit 1
done
curl --fail --location \
    'https://raw.githubusercontent.com/ScaDS/KGI-Bench/5d094603ee18331161c5e05770ccb7047420285a/benchmarks/kgi-bench-movie/ontology/movie-ontology.ttl' \
    --output data/schema/movie-ontology.ttl
shasum -a 256 -c data/checksums.sha256
```

The archive can be moved out of the repository after verification.
