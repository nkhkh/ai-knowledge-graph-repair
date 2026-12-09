# How CSP repairs our movie knowledge graph

A constraint satisfaction problem (CSP) asks us to choose one value for each variable so that all rules are satisfied. In our **weighted CSP**, every choice has a cost. The solver looks for a combination that satisfies all the rules at the lowest total cost. For example, it can remove one incorrect `Company` type and keep several cast credits that would otherwise conflict with it.

The pilot reads the damaged RDF graph, the movie ontology, and a small file of curated film credits. The ontology tells us which facts conflict. The curated credits tell us which replacements we can propose. The costs tell the solver which allowed combination to prefer. The comparison reads the reference graph and injection manifest after solving, to measure recovery. [Repair code](../compare_repairs.py) · [Curated evidence](../data/pilot_credit_evidence.nt)

## 1. What the CSP looks like in Python

`run_repairs()` passes three ordinary Python collections into `exact_repair(domains, fixed, incompatible)`. Each RDF triple is a three-element tuple of RDFLib terms. The code uses `URIRef` for identifiers and `Literal` for values such as runtimes. The examples below use shorter names for those terms.

```python
# Each tuple represents one RDF assertion.
company = (bruce_willis, RDF.type, MOVIE.Company)
person = (bruce_willis, RDF.type, MOVIE.Person)
cast_12_monkeys = (film_12_monkeys, MOVIE.starring, bruce_willis)
cast_perfect_stranger = (film_perfect_stranger, MOVIE.starring, bruce_willis)
wrong_director = (film_12_monkeys, MOVIE.director, doug_mchenry)
correct_director = (film_12_monkeys, MOVIE.director, terry_gilliam)

# Outer key = original assertion. Inner key = possible final assertion.
# Inner value = cost of that choice.
domains = {
    company: {company: 0, None: 2},
    person: {person: 0, None: 2},
    cast_12_monkeys: {cast_12_monkeys: 0, None: 2},
    cast_perfect_stranger: {cast_perfect_stranger: 0, None: 2},
    wrong_director: {wrong_director: 4, correct_director: 1, None: 2},
    # Other editable triples omitted here.
}
```

The outer key identifies the decision. When the solver writes `assignment[wrong_director] = correct_director`, it has chosen a complete replacement triple for that decision. With `assignment[company] = None`, it has chosen to delete the `Company` assertion. The `fixed` set is `set(graph) - domains.keys()` in the real code. It contains every observed triple for which there is no decision to make.

The third collection, `incompatible`, maps a possible final triple to the set of triples it conflicts with. Here is the part of that dictionary for Bruce Willis.

```python
incompatible = {
    company: {person, cast_12_monkeys, cast_perfect_stranger},
    person: {company},
    cast_12_monkeys: {company},
    cast_perfect_stranger: {company},
}
```

The actual code uses `defaultdict(set)`, so looking up a value with no conflicts returns an empty set. When a search branch chooses `company`, it removes `person` and both cast triples from their respective domains for that branch. For example, the `person` domain changes from `{person: 0, None: 2}` to `{None: 2}`. When a branch chooses `None` for `company`, it leaves those other choices available. [Solver implementation](../compare_repairs.py)

### How the code fills the domains

A **variable** stands for one editable RDF triple in the damaged graph. Its **domain** is the list of possible final values for that triple. For each variable, choosing the original triple means keep it, choosing another triple means replace it, and choosing `None` means delete it.

`candidate_domains()` makes every supporting triple of each validator finding editable. It also looks for missing curated credits. For roles other than `producer`, it offers a curated credit as a replacement when an observed credit has the same film and role and is absent from the lookup. The cross-role rule offers an evidence-backed `producer` triple for a flagged `production` triple with the same film and person. Other credits can still be part of a validator conflict and enter the model with keep or delete choices. Observed credits that already appear in the curated evidence are excluded from replacement proposals. All other triples outside the editable set form the **fixed graph**.

| Choice | Cost | When available |
| --- | ---: | --- |
| Keep the observed triple | 0 | When the code has no evidence-backed replacement for it |
| Keep an evidence-disputed triple | 4 | When the code proposes at least one evidence-backed replacement |
| Replace with a curated triple | 1 | When the curated credit passes the matching rules above |
| Delete the observed triple | 2 | For every editable triple |

These are fixed pilot costs. An incomplete director listing can still cause the same-role rule to flag legitimate co-directors. Producer listings use the cross-role rule and leave unlisted producer credits alone unless an ontology finding makes them editable. For broader experiments, the scope of the evidence matters as much as the solver. [Pilot design](design.md#pilot-implementation)

### The seven variables in the original pilot run

With the original pilot rules, seven of the 6,176 triples have a domain and the other 6,169 are fixed. The expanded run has 26 variables and 6,150 fixed triples. The table shows the original seven decisions, which also appear in the expanded run.

| Editable triple | Domain with costs | CSP choice |
| --- | --- | --- |
| *12 Monkeys* → `director` → Doug McHenry | Keep (4), replace with Terry Gilliam (1), delete (2) | Replace (1) |
| *12 Monkeys* → `production` → Charles Roven | Keep (4), change the role to `producer` (1), delete (2) | Replace (1) |
| *12 Monkeys* → `starring` → Bruce Willis | Keep (0), delete (2) | Keep (0) |
| *Perfect Stranger* → `starring` → Bruce Willis | Keep (0), delete (2) | Keep (0) |
| Charles Roven → `rdf:type` → `Person` | Keep (0), delete (2) | Keep (0) |
| Bruce Willis → `rdf:type` → `Company` | Keep (0), delete (2) | Delete (2) |
| Bruce Willis → `rdf:type` → `Person` | Keep (0), delete (2) | Keep (0) |

Both Doug McHenry and Terry Gilliam can satisfy the `Person` requirement for a director. The curated *12 Monkeys* credit is what makes Terry Gilliam a candidate and gives that choice a lower cost. For Charles Roven, the pilot validator can detect that `production` expects a `Company` and conflicts with his explicit `Person` type. The curated credit supplies `producer` as the correction.

## 2. How validator findings become constraints

With `--validator expanded`, `repair_conflicts()` calls `validate_ontology(..., serialize_evidence=False)`. Each finding carries its supporting triples in `finding["evidence"]` as RDFLib tuples. Using the original RDF terms lets the repair code use them directly as keys in `domains` and `incompatible`.

| Expanded finding | Evidence returned | Representation in `incompatible` |
| --- | --- | --- |
| Malformed `birthDate` literal or a literal used as an object-property target | One offending triple, `bad` | `incompatible[bad]` contains `bad`. The solver drops the choice before search. |
| Two distinct valid runtimes for one film | Two triples, `runtime_a` and `runtime_b` | Each is in the other's conflict set. One can survive if the others are removed. |
| Disjoint types from explicit types, property domains, or object ranges | The triple or pair of triples that implies both types | A single witness is blocked on its own. A pair is blocked when both choices are selected. |

The code calls the validator first on the damaged graph to identify editable triples. It then builds a temporary graph holding the fixed triples and every possible non-deletion value, including candidate replacements. Running the same validator on this graph catches conflicts that only appear after introducing a candidate. The temporary graph intentionally contains alternatives that would never be selected together. Each finding is translated to a restriction on the selected values.

For example, imagine proposing a new director credit for an entity that already appears as the `production` company of another film. The expanded validator infers `Person` from the candidate `director` credit and `Company` from the existing `production` relationship. It returns those two relationships as evidence. If the `production` triple is fixed, the solver filters out the director candidate before search. The regression test covers exactly this case along with an invalid literal and a runtime conflict. [Expanded validator](../validate_ontology.py) · [Regression test](../test_compare_repairs.py)

### Two decisions can share a candidate

An RDF graph stores a triple once. If two editable credits both offer the same replacement, greedy and CSP can now select that replacement at most once between them. Greedy checks whether the triple is already in `selected`. CSP removes the chosen triple from other variables’ domains during forward checking and puts variables with shared candidates in the same search component. Both can still use `None` for multiple deletions. This is a rule about how edits are represented in our model. [Benchmark replay](experiments.md#replay-with-distinct-replacement-triples)

## 3. How the exact search runs

`exact_repair()` first creates `available` by filtering each domain for choices that conflict with themselves or a fixed triple. It groups variables whose choices conflict or share an output triple, then sends each independent group to `search_component()`. Each group starts with an empty assignment and zero cost. In each recursive call, `remaining` holds the current domains for unassigned variables, `assignment` holds choices already made, and `cost` is the sum of those choices. The code builds a fresh `reduced` dictionary for each branch and removes its choice from `assignment` after returning, so the next branch starts from the earlier state.

1. **Pick the variable with the fewest remaining choices.** This handles the most restricted decision first. The code breaks ties using RDF triple order.
2. **Try its cheapest choice first.** Temporarily choose a value and remove incompatible choices from the other domains. This is called *forward checking*.
3. **Backtrack if a domain empties.** A variable with no remaining choice makes this branch impossible. The solver returns to an earlier decision and tries another choice.
4. **Prune branches that cannot beat or tie the best solution.** For each unfinished branch, add the cost already committed to the cheapest surviving choice for each unassigned variable. This is a lower bound because those cheapest choices might still conflict with one another. If that bound exceeds the best complete cost found so far, skip the branch.
5. **Record the cheapest complete assignment.** The solver explores branches that can still tie, counts the optimal assignments, and returns the first optimum it found and the count.

### A small example where backtracking helps

The regression test uses one `Company` assertion and two `starring` credits pointing to the same entity. All three triples are editable. Every variable can keep its triple for 0 or delete it for 2. The only conflicts are between the `Company` assertion and each cast credit.

| Choice for the `Company` assertion | Surviving options for the two cast credits | Cheapest total |
| --- | --- | ---: |
| Keep (0) | Both credits must be deleted (2 each) | 4 |
| Delete (2) | Both credits can stay (0 each) | 2 |

In the test, greedy takes the first branch because keeping the type is initially free. Exact search tries that branch too, gets a complete cost of 4, then goes back and tries deleting the type. The second branch can reach cost 2, so it stays in the search and becomes the optimum. The test also tries all eight combinations independently and checks that the solver finds the true minimum and the right number of optimal assignments. [Exhaustive-search test](../test_compare_repairs.py)

## 4. How an assignment becomes a graph repair

`run_repairs()` creates a fresh RDF graph from the fixed triples and all selected values other than `None`. A replacement contributes the new triple in place of the original. The function runs the selected validator again on the finished graph and rejects any result with remaining violations. The comparison writes `csp.nt` and records the changed triples, their costs, evidence support, and the number of optimal assignments in `report.json`. [Graph reconstruction and evaluation](../compare_repairs.py)

## 5. Run the CSP with the expanded validator

After [setting up the data and generating the pilot](../README.md#generate-the-three-edit-pilot), run these commands from the repository root.

```sh
output_dir=$(mktemp -d)
.venv/bin/python compare_repairs.py --validator expanded --output "$output_dir/comparison"
.venv/bin/python -m json.tool "$output_dir/comparison/report.json"
.venv/bin/python validate_ontology.py "$output_dir/comparison/csp.nt"
```

`--validator expanded` applies the same rules to all three methods. The default `--validator pilot` reproduces the original comparison. The `csp` entry in `report.json` lists each edit and its cost, the number of optimal assignments, and recovery of the injected errors. The last command independently validates the saved `csp.nt` file.

The [repair baselines guide](repair-baselines.md) traces how deletion-only and greedy use the same validator and compares their results with CSP.

### What happened on the existing `film_100` pilot

The expanded CSP recovered all three injected edits and returned zero expanded-validator findings. It made the original two credit replacements and one type deletion for cost 4. It also deleted eight competing values that were already in the reference for cost 16, bringing the total to **20**. CSP found **128** equally cheap assignments and wrote the first one it found. The curated file covers film credits, so the solver had no evidence preference among the legal values for those attributes. The existing reference starts with 11 functional-property findings, making this an integration run on the old reference. A full benchmark needs a reference qualified under the expanded rules. [Expanded validator reference findings](ontology-validation.md#rules-and-source-results)
