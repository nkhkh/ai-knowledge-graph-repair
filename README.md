# Lightweight Knowledge Graph Repair

An Applied AI project investigating whether joint constraint optimization restores damaged movie credits more accurately or at lower edit cost than greedy repair. Each editable triple may be kept, replaced with an evidence-supported correction, or deleted. The first experiments cover wrong credit relationships, wrong people, and conflicting entity types.

## Project guide

1. [Understand the movie graph](docs/dataset.md) through real triples, the ontology, and examples from the imported RDF.
2. [Follow a conflict through the repair system](docs/design.md) from rule checking to a minimum-cost repair decision.
3. [Read the experiment plan](docs/experiments.md) for reference preparation, error injection, baselines, and metrics.

The repository currently contains the RDF inspection command and the dataset setup. The guide describes the proposed validator, solvers, and experiments.

## Run the inspection

From the repository root, with Python 3.9 or newer:

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python inspect_graph.py film_100
python inspect_graph.py film_1k
```

The expected counts are 6,195 distinct triples for `film_100` and 54,427 for `film_1k`, with 25 predicates in each. The inspection parses the RDF and reports counts. Rule validation and repair are later milestones.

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
