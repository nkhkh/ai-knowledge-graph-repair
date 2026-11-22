# How the CSP repairs a movie knowledge graph

The proposed solver decides what each suspicious RDF triple should become. It can keep a triple, replace it with an evidence-supported correction, or delete it. It chooses those edits together because changing one entity’s type can affect several movie credits.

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
