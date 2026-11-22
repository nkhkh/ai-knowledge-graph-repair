# Experiment plan

When does joint optimization restore more damaged movie credits or achieve a lower edit cost than greedy repair, and how much extra runtime does it require? Cost measures agreement with our objective. Recovery measures agreement with the frozen reference. Report both.

## Prepare and damage the graph

1. Start with `film_100`. Freeze a subset that satisfies the selected [integrity rules](design.md), recording exclusions and unresolved natural conflicts. Use intact credits as controls.
2. Inject three kinds of damage. Change a credit’s predicate, replace its person with a different person, or add an incompatible core type to an entity. For each edit, verify that the new triple was absent and record the original and damaged assertions in an evaluator-only manifest. A same-type person swap may pass every structural check.
3. Run a zero-noise control and target rates of 1%, 5%, and 10% of eligible anchor triples. Record actual counts and rates. Sort eligible pools before sampling and reuse the same ten seeds for paired comparisons. Tune evidence and cost settings on separate films from those used for evaluation.
4. Match the number and kinds of edits in dispersed and clustered runs. For clustered runs, target credits or types involving shared entities. Measure overlap using the resulting constraint components.

## Compare repairs

Run two evidence settings. In the first, allow structured JSON fields and include direct lookup as a baseline. In the second, allow only the damaged graph and its film abstracts. Record which evidence supports each candidate. Missing mentions alone do not justify edits. The sources share DBpedia provenance.

Compare deletion-only repair, greedy candidate selection, and exact backtracking with forward checking and branch-and-bound. Give greedy and exact search identical candidates, rules and costs. Set a wall-clock budget and distinguish a best feasible result from a proved optimum. On small cases compare against exhaustive enumeration. Check that decomposed and whole-problem searches give equal optimal costs when the components are independent.

## Score and scale

| Question | Measurement |
|---|---|
| Did the system restore the fact? | Exact recoveries divided by injected cases, reported per family. An overwritten credit requires restoring the original and removing the injected credit. For an added type, removal of that type while preserving the original assertions counts as recovery. |
| Where did recovery fail? | Detection rate, fraction of overwritten credits whose original was offered as a candidate, wrong replacements and cases sent for review. |
| Did edits harm the graph? | Count correct reference facts removed, changes to intact controls, and remaining rule violations. |
| Did optimization help? | Compare paired repair costs, exact recoveries, search time and timeout frequency across seeds and overlap levels. Report median runtime and spread. |

Pilot one example of each issue on `film_100` before moving to `film_1k`. Record graph size, editable triple count and largest component size separately. A larger graph can take longer to validate even when the search problem stays small.
