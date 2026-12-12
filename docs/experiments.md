# Experiment plan

When does joint optimization restore more damaged movie credits or achieve a lower edit cost than greedy repair, and how much extra runtime does it require? Cost measures agreement with our objective. Recovery measures agreement with the frozen reference. Report both.

## Planned evaluation design

1. Start with `film_100`. Freeze a subset that satisfies the selected [integrity rules](design.md), recording exclusions and unresolved natural conflicts. Use intact credits as controls.
2. Inject three kinds of damage. Change a credit’s predicate, replace its person with a different person, or add an incompatible core type to an entity. For each edit, verify that the new triple was absent and record the original and damaged assertions in an evaluator-only manifest. A same-type person swap may pass every structural check.
3. Run a zero-noise control and target rates of 1%, 5%, and 10% of eligible anchor triples. Record actual counts and rates. Sort eligible pools before sampling and reuse the same ten seeds for paired comparisons. Tune evidence and cost settings on separate films from those used for evaluation.
4. Match the number and kinds of edits in dispersed and clustered runs. For clustered runs, target credits or types involving shared entities. Measure overlap using the resulting constraint components.

### Fixed `film_100` pilot

The pilot excludes both type assertions in each natural disjoint-type pair and each credit flagged by the endpoint rule. The manifest records every excluded triple. This gives a reference subset that passes both pilot rules while leaving the underlying classification choices unresolved.

The three edits change the Charles Roven producer relationship on *12 Monkeys* to `production`, replace Terry Gilliam with Doug McHenry on its director credit, and add a `Company` type to Bruce Willis alongside his existing `Person` type. The relationship edit creates one endpoint conflict. The person swap passes both rules. The added type creates one disjoint-type pair and conflicts with two cast credits that share Bruce Willis.

## Run the multi-seed film_100 benchmark

From the repository root, with the pinned movie data and ontology installed:

```sh
.venv/bin/python benchmark_repairs.py --output data/benchmark/film_100
```

Use a fresh output directory for another run. Use `--seeds 1` for a smoke test. The default runs seeds 0–9 and writes a single zero-noise control. It uses the expanded validator for all three methods.

- **Reference preparation.** Exclude every RDF triple used as a witness in a source finding. For a conflicting runtime group, for example, drop all competing values. This policy avoids inventing a preferred value. The source files are left intact, and the reference must pass every expanded check before sampling begins. `reference_report.json` lists the excluded triples and their rule categories. This yields a rule-consistent reference for measuring synthetic recovery.
- **Noise and budgets.** Each seed runs 3, 15, and 30 edits, with 1, 5, and 10 edits per family respectively. Smaller budgets are prefixes of larger ones for that seed. The three families change `producer` to `production`, swap a director with another known director, or assert that a known cast member is a `Company`. The pool uses one eligible director credit per film and one type injection per cast member. Each case records its per-family rates against the eligible pools. Random samples may share a person or film.
- **Evidence settings.** `graph_only` supplies empty external evidence. `reference_lookup` contains all reference producer and director credits, frozen before sampling noise and including intact co-credits. The latter gives a controlled test of search when a strong source is available. Because the lookup comes from the evaluation reference, recovery in this setting is conditional on access to those credits. It does not estimate recovery with independently gathered evidence. The repair functions receive the damaged graph, the ontology, and the chosen evidence graph. The scoring step uses the manifest and the reference.
- **Outputs.** `summary.csv` groups results by evidence setting, budget, and method. Cost and recovery columns are totals over seeds, and solver time is the median of the solver-only measurements. `runs.csv` has one row per case, evidence setting, and method. Each case has a damaged graph, a manifest with each edit and whether it appears in a validator witness, plus repaired graphs and JSON reports. `intact_reference_facts_lost` counts reference triples missing after repair after excluding the triples intentionally overwritten by the injector.

The exact solver splits decision variables into connected components using ontology conflicts and shared output triples between their allowed values. Each component has its own additive cost, so minimizing it separately preserves the global optimal cost. The solver combines component assignments and multiplies their optimum counts. This avoids re-exploring every combination of independent ties.

## Results from the first multi-seed run

The project keeps the [aggregate summary](../data/benchmark/film_100/summary.csv) and [per-run metrics](../data/benchmark/film_100/runs.csv) alongside the code. Benchmark commands that write to a new directory directly under `data/benchmark/` produce the same two versionable reports. Generated RDF and case files stay local.

The expanded validator found 33 issues in the original 6,195 triples. Excluding 37 distinct witnesses left 6,158 triples and zero findings. The eligible pools held 115 producer credits, 83 director anchors, and 514 cast members. The lookup held 205 reference credits. The 31 damaged graphs produced 186 method runs. All six control outputs matched the reference, and an independent validation pass found zero findings in all 186 saved repairs.

| Evidence at 30 edits per graph | Method | Exact recoveries out of 300 | Total cost | Intact reference facts lost |
| --- | --- | ---: | ---: | ---: |
| Damaged graph only | Deletion-only | 100 | 400 | 12 |
| Damaged graph only | Greedy | 94 | 776 | 247 |
| Damaged graph only | Exact CSP | 100 | 400 | 11 |
| Reference-derived lookup | Deletion-only | 100 | 956 | 12 |
| Reference-derived lookup | Greedy | 291 | 439 | 39 |
| Reference-derived lookup | Exact CSP | 297 | 427 | 27 |

All 100 CSP recoveries in the graph-only setting were type injections. The current candidate generator needs lookup evidence to restore overwritten credits. For exact-search comparisons, match greedy to CSP within each setting. Costs for the two evidence settings differ because lookup evidence adds penalties for retaining disputed credits.

With the lookup, greedy and CSP both recovered 30/30 at the smallest budget. At 15 edits per graph, CSP recovered 150/150 and greedy recovered 149/150. At 30 edits per graph, CSP recovered all 100 added-type cases and all 100 director swaps, plus 97 of 100 relationship edits. At this budget their median solver-only times were approximately 2.74 ms for CSP and 0.22 ms for greedy. Those times exclude validation, model construction, and file I/O.

The three missed CSP producer credits occurred when the same film lost a director credit for the same person. The model let multiple variables select the same replacement director triple. Those selections merge into one assertion in RDF, leaving the producer credit absent even though it was an available choice. For example, in seed 2 at budget 30, both the corrupted director and production credits for *Beastmaster 2: Through the Portal of Time* selected the same director assertion for Sylvio Tabet. This gives a concrete case for improving the shared candidate or scoring model before drawing broader conclusions about factual recovery.

## Replay with distinct replacement triples

Greedy and CSP now allow each final RDF triple to be selected by at most one editable variable. They can still delete several triples. This makes two repair decisions compete for a shared replacement instead of both recording it as a successful edit. The regression test models a film whose producer and director were the same person and verifies that both credits are restored. [Regression test](../test_compare_repairs.py) · [CSP representation](csp.md#two-decisions-can-share-a-candidate)

```sh
.venv/bin/python benchmark_repairs.py --output data/benchmark/film_100-unique-triples
```

The replay used identical reference and lookup graphs, damaged graphs, and injection manifests. It repeated the 186 method runs with the same budgets, seeds, and costs. [Replay summary](../data/benchmark/film_100-unique-triples/summary.csv) · [Per-run metrics](../data/benchmark/film_100-unique-triples/runs.csv)

| Reference lookup, 30 edits per graph | Exact recoveries out of 300, before → after | Total cost, before → after | Intact facts lost, before → after |
| --- | ---: | ---: | ---: |
| Deletion-only | 100 → 100 | 956 → 956 | 12 → 12 |
| Greedy | 291 → 294 | 439 → 466 | 39 → 39 |
| Exact CSP | 297 → 300 | 427 → 454 | 27 → 27 |

The three additional recoveries came from the producer relationship family for both solvers. Greedy still missed six added-type cases. Recovery counts at 3 and 15 edits per graph stayed the same, as did every graph-only metric other than solver time. All six zero-noise outputs matched the reference and all 186 saved repairs passed independent expanded validation.

Each solver selected 27 fewer replacements and 27 more deletions at the largest budget. A deletion costs 2 and a replacement costs 1, which explains the cost increase. The 27 intact facts lost by CSP also show that distinct outputs alone do not solve collateral loss. The candidate rule used for this replay could still treat a legitimate credit as editable when it participates in a conflict involving a corrupted credit for the same film and person. With the revised model, median solver-only times at the largest budget were about 2.89 ms for CSP and 0.23 ms for greedy. The credit lookup still comes from the reference, so the replay measures repair with those credits available.

## Matched dispersed and clustered repairs

Run the matched experiment from the repository root with the pinned dataset installed.

```sh
.venv/bin/python benchmark_repairs.py --layout-pairs --output data/benchmark/film_100-layout-pairs
```

The same ten seeds produce a dispersed and a clustered graph at 3 and 15 edits. Each pair has the same reference, ontology, evidence settings, and edit mix. The corrupted producer credits are identical within a pair. The smaller budget uses the first group from the larger budget. The zero-noise graph is shared.

- **Clustered.** For each selected film, change its producer credit to `production`, replace a director credit with that producer, and add `Company` to that same person. Each selected producer is already typed as a person and has a cast credit somewhere in the reference. The wrong director and production edges then directly contradict each other, and the type injection adds further conflicts.
- **Dispersed.** Keep the producer edits and move the director and type edits to other films and people. The sampler excludes the already selected film and person IDs and checks that the chosen actor’s cast films do not overlap earlier anchors. Inferred types, additional roles, and the lookup can still couple variables, so the experiment measures components after the repair model is built.
- **Measurement.** The largest component is the number of editable variables in the largest set connected by either an ontology conflict between allowed choices or a shared output triple. Component statistics describe the shared candidate model. The solver-only timing for CSP includes finding these components.

The design changes the director and type anchors to create overlap, and samples reuse eligible films across seeds. It measures these paired stress cases on `film_100`, with a reference-derived lookup as the strong evidence condition.

### Layout experiment results

The 20 matched pairs and one control produced 246 method runs. All six control outputs matched the reference. Every saved output passed independent expanded validation, and the damaged graphs matched their injection manifests. [Aggregate results](../data/benchmark/film_100-layout-pairs/summary.csv) · [Per-run results](../data/benchmark/film_100-layout-pairs/runs.csv)

| 15 edits per graph with credit lookup | Median largest component | Greedy recovered / 150 | CSP recovered / 150 | Intact facts lost, greedy / CSP | Total cost, greedy / CSP |
| --- | ---: | ---: | ---: | ---: | ---: |
| Dispersed | 10 | 145 | 150 | 74 / 64 | 338 / 328 |
| Clustered | 12 | 150 | 150 | 64 / 64 | 328 / 328 |

At both budgets and in both evidence settings, the clustered layout had a strictly larger largest component in eight of ten pairs. The recovery gap favored CSP in five dispersed pairs and in zero clustered pairs at the 15-edit budget with lookup. The five misses were added-type cases. At the 3-edit budget, greedy recovered 29/30 dispersed and 30/30 clustered, while CSP recovered 30/30 in both. Without the lookup, recovery was limited to added types. At 15 edits, CSP and deletion-only recovered 50/150 in both layouts, while greedy recovered 45/150 dispersed and 50/150 clustered.

In this setup, larger components did not give CSP a larger advantage. The dispersed type additions left greedy more opportunities to keep a bad `Company` type early. The clustered substitutions supplied competing credit candidates involving the same person. Component size measures how many choices interact. The order and costs of those choices also matter for greedy. With lookup at 15 edits, median solver-only times were about 1.37 ms for CSP and 0.18 ms for greedy on dispersed cases, versus 1.14 ms and 0.15 ms on clustered cases.

CSP recovered all injected edits with lookup, yet lost 64 intact credits at the 15-edit budget in each layout. In the clustered outputs the losses were 50 cast and 14 writer credits. For example, on *Jamaica Inn*, the incorrect `production` edge conflicts with the intact Charles Laughton cast credit. Because the cast credit has the same film and person as a missing supported producer credit, the earlier model treated the cast credit as replaceable. Once the producer credit has been assigned to another variable, the cast credit can still be cheaper to delete than keep. The next experiment should test a narrower rule for proposing predicate replacements and score intact-credit preservation on these same pairs.

## Replay with role-specific credit candidates

The previous benchmark exposed a candidate-generation problem. When a `production` error clashed with a legitimate cast or writer credit, the missing producer credit could be offered as a replacement for either assertion. The broad match also raised the cost of keeping the legitimate credit from 0 to 4. The revised rule offers an evidence-backed `producer` triple only for a flagged `production` triple with the same film and person. Same-role person replacements are still offered. We extended the regression test to verify that both greedy and CSP restore the two damaged credits and preserve the legitimate cast and writer credits. [Regression test](../test_compare_repairs.py)

```sh
.venv/bin/python benchmark_repairs.py --layout-pairs --output data/benchmark/film_100-layout-pairs-role-specific
```

We replayed the same 20 pairs and zero-noise control with both evidence settings and all three methods. The reference, lookup, injection manifests, and damaged graphs matched the original layout experiment byte for byte. [Aggregate results](../data/benchmark/film_100-layout-pairs-role-specific/summary.csv) · [Per-run results](../data/benchmark/film_100-layout-pairs-role-specific/runs.csv)

| Credit lookup, 15 edits per graph | Method | Recovery out of 150, before → after | Intact facts lost, before → after | Total cost, before → after |
| --- | --- | ---: | ---: | ---: |
| Dispersed | Greedy | 145 → 145 | 74 → 10 | 338 → 210 |
| Dispersed | Exact CSP | 150 → 150 | 64 → 0 | 328 → 200 |
| Clustered | Greedy | 150 → 150 | 64 → 0 | 328 → 200 |
| Clustered | Exact CSP | 150 → 150 | 64 → 0 | 328 → 200 |

Recovery counts held in every run, and intact fact loss decreased or tied in each case. At 3 edits, the lookup replay reduced CSP's intact loss from 14 to zero per layout. At 15 edits, greedy still missed five dispersed `Company` additions and lost 10 intact assertions. CSP with lookup recovered the full reference graph on every case at both budgets. All 246 saved repairs passed independent expanded validation. Graph-only and deletion-only output graphs matched the prior output graphs byte for byte. Lookup-based deletion-only costs still changed because those costs include penalties from the shared candidate model.

The rule covers the injected predicate swap and assumes evidence for a producer credit. Other role substitutions and independent sources remain untested. The cost decrease reflects the change to the shared candidate model, including the removal of penalties on the cast and writer assertions. It does not measure a change to the search algorithms.

## Small external credit lookup experiment

We froze a [source-cited lookup](../data/external_credit_evidence.nt) of 16 triples for eight films, selecting cases by seeds 0–3 from the existing layout benchmark. The eight films cover the relationship and director injections in the 3-edit cases. The 15-edit cases for the same seeds test what happens when this small lookup covers only some of the damaged films. The external run compares against both no lookup and the existing reference-derived lookup.

For each film, we transcribed the in-scope credits from one selected public source, including alignable co-credits. We matched names to the graph's film and person labels and checked title, year, and role when needed. For example, the graph's `Peter MacDonald (director)` corresponds to `Peter MacDonald` on the *Legionnaire* page, and the filmportal entry for *Meine Nichte Susanne* is the 1949/1950 theatrical film. We use the benchmark's `producer` predicate for the source's producer label. The two unaligned names are listed in the evidence file. Source pages were accessed on December 9, 2026. The lookup was transcribed separately from the clean graph's credit edges. Public sites can have shared or inconsistent upstream metadata, and this sample does not establish source accuracy for the full dataset.

```sh
.venv/bin/python benchmark_repairs.py --layout-pairs --seeds 4 \
    --external-evidence data/external_credit_evidence.nt \
    --output data/benchmark/film_100-external-credits
```

The [per-edit audit](../data/benchmark/film_100-external-credits/edit_audit.csv) records whether the correct credit appears in the lookup and whether any editable variable offers it as a choice. Candidate availability is recorded before solver filtering, so a remaining miss may reflect constraints, the cost model, or the search. Deletion-only has no replacement operation. Type injections do not require an external credit and have blank coverage fields. [Aggregate summary](../data/benchmark/film_100-external-credits/summary.csv) · [Per-run results](../data/benchmark/film_100-external-credits/runs.csv)

### External lookup results

| Edits per graph | Correct credits in external lookup | Correct credits offered as candidates | Greedy exact recoveries | CSP exact recoveries |
| --- | ---: | ---: | ---: | ---: |
| 3 | 14 of 16 | 14 of 16 | 21 of 24 | 22 of 24 |
| 15 | 28 of 80 | 28 of 80 | 63 of 120 | 68 of 120 |

Totals combine the dispersed and clustered layouts. Both solvers restored every credit present in the external lookup and offered in the domains. Every missed CSP repair was an overwritten credit absent from the lookup. Greedy missed those same credits plus one type repair at 3 edits per graph and five at 15 edits per graph. In the 3-edit cases, the two CSP misses were the same Van Damme producer credit in the two layouts for *Legionnaire*. The selected Rotten Tomatoes page did not list him as a producer. Letterboxd lists him among several producers, which illustrates why a miss in this experiment means the chosen lookup omitted the credit. [Rotten Tomatoes credit page](https://www.rottentomatoes.com/m/legionnaire) · [Letterboxd crew listing](https://letterboxd.com/film/legionnaire/)

At 15 edits per graph, CSP recovered 40/120 with the damaged graph alone, 68/120 with the external lookup, and 120/120 with the reference-derived lookup. In the external run, CSP lost zero intact facts at both budgets. Greedy lost 14 intact facts across the 3-edit cases and 56 across the 15-edit cases. All 153 saved repairs passed independent validation, and all nine zero-noise outputs matched the reference. The 1,296 audit rows cover injected edits across the three methods and three evidence conditions.

## Legionnaire one-credit replay

We checked the *Legionnaire* (1998) Producers list on Letterboxd and added only its Jean-Claude Van Damme credit as a [separate evidence supplement](../data/legionnaire_credit_supplement.nt). The before condition uses the original external lookup. The after condition uses that lookup plus the one credit. Both conditions use the unchanged three-edit graphs and manifests from seed 2 in the dispersed and clustered layouts and run the same expanded validator and solvers. [Letterboxd crew listing](https://letterboxd.com/film/legionnaire/)

| Method | Target producer credits restored out of 2, before → after | All injected edits recovered out of 6, before → after | Intact facts lost, before → after |
| --- | ---: | ---: | ---: |
| Deletion-only | 0 → 0 | 2 → 2 | 0 → 0 |
| Greedy | 0 → 2 | 3 → 6 | 14 → 4 |
| Exact CSP | 0 → 2 | 4 → 6 | 0 → 4 |

The added triple appeared in the candidate domains and both evidence-aware solvers restored it in both layouts. In each after graph, however, both solvers removed the existing producer credits for Edward R. Pressman and Peter MacDonald. The same-role candidate rule used in that replay treated an observed producer credit as disputed when it was absent from the lookup and another producer credit was missing from the damaged graph. This raised the cost of retaining each existing credit from 0 to 4. Deleting it cost 2. The collateral loss shows why a partial producer listing should not be treated as a complete list of a film's producers.

All 12 saved repair graphs passed independent validation. Before outputs matched the corresponding original benchmark graphs byte for byte. [Summary](../data/benchmark/film_100-legionnaire-credit/summary.csv) · [Per-run results](../data/benchmark/film_100-legionnaire-credit/runs.csv) · [Per-edit audit](../data/benchmark/film_100-legionnaire-credit/edit_audit.csv)

To rerun these cases with the current candidate rules, stage the two case inputs in a fresh directory after generating the external-credit benchmark. The comparison command writes per-case JSON reports and repaired graphs. The original results above are preserved in the saved CSVs.

```sh
source_dir=data/benchmark/film_100-external-credits
replay_dir=$(mktemp -d)
cat data/external_credit_evidence.nt data/legionnaire_credit_supplement.nt > "$replay_dir/plus-one.nt"
for layout in dispersed clustered; do
    case_dir="$source_dir/seed-02-edits-03-$layout"
    mkdir "$replay_dir/$layout"
    cp "$source_dir/reference.nt" "$case_dir/damaged.nt" "$case_dir/manifest.json" "$replay_dir/$layout/"
    .venv/bin/python compare_repairs.py --validator expanded --pilot "$replay_dir/$layout" \
        --evidence data/external_credit_evidence.nt --output "$replay_dir/$layout/before"
    .venv/bin/python compare_repairs.py --validator expanded --pilot "$replay_dir/$layout" \
        --evidence "$replay_dir/plus-one.nt" --output "$replay_dir/$layout/after"
done
```

## Legionnaire replay with co-producer preservation

The revised candidate rule removes same-role replacements for producer credits. A supported producer is still a candidate for a flagged `production` edge with the same film and person. An unlisted producer credit can still enter the repair model when it participates in an ontology conflict. Its absence from the lookup alone does not make it disputed. The regression test verifies that both greedy and CSP restore the damaged producer and director credits while preserving unlisted co-producers and intact cast and writer credits. [Regression test](../test_compare_repairs.py)

We used the same two input graphs, manifests, and evidence files as the one-credit replay. With the Van Damme credit available, greedy and CSP both recovered all six injected edits and exactly reproduced the reference graphs. Both kept the producer credits for Edward R. Pressman and Peter MacDonald in each layout, reducing intact losses from four across the pair to zero for each method. Without the supplement, the output graphs matched the prior run byte for byte. All 12 outputs passed an independent expanded-validator check. [Summary](../data/benchmark/film_100-legionnaire-co-producers/summary.csv) · [Per-run results](../data/benchmark/film_100-legionnaire-co-producers/runs.csv) · [Per-edit audit](../data/benchmark/film_100-legionnaire-co-producers/edit_audit.csv)

This change covers partial producer listings. The same-role director heuristic still assumes that the observed director absent from the lookup is disputed. A wrong producer whose predicate is already `producer` will need separate evidence to justify replacement. This replay covers the two targeted cases.

## Broader regression replay and partial director test

### External-credit benchmark with producer preservation

We reran the original external-credit benchmark with the revised producer rule, using the same 16 damaged cases and shared control, expanded validator, and three evidence settings. The external evidence was the original 16-triple lookup. This run kept the separate *Legionnaire* supplement out of the evidence so that the comparison isolates the rule change.

```sh
.venv/bin/python benchmark_repairs.py --layout-pairs --seeds 4 \
    --external-evidence data/external_credit_evidence.nt \
    --output data/benchmark/film_100-external-credits-co-producers
```

All 153 repaired graphs matched their original outputs byte for byte and passed independent validation. The 1,296 per-edit audit rows also matched. With the external lookup, CSP recovered 22/24 and 68/120 injected edits at the 3- and 15-edit budgets, with zero intact facts lost at either budget. Greedy recovered 21/24 and 63/120. The broader replay shows the producer rule preserved the original results outside the targeted supplement experiment. [Replay summary](../data/benchmark/film_100-external-credits-co-producers/summary.csv) · [Per-run results](../data/benchmark/film_100-external-credits-co-producers/runs.csv) · [Per-edit audit](../data/benchmark/film_100-external-credits-co-producers/edit_audit.csv)

### House Party 2 with a partial director lookup

The frozen graph credits both Doug McHenry and George Jackson as directors of *House Party 2*. We replaced McHenry with Terry Gilliam and left Jackson's credit intact. We then simulated a source listing only McHenry, and compared it with a source listing both McHenry and Jackson. These two evidence graphs were deliberately constructed from the reference credits to isolate the effect of omitting Jackson. Both lookups are simulated.

| Director lookup | Greedy and CSP restore McHenry | Greedy and CSP keep Jackson | Intact facts lost per solver |
| --- | --- | --- | ---: |
| McHenry only | Yes | No | 1 |
| McHenry and Jackson | Yes | Yes | 0 |

Both search methods dropped Jackson under the partial lookup. The shared model treated his credit as disputed because it was absent from the lookup, making deletion cheaper than retention after assigning the McHenry candidate. With the complete lookup both methods returned the entire reference graph. Deletion-only left the wrong director in place in both conditions because the injected credit passes the expanded validator. All six outputs passed independent validation. This case demonstrates the risk for co-directors when a source is incomplete. [Test summary](../data/benchmark/film_100-partial-director/summary.csv) · [Per-run results](../data/benchmark/film_100-partial-director/runs.csv)

## Scale experiment on film_1k

This experiment asks whether a larger movie graph or more injected errors create a harder search problem. We use the same repair rules, objective, and three corruption families on both `film_100` and `film_1k`. The random cases use seeds 0–3, with 3, 15, 30, and 90 injected edits per graph, evenly divided among the three families. The zero-noise reference is a control. Each method receives the damaged graph alone or the same graph plus the frozen reference-derived director and producer lookup. The lookup is an upper-evidence condition. The two datasets share provenance, and the seeds match the sampling protocol and budgets across datasets, so this is a scale comparison rather than independent replication.

```sh
.venv/bin/python benchmark_repairs.py --dataset film_100 --budgets 1 5 10 30 --seeds 4 \
    --output data/benchmark/film_100-scale-control
.venv/bin/python benchmark_repairs.py --dataset film_1k --budgets 1 5 10 30 --seeds 4 \
    --output data/benchmark/film_1k-scale
```

We score exact recovery and intact triples lost separately. We record the number of independent constraint components and the size of the largest one. Solver-only time includes the CSP's component construction and search. It excludes parsing, grounding ontology findings and building candidates, validating the repaired graph, and writing outputs.

### Scale results

The expanded validator accepted the `film_1k` reference after excluding 306 witness triples, leaving 54,121 of 54,427 triples. Each dataset produced 17 cases and 102 method runs. All runs finished with zero remaining findings, and all control outputs matched their reference. We also independently parsed and validated the saved 90-edit repair files for seed 0 on both datasets. [film_100 scale summary](../data/benchmark/film_100-scale-control/summary.csv) · [film_1k scale summary](../data/benchmark/film_1k-scale/summary.csv) · [film_1k per-run metrics](../data/benchmark/film_1k-scale/runs.csv)

| `film_1k` at 90 edits per graph | Method | Recoveries out of 360 | Intact facts lost | Total cost |
| --- | --- | ---: | ---: | ---: |
| Graph only | Deletion-only | 120 | 10 | 480 |
| Graph only | Greedy | 113 | 156 | 716 |
| Graph only | CSP | 120 | 6 | 480 |
| Reference-derived lookup | Deletion-only | 120 | 10 | 1,000 |
| Reference-derived lookup | Greedy | 353 | 16 | 498 |
| Reference-derived lookup | CSP | 360 | 0 | 480 |

With reference lookup at 90 edits, the median largest component was 10.5 variables on `film_100` and 13 on `film_1k`. The largest component anywhere in either run had 18 variables. The median exact solver time at 90 edits was about 11 ms on `film_100` and 13 ms on `film_1k` with lookup. The entire larger benchmark, including preparing, reading, validating, and writing graphs, took about four minutes on this machine. The larger input did not present a substantial search bottleneck under these error distributions.

At the highest budget, CSP recovered every injected edit with the reference-derived lookup in both datasets. The recovery lead over greedy was six edits on `film_100` and seven on `film_1k`. Without lookup, the recovery lead on `film_1k` was seven type assertions. Deletion-only matched CSP on recovery and cost in that setting, with four more intact facts lost in aggregate. The scale run extends the earlier finding to more data and larger edit budgets. The similar-sized search components and the stronger deletion baseline limit what it establishes about exact search under substantially harder inputs. This run used random layouts and reference-derived evidence. It did not test high-overlap constraint components or external evidence at this scale.

### Repairing native film_1k conflicts

Separately, we ran the same methods on the original `film_1k` graph with an empty evidence lookup. There were 338 findings and 306 editable triples. These formed 79 independent components, with at most 13 variables in one component. All three outputs passed an independent validation of their saved graphs. CSP and deletion-only each removed 106 asserted triples, and greedy removed 135. That measures how many assertions the methods removed to attain consistency. The original graph contains disagreements and supplies no factual ground truth for resolving them. [Native run summary](../data/benchmark/film_1k-native/summary.csv) · [Source rule breakdown](ontology-validation.md#rules-and-source-results)

To reproduce the native structural comparison from the repository root:

```sh
.venv/bin/python - <<'PYTHON'
from rdflib import Graph
from compare_repairs import run_repairs
from validate_ontology import DATA_DIR, parse_nt

source = parse_nt(DATA_DIR / "raw/film_1k/data_agg.nt")
ontology = Graph().parse(DATA_DIR / "schema/movie-ontology.ttl", format="turtle")
for method, repaired, result in run_repairs(source, ontology, Graph(), expanded=True):
    print(method, len(source - repaired), result["remaining_violations"], result["solver_seconds"])
PYTHON
```


## Larger repair batches after valid updates

This experiment scales both the number of damaged assertions and the number of valid updates the repair methods must preserve. It starts with the validated `film_1k` reference. Before injecting any errors, it applies 200 synthetic, ontology-valid runtime replacements, adding 60 seconds to each selected film's sole recorded runtime. The resulting graph is the target for evaluation. The revised runtimes simulate incoming updates and do not claim to correct the real films' runtimes.

The zero-noise control contains all 200 updates. For seeds 0 and 1, the benchmark then creates matched dispersed and concentrated cases at 100 and 500 total errors per graph. Each error family contributes 20 or 100 edits, respectively.

| Error family | Injection |
| --- | --- |
| Wrong relationship | Rewrite a person’s `producer` edge as `production`. |
| Wrong person | Replace a director with a different known director. |
| Conflicting type | Add `Company` to a person with a recorded cast credit. |
| Conflicting runtime | Add a second, well-typed value. Half the added values reintroduce a runtime that the valid update replaced. |
| Wrong runtime datatype | Add a string value for a field that requires an RDF double. |

Within each pair, the original affected triples and all errors except wrong-director targets are identical. The concentrated case uses two shared people as the wrong director targets. Both people also receive the conflicting `Company` type. This links many director choices through the same type assertions. The dispersed case uses the same director anchors and independently samples the wrong director targets from the eligible pool. Both cases use the same valid updates.

We compare deletion-only, the original triple-order greedy, a conflict-aware greedy, and CSP. Conflict-aware greedy still commits to the cheapest compatible value once per variable. It orders variables by the number of other original triples that conflict with the original choice, lowest first. This gives compatible low-conflict choices a chance to remain before a conflicting hub assertion is selected. All methods share the same model in each evidence condition. The reference-derived lookup covers credits only. It gives the solver no rule for preferring a newer runtime over an older, validly typed one.

```sh
.venv/bin/python stress_repairs.py --output data/benchmark/film_1k-updates-stress
```

`valid_updates_preserved` counts updated values present in the repaired graph. `outdated_values_present` counts superseded values still present. A runtime conflict counts as recovered when the added value is absent and the correct runtime remains. Coverage of the original three families is still reported separately. A low repair cost and zero validator findings can coexist with a lost legitimate update.

### Stress results

All 72 method runs ended with zero validator findings, and the zero-noise control kept all 200 updates. [Summary](../data/benchmark/film_1k-updates-stress/summary.csv) · [Per-run results](../data/benchmark/film_1k-updates-stress/runs.csv)

Concentration worked as designed. At 500 errors with the lookup, the largest repair component had a median of 74 decisions in the concentrated cases and 18 in the dispersed cases.

At 500 errors per graph with the reference-derived lookup, totals across both seeds:

| Method | Recovered (of 1,000) | Intact facts lost | Updates rolled back (of 100 stale) | Median solver time |
| --- | --- | --- | --- | --- |
| Deletion-only | 500 | 115 | 0 | 0.16 s |
| Greedy (triple order) | 889 | 129 | 100 | 0.003 s |
| Conflict-aware greedy | 900 | 100 | 100 | 0.004 s |
| CSP | 900 | 100 | 100 | 0.15 s |

Results were the same for both layouts.

- **Conflict-aware greedy matched CSP in every run**, in both layouts and both evidence settings. Ordering variables by conflict count was enough to recover the 11 `Company` types and 29 intact facts that triple-order greedy lost. Larger components did not give exact search an advantage over this ordering.
- **No method can protect a valid update from a stale value.** Both runtimes are well typed and either one satisfies the single-runtime rule, so they cost the same. The outcome depends on a deterministic tie-break. CSP and both greedy methods kept the smaller value. They rolled back all 50 stale updates per case and recovered all 50 shifted runtimes. Deletion-only removed the triple that sorts first, so it showed the opposite pattern. That explains why exactly half of the runtime conflicts were recovered for each method. All 100 intact facts CSP lost were rolled-back updates.
- Fixing this requires recency or source evidence for each value, such as a timestamp or a trusted update feed. A better search algorithm cannot fix it.

## Solver comparison with correct actions

The comparison reuses the 500-error `film_1k` stress cases for seeds 0 and 1, in both layouts, plus the clean control. The original lookup condition supplies the same credit candidates and costs as the archived stress run. The correct-action condition offers each known replacement at cost 1 or deletion of the known bad assertion at cost 2. Keeping an injected assertion costs 4. Other observed facts keep their ordinary costs. The injection records supply the correct actions, including which runtime is stale.

Conflict-aware greedy, custom CSP, and OR-Tools CP-SAT see the same choices, costs, and incompatibilities within each condition. CP-SAT uses Boolean variables for the choices, requires exactly one choice per decision, and forbids duplicate output triples and incompatible pairs. Both exact solvers seek one optimal assignment. CP-SAT uses one worker and a 30-second search budget. Model and solver time excludes graph parsing, ontology grounding, and validation of the repaired graph. [Benchmark implementation](../benchmark_solvers.py)

```sh
.venv/bin/python -m pip install -r requirements-solvers.txt
.venv/bin/python benchmark_solvers.py --output data/benchmark/film_1k-solver-comparison-rerun
```

Recovery and cost were identical across layouts. Each row below summarizes the two seeds for the concentrated layout. The dispersed runs reached the same recovery and cost with different timings.

| Method | Lookup recovery | Correct-action recovery | Median time with correct actions |
|---|---:|---:|---:|
| Conflict-aware greedy | 900 / 1,000 | 1,000 / 1,000 | 3.1 ms |
| Custom CSP | 900 / 1,000 | 1,000 / 1,000 | 125.9 ms |
| OR-Tools CP-SAT | 900 / 1,000 | 1,000 / 1,000 | 132.3 ms |

CP-SAT proved optimality and matched the custom solver's cost in every case. With the original lookup, both exact solvers and greedy kept 50 stale runtimes per case. With the correct actions, every method returned the entire updated reference. All outputs passed validation, and the ten greedy and custom CSP comparisons matched the archived lookup results. [Summary](../data/benchmark/film_1k-solver-comparison/summary.csv) · [Per-case runs and bounds](../data/benchmark/film_1k-solver-comparison/runs.csv)

### Connected synthetic repair groups

Each synthetic instance is a single group of 100, 250, 500, or 1,000 keep-or-delete decisions. Every assertion belongs to a disjoint conflicting pair. One assertion in the pair costs 1 to delete and the other costs 2–5. Extra conflicts connect the pairs at two densities. Each pair requires at least one deletion, so the number of pairs is a lower bound on cost. Deleting every cost-1 assertion meets all constraints and attains that bound, which independently certifies the optimum.

The two sides have equal conflict counts. The input order puts the cheap assertions first, so conflict-aware greedy keeps them and pays to delete the expensive side. This is a deliberately constructed test of a greedy failure. The generator works at the repair-choice level and uses synthetic incompatibilities. Both exact methods have a five-second search budget, and the recorded setup time is separate from that budget. The custom search reports a timeout without recording a partial incumbent. [Synthetic benchmark](../stress_solver_search.py)

```sh
.venv/bin/python stress_solver_search.py --output data/benchmark/synthetic-solver-search-v1-rerun
```

Across 16 instances, greedy found a feasible repair every time and never attained the certified optimum. Custom CSP proved the optimum on the two dense 100-decision cases and timed out on the other 14. CP-SAT proved the optimum on all eight dense cases and both sparse 100-decision cases. In the six larger sparse cases, CP-SAT returned a feasible assignment at the deadline. Four of those assignments matched the independent optimum despite lacking a solver proof, and the other two were above it.

In the dense 1,000-decision cases, the analytical optimum was 500. Greedy returned costs of 1,722 and 1,743. CP-SAT proved both optima with a median total time of 1.73 seconds, and custom CSP reached the five-second search limit in both. In the dense 100-decision cases, custom CSP proved cost 50 where greedy returned 172 and 179. These synthetic costs measure the benefit of solving connected decisions jointly under the chosen objective. They do not measure factual recovery on a movie graph. [Synthetic runs and proof status](../data/benchmark/synthetic-solver-search-v1/runs.csv)

## Compare repairs

Run two evidence settings. In the first, allow structured JSON fields and include direct lookup as a baseline. In the second, allow only the damaged graph and its film abstracts. Record which evidence supports each candidate. Missing mentions alone do not justify edits. The sources share DBpedia provenance.

Compare deletion-only repair, greedy candidate selection, and exact backtracking with forward checking and branch-and-bound. Give greedy and exact search identical candidates, rules and costs. Set a wall-clock budget and distinguish a best feasible result from a proved optimum. On small cases compare against exhaustive enumeration. Check that decomposed and whole-problem searches give equal optimal costs when the components are independent.

The [repair baselines guide](repair-baselines.md) explains why each method is included and reports the expanded pilot comparison.

## Score and scale

| Question | Measurement |
|---|---|
| Did the system restore the fact? | Exact recoveries divided by injected cases, reported per family. An overwritten credit requires restoring the original and removing the injected credit. For an added type, removal of that type while preserving the original assertions counts as recovery. |
| Where did recovery fail? | Detection rate, fraction of overwritten credits whose original was offered as a candidate, wrong replacements and cases sent for review. |
| Did edits harm the graph? | Count correct reference facts removed, changes to intact controls, and remaining rule violations. |
| Did optimization help? | Compare paired repair costs, exact recoveries, search time and timeout frequency across seeds and overlap levels. Report median runtime and spread. |

Pilot one example of each issue on `film_100` before moving to `film_1k`. Record graph size, editable triple count and largest component size separately. A larger graph can take longer to validate even when the search problem stays small.
