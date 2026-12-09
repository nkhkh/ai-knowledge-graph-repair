# How the CSP repairs a movie knowledge graph

The solver decides what each suspicious RDF triple should become. It can keep a triple, replace it with an evidence-supported correction, or delete it. It chooses those edits together because changing one entity’s type can affect several movie credits.

## Variables and domains

Let $G$ be the damaged graph and $E$ the set of editable triples. For every $t=(s,p,o)$ in $E$, create one variable $X_t$. Its value represents the final version of that triple. Each variable has the same general domain structure:

$$
D_t = \{t\} \cup C(t) \cup \{\bot\}.
$$

| Value assigned to the variable | Effect on the graph |
|---|---|
| The input triple $t$ | Keep the observed assertion. |
| A triple from $C(t)$ | Replace the assertion with the selected candidate. |
| The deletion marker $\bot$ | Remove the assertion. |

The candidates vary by triple. In our initial design, a replacement may change the relationship to give $(s,p',o)$ or change the object to give $(s,p,o')$. An object change can correct the person in a credit or the class in a type assertion. The subject stays fixed in this pilot.

## Worked example

Suppose we damage a producer credit from *12 Monkeys* by changing its predicate. The variable for the damaged credit has three possible values:

| Choice | Final assertion |
|---|---|
| Keep | `(12 Monkeys, production, Charles Roven)` |
| Replace | `(12 Monkeys, producer, Charles Roven)` |
| Delete | No triple from this decision |

Roven’s explicit `Person` type conflicts with the company endpoint expected by `production`. That rule detects the problem. The film’s JSON producer field supplies separate evidence for the replacement. If that field is hidden, the candidate generator needs another clue, such as a role-specific phrase in the film abstract. The evaluator alone sees the undamaged reference and injection log.

## Constraints and objective

Construct the proposed graph from the fixed triples in $G$ and the selected non-deletion values. Check hard constraints on that resulting graph, including assertions introduced by replacements. For example, `Person` and `Company` are disjoint, and a credit cannot have an explicitly incompatible endpoint type. An unknown type or an absent mention in an abstract is insufficient evidence of a violation. A film may have several directors.

Among valid assignments, minimize $\sum_{t\in E} c_t(X_t)$. Each cost combines an edit penalty and a penalty for disagreement with available evidence. A well-supported replacement can therefore cost less than deleting a credit. Record the costs, evidence and constraints behind each decision. Flag unresolved ambiguity for review before applying an edit.

## Search and evaluation

1. Generate candidate edits for damaged relationships, wrong-person credits and conflicting types. Include controls with intact credits to measure accidental edits.
2. Group variables that interact through a constraint. Solve groups independently when the objective also separates across them.
3. Use backtracking to try values, starting with a variable that has few remaining options. Forward checking rules out incompatible choices for neighboring variables. An empty domain forces backtracking.
4. Keep the best feasible cost. Bound each unfinished branch by its assigned costs plus the cheapest remaining cost for each unassigned variable. Prune a branch when this bound exceeds the best cost. Exploring equal-cost branches lets us report ties.
5. Compare exact search with a greedy solver using the same candidates and costs. Include deletion-only repair as a baseline. Evaluate exact fact recovery, wrong replacements, collateral edits, unresolved cases and runtime. Report how often the correct triple appeared in the candidate domain, since search cannot choose a missing candidate.

Run the structured-lookup and abstract-only evidence settings separately. The benchmark sources share provenance. Direct JSON lookup provides a useful baseline when it supplies the answer. [KGI-Bench construction](https://arxiv.org/html/2605.22304v1#S5) · [Pinned movie ontology](https://github.com/ScaDS/KGI-Bench/blob/5d094603ee18331161c5e05770ccb7047420285a/benchmarks/kgi-bench-movie/ontology/movie-ontology.ttl)

## Pilot implementation

`compare_repairs.py` builds editable triples from validator witnesses and disagreements with the curated credits file. It can propose a supported director for an observed director credit on the same film that is absent from the lookup. Producer candidates only apply to flagged `production` credits for the same film and person. A partial producer listing can supply a correction without casting doubt on other producer credits. A partial director listing still risks flagging legitimate co-directors.

Each variable can keep its observed triple, delete it, or take a supported replacement. Keeping costs 0 for ordinary assertions and 4 for evidence-disputed credits. Replacement costs 1 and deletion costs 2. The cost settings are fixed pilot choices. The two hard rules can each be expressed as a forbidden pair of RDF assertions. The code runs the existing validator over the union of possible assertions to derive those pairs, including pairs involving replacement candidates.

- `delete_only` repeatedly removes the assertion that participates in the most remaining violations. It does not use evidence to select deletions. Its final assignment is scored with the shared costs.
- `greedy_repair` visits variables in sorted RDF triple order and chooses the cheapest value compatible with the fixed graph and values already chosen.
- `exact_repair` chooses the variable with the smallest remaining domain, tries its values in cost order, and removes incompatible values from the remaining domains. The cheapest remaining values give a lower bound for pruning. The solver searches independent constraint components separately and multiplies their optimum counts. It returns one deterministically selected optimum.

Each repaired graph is validated again. The evaluator counts an overwritten fact as recovered when its original triple is present and the injected triple is gone. An added type counts as recovered when the injected type is gone and the original type is retained. The report includes exact recovery by family, lost reference facts, remaining nonreference facts, edit costs, and solver-only runtime. Automatic evidence extraction and a search time budget remain planned for larger experiments.
