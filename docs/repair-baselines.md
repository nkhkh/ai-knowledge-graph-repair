# Deletion-only and greedy repair baselines

Run the movie pilot with the expanded ontology validator from the repository root after [generating the pilot](../README.md#generate-the-three-edit-pilot).

```sh
output_dir=$(mktemp -d)
.venv/bin/python compare_repairs.py --validator expanded --output "$output_dir/comparison"
for method in deletion_only greedy csp; do
    .venv/bin/python validate_ontology.py "$output_dir/comparison/$method.nt"
done
```

The comparison writes one graph per method and a shared `report.json`. In expanded mode, `run_repairs()` first calls the expanded validator on the damaged graph and uses the RDF triples behind each finding as witnesses. It also validates the union of fixed triples and all proposed replacements to discover conflicts that a replacement could introduce. After any method returns an assignment, `run_repairs()` rebuilds its graph and checks it with the same validator. A remaining finding aborts the comparison. [Comparison code](../compare_repairs.py) · [Validator rules](ontology-validation.md#rules-and-source-results)

## Deletion-only

`delete_only()` starts by assigning every editable triple to itself. It counts how many distinct remaining witness sets each triple appears in, deletes the triple with the highest count, and removes all witness sets that depended on that triple. Ties are resolved by RDF triple order. A one-triple finding such as a malformed date requires deleting that triple. With paired witnesses, deleting either triple breaks the conflict. The method chooses deletions from observed findings. The shared costs are applied afterward for reporting.

In the movie pilot, Bruce Willis’s `Company` type conflicts with his `Person` type and both of his cast credits. Deleting the `Company` assertion resolves all three conflicts. Deleting Charles Roven’s incorrect `production` credit also resolves a conflict, but his intended `producer` credit remains missing. The wrong director in *12 Monkeys* is a structurally valid `Person`, so the validator produces no finding that would prompt this baseline to remove that credit.

**Why include it?** It measures what ontology-driven conflict removal alone achieves. If a repair system improves on deletion-only, that improvement can come from proposing replacements, using external evidence, or choosing which conflicts to resolve together. This comparison alone cannot isolate the gain from exact search.

## Greedy with evidence

`greedy_repair()` starts with the fixed triples in `selected`. It visits editable triples in sorted RDF triple order. For each triple, it tries choices in ascending cost and commits to the first valid choice. A triple must be valid on its own, compatible with every triple in `selected`, and absent from `selected`. A selected replacement or retained triple is added to `selected`. A deletion adds nothing. Earlier choices are final, so ordering can affect the result.

For *12 Monkeys*, the curated Terry Gilliam credit costs 1, deleting the Doug McHenry credit costs 2, and keeping Doug McHenry costs 4. The validator permits the Terry Gilliam candidate, so greedy takes it. If a candidate were known as a `Company` through a fixed `production` relationship, the expanded validator would flag the candidate `director` credit as incompatible and greedy would move on to the next choice. [Baseline regression tests](../test_compare_repairs.py)

**Why include it?** Greedy and CSP receive identical editable triples, candidates, costs, and constraints. The difference is how they search. Greedy commits locally. CSP can backtrack and find a cheaper combination. Our small test shows why this matters. If greedy keeps a `Company` assertion first at cost 0, it must delete two conflicting cast credits for a total cost of 4. CSP can delete the type for 2 and keep both credits. Deletion-only also chooses the type in this example because it participates in both conflicts. [CSP walkthrough](csp.md#3-how-the-exact-search-runs)

## How these relate to published repair methods

These are project-specific implementations of established repair ideas. Use **deletion-only conflict counting** and **greedy candidate selection** as their names in the experiment. The benchmark is the dataset, injected errors, and evaluation protocol. The two methods are baselines within that benchmark.

- **Deletion-based repair** has a long history in database research. Chomicki and Marcinkowski study repairing relational integrity violations using tuple deletion. Our baseline borrows the deletion-only setup. Its highest-conflict-first rule is a heuristic and can remove more facts than necessary. [Minimal-Change Integrity Maintenance Using Tuple Deletions](https://arxiv.org/abs/cs/0212004)
- **Heuristic, cost-based repair** also has precedent. Bohannon and colleagues propose a heuristic for low-cost value modifications under relational constraints. Our greedy baseline uses the same broad idea of scoring possible changes and choosing heuristically, with its own candidate model and ordering. [A Cost-Based Model and Effective Heuristic for Repairing Constraints by Value Modification](https://homepages.inf.ed.ac.uk/wenfei/papers/sigmod05.pdf)
- **Constraint-driven RDF repair** is directly studied in the Semantic Web literature. Ahmetaj and colleagues compute additions and deletions that make RDF graphs pass SHACL constraints using answer set programming. Their algorithm uses a different constraint language and search method from the movie validator comparison here. [Repairing SHACL Constraint Violations Using Answer Set Programming](https://iswc2022.semanticweb.org/wp-content/uploads/2022/11/978-3-031-19433-7_22.pdf)

## Expanded `film_100` pilot results

| Method | Injected edits recovered | Repair cost | Reference triples absent afterward | Remaining validator findings |
| --- | ---: | ---: | ---: | ---: |
| Deletion-only | 1 of 3 | 24 | 10 | 0 |
| Greedy | 3 of 3 | 20 | 8 | 0 |
| Exact CSP | 3 of 3 | 20 | 8 | 0 |

All three saved graphs passed an independent validator run. Deletion-only recovered the added-type case. Greedy and CSP also recovered both overwritten credits and tied on cost. Deletion-only leaves the wrong director credit in the graph, incurring the shared evidence-disagreement penalty even though it passes validation. The reference already contains 11 functional-property findings. Each method deletes eight competing reference values in this run, and the deletion-only result also lacks the two original credits it cannot restore. These results establish that the integration works on the pilot. Measuring the benefit of exact search across cases requires the [paired experiments](experiments.md#compare-repairs).
