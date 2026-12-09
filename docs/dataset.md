# The movie knowledge graph

The project uses the final-stage reference graphs from KGI-Bench-Movie v1.2.0. The benchmark authors derived the reference from DBpedia to evaluate integration pipelines. We use its asserted facts and ontology to study a narrower question about repairing inconsistencies. [Dataset release](https://doi.org/10.5281/zenodo.20591150), [Benchmark paper](https://arxiv.org/html/2605.22304v1#S5)

## How to read a triple

A triple contains a subject, a predicate, and an object. The node identifiers in the data are IRIs such as `http://kg.org/resource/741…`. A separate `rdfs:label` triple gives a readable name. Different entities can share a label, so joins and repair decisions use IRIs.

The following assertions appear in `film_100`. This view uses labels in place of identifiers and short names for predicates:

| Subject | Predicate | Object |
|---|---|---|
| House Party 2 | `rdf:type` | `Film` |
| House Party 2 | `starring` | Full Force |
| Full Force | `rdf:type` | `Person` |
| Full Force | `rdf:type` | `Company` |
| Major Dundee | `runtime` | `7380.0` as `xsd:double` |

`starring` links two nodes. `runtime` stores a typed value. The data files use N-Triples. The ontology uses Turtle and declares the three core classes `Film`, `Person`, and `Company`, including their disjointness. It also declares, for example, that `starring` links a film to a person and that `runtime` is a functional property with range `xsd:double`. [Pinned ontology](https://github.com/ScaDS/KGI-Bench/blob/5d094603ee18331161c5e05770ccb7047420285a/benchmarks/kgi-bench-movie/ontology/movie-ontology.ttl)

## What is in the imported files

| Local dataset | Distinct triples | Predicates | Entities with disjoint core types | Films with several distinct numeric runtimes |
|---|---:|---:|---:|---:|
| `film_100` | 6,195 | 25 | 6 | 3 |
| `film_1k` | 54,427 | 25 | 45 | 14 |

These counts come from the imported cumulative files. The split names refer to the nominal benchmark sizes. Run `.venv/bin/python inspect_graph.py film_100 --explain --validate` or substitute `film_1k` for example assertions, counts, and validation evidence. The validator checks explicit disjoint types and explicit endpoint types on movie credits. It reports each conflicting pair of types, while the table counts affected entities. The runtime totals came from a one-off inspection.

## Cases worth opening first

- **A conflict shared by two rules.** `House Party 2 → starring → Full Force` conflicts with the explicit `Company` type on Full Force. Full Force also has a `Person` type, so the two type assertions violate disjointness. The same `Company` triple participates in both conflicts. This shows how a dataset can mix classifications for a group associated with a cast credit.
- **Several validly typed values.** The record for *Major Dundee* has runtimes of `7380.0`, `8160.0`, `9360.0`, and `16680.0`. The ontology’s functional runtime declaration flags that record. The graph leaves the appropriate cut unresolved. Runtime repair is outside the initial movie-credit experiments.
- **A legitimate multi-valued predicate.** *House Party 2* has director links to Doug McHenry and George Jackson. The ontology permits multiple director values, so both credits can coexist under the project rules.

The raw graphs serve as real examples of the rules. The benchmark reference is an integration target, and I found no labeled factual corrections or per-triple confidence scores in the released materials used here. The experiment will use a rule-consistent subset of these graphs and keep a separate record of synthetic edits. See the [experiment plan](experiments.md).
