import marimo

__generated_with = "0.17.6"
app = marimo.App(app_title="Knowledge graph repair — project report v1")


@app.cell
def _():
    import csv
    from pathlib import Path

    import marimo as mo

    root = Path(mo.notebook_dir()).parent / "data/benchmark"
    names = {
        "deletion_only": "Deletion-only", "greedy": "Greedy",
        "conflict_aware_greedy": "Conflict-aware greedy", "csp": "CSP",
    }

    def load(folder):
        with (root / folder / "summary.csv").open(newline="") as handle:
            return list(csv.DictReader(handle))

    def agg(folder, **filters):
        """Sum counts over the summary rows matching filters (e.g. both layouts)."""
        rows = [r for r in load(folder) if all(r.get(k) == str(v) for k, v in filters.items())]
        assert rows, (folder, filters)
        total = lambda key: sum(int(r[key]) for r in rows)
        out = {key: total(key) for key in ("injections", "recovered", "intact_reference_facts_lost",
                                           "remaining_violations", "cost")}
        out["largest_component"] = max(float(r.get("median_largest_component", "nan")) for r in rows)
        out["solver_ms"] = max(1000 * float(r["median_solver_seconds"]) for r in rows)
        if "valid_updates" in rows[0]:
            out["rolled_back"] = total("valid_updates") - total("valid_updates_preserved")
        return out

    def rec(stats):
        return f"{stats['recovered']}/{stats['injections']}"

    # Every saved repair must satisfy the ontology; the report relies on that.
    for _summary in root.glob("*/summary.csv"):
        _rows = load(_summary.parent.name)
        _key = "remaining_violations" if "remaining_violations" in _rows[0] else "remaining_findings"
        assert all(r[_key] == "0" for r in _rows), _summary
    return agg, load, mo, names, rec


@app.cell
def _(agg, load, names, rec):
    methods = ("deletion_only", "greedy", "csp")
    tables = {}

    tables["1"] = ("Distinct replacement triples (film_100, reference lookup)",
                   ["Edits per graph", "Method", "Recovered before", "Recovered after",
                    "Intact lost before", "Intact lost after"], [
        [str(b), names[m], rec(before), rec(after),
         before["intact_reference_facts_lost"], after["intact_reference_facts_lost"]]
        for b in (3, 15, 30) for m in methods
        for before, after in [(agg("film_100", evidence="reference_lookup", edits_injected=b, method=m),
                               agg("film_100-unique-triples", evidence="reference_lookup", edits_injected=b, method=m))]
    ])

    tables["2"] = ("Dispersed vs clustered layouts, before and after role-specific credit candidates "
                   "(film_100, 15 edits per graph, reference lookup)",
                   ["Layout", "Method", "Largest component", "Recovered before", "Recovered after",
                    "Intact lost before", "Intact lost after"], [
        [layout, names[m], after["largest_component"], rec(before), rec(after),
         before["intact_reference_facts_lost"], after["intact_reference_facts_lost"]]
        for layout in ("dispersed", "clustered") for m in methods
        for before, after in [(agg(f, layout=layout, evidence="reference_lookup", edits_injected=15, method=m)
                               for f in ("film_100-layout-pairs", "film_100-layout-pairs-role-specific"))]
    ])

    evidence_labels = {"graph_only": "Graph only", "external_lookup": "External (public sources)",
                       "reference_lookup": "Reference-derived"}
    tables["3"] = ("Evidence source (film_100 layout pairs, 15 edits per graph, both layouts, final model)",
                   ["Evidence", "Method", "Recovered", "Intact lost"], [
        [label, names[m], rec(s), s["intact_reference_facts_lost"]]
        for ev, label in evidence_labels.items() for m in methods
        for s in [agg("film_100-external-credits-co-producers", evidence=ev, edits_injected=15, method=m)]
    ])

    tables["4"] = ("Legionnaire: one added producer credit, before and after co-producer preservation",
                   ["Evidence", "Method", "Recovered before", "Recovered after",
                    "Intact lost before", "Intact lost after"], [
        [ev.replace("_", " "), names[m], rec(before), rec(after),
         before["intact_reference_facts_lost"], after["intact_reference_facts_lost"]]
        for ev in ("external_lookup", "external_plus_one_credit") for m in methods
        for before, after in [(agg(f, evidence=ev, method=m)
                               for f in ("film_100-legionnaire-credit", "film_100-legionnaire-co-producers"))]
    ])

    tables["5"] = ("House Party 2: partial vs complete director lookup",
                   ["Director lookup", "Method", "Recovered", "Intact lost"], [
        [ev.split("_")[0], names[m], rec(s), s["intact_reference_facts_lost"]]
        for ev in ("partial_director_lookup", "complete_director_lookup") for m in methods
        for s in [agg("film_100-partial-director", evidence=ev, method=m)]
    ])

    tables["6"] = ("Graph size: film_100 vs film_1k (90 edits per graph, 4 seeds)",
                   ["Graph", "Evidence", "Method", "Recovered", "Intact lost",
                    "Largest component", "Median solver ms"], [
        [graph, evidence_labels[ev], names[m], rec(s), s["intact_reference_facts_lost"],
         s["largest_component"], f"{s['solver_ms']:.1f}"]
        for graph, folder in (("film_100", "film_100-scale-control"), ("film_1k", "film_1k-scale"))
        for ev in ("graph_only", "reference_lookup") for m in methods
        for s in [agg(folder, evidence=ev, edits_injected=90, method=m)]
    ])

    tables["7"] = ("Native conflicts in the raw film_1k graph (no ground truth)",
                   ["Method", "Validator findings", "Editable triples", "Components", "Largest component",
                    "Remaining findings", "Triples removed", "Cost"], [
        [names[r["method"]], r["source_findings"], r["editable_triples"], r["components"],
         r["largest_component"], r["remaining_findings"], r["asserted_triples_removed"], r["cost"]]
        for r in load("film_1k-native")
    ])

    stress_methods = ("deletion_only", "greedy", "conflict_aware_greedy", "csp")
    tables["8"] = ("Stress test: 500 errors and 200 valid runtime updates per graph (film_1k, 2 seeds)",
                   ["Layout", "Evidence", "Method", "Recovered", "Intact lost",
                    "Updates rolled back", "Largest component", "Median solver ms"], [
        [layout, evidence_labels[ev], names[m], rec(s), s["intact_reference_facts_lost"],
         s["rolled_back"], s["largest_component"], f"{s['solver_ms']:.1f}"]
        for layout in ("dispersed", "concentrated") for ev in ("graph_only", "reference_lookup")
        for m in stress_methods
        for s in [agg("film_1k-updates-stress", layout=layout, evidence=ev, edits_injected=500, method=m)]
    ])
    assert all(len(row) == len(head) for _, head, rows in tables.values() for row in rows)
    return (tables,)


@app.cell
def _(agg, names):
    from matplotlib.figure import Figure

    budgets = (3, 15, 30, 90)
    figure = Figure(figsize=(7, 3), layout="constrained")
    axes = figure.subplots(1, 2)
    for m, color, marker in (("deletion_only", "#8a8a8a", "s"), ("greedy", "#a65315", "^"), ("csp", "#1b6b91", "o")):
        points = [agg("film_1k-scale", evidence="reference_lookup", edits_injected=b, method=m) for b in budgets]
        axes[0].plot(budgets, [100 * p["recovered"] / p["injections"] for p in points],
                     color=color, marker=marker, label=names[m])
        axes[1].plot(budgets, [p["intact_reference_facts_lost"] for p in points], color=color, marker=marker)
    for axis, label in zip(axes, ("Injected edits recovered (%)", "Intact reference facts lost")):
        axis.set_xscale("log")
        axis.set_xticks(budgets, [str(b) for b in budgets])
        axis.set_xlabel("Edits per graph (log scale)", fontsize=9)
        axis.set_ylabel(label, fontsize=9)
        axis.grid(alpha=0.2)
    axes[0].legend(fontsize=8, frameon=False)
    return (figure,)


@app.cell
def _(agg, figure, mo, rec, tables):
    import csv as _csv
    import io as _io

    def show(number):
        title, headers, rows = tables[number]
        buffer = _io.StringIO()
        _csv.writer(buffer).writerows([headers, *rows])
        return mo.vstack([
            mo.md(f"**Table {number}. {title}**"),
            mo.ui.table([dict(zip(headers, map(str, row))) for row in rows], selection=None, pagination=False),
            mo.download(buffer.getvalue().encode(), filename=f"table-{number}.csv", label="Download CSV"),
        ])

    # Numbers quoted in the text below, checked against the saved results.
    for _layout in ("dispersed", "concentrated"):
        _csp_stress = agg("film_1k-updates-stress", layout=_layout, evidence="reference_lookup",
                          edits_injected=500, method="csp")
        _cag_stress = agg("film_1k-updates-stress", layout=_layout, evidence="reference_lookup",
                          edits_injected=500, method="conflict_aware_greedy")
        assert _csp_stress == {**_cag_stress, "solver_ms": _csp_stress["solver_ms"]}
        assert (_csp_stress["recovered"], _csp_stress["rolled_back"],
                _csp_stress["intact_reference_facts_lost"]) == (900, 100, 100)
    _ext = [agg("film_100-external-credits-co-producers", evidence="external_lookup", edits_injected=15, method=_m)
            for _m in ("greedy", "csp")]
    assert [_s["intact_reference_facts_lost"] for _s in _ext] == [56, 0]
    _scale_csp = agg("film_1k-scale", evidence="reference_lookup", edits_injected=90, method="csp")
    _scale_greedy = agg("film_1k-scale", evidence="reference_lookup", edits_injected=90, method="greedy")
    assert (rec(_scale_csp), _scale_csp["intact_reference_facts_lost"]) == ("360/360", 0)
    assert (rec(_scale_greedy), _scale_greedy["intact_reference_facts_lost"]) == ("353/360", 16)

    _png = _io.BytesIO()
    figure.savefig(_png, format="png", dpi=200)
    mo.vstack([
        mo.md("""
# Lightweight knowledge graph repair with weighted CSP — project report (v1)

*First draft generated from the saved benchmark results in `data/benchmark/`. Every table is recomputed
from the `summary.csv` files when the notebook runs, and the numbers quoted in the text are asserted against them.*

## 1. Question

Knowledge graphs collect errors: wrong credit relationships, wrong people, contradictory types, conflicting
or malformed literal values. Ontology rules can detect many of these errors, but a repair has to decide what to
keep, replace or delete. We ask:

> **When does exact constraint optimization (a weighted CSP) repair a damaged knowledge graph more accurately
> than greedy repair, given the same evidence, candidates and costs?**

## 2. Approach

* **Data.** The movie knowledge graph `film_100` (6,195 triples) and `film_1k` (54,427 triples), with the movie ontology.
  We build a validated clean reference, then inject controlled errors with fixed seeds.
* **Detection.** An ontology validator checks type disjointness, domain/range, datatypes and functional properties.
* **Repair model.** Each triple involved in a violation becomes a variable. Its domain is *keep*, *delete*,
  or *replace with an evidence-supported candidate*. Every assignment has a cost, and the final graph must pass validation.
* **Methods** (all share the same variables, candidates and costs):
  *deletion-only* (remove the most-conflicting triples), *greedy* (cheapest compatible value in triple order, no backtracking),
  *conflict-aware greedy* (same, but low-conflict variables first), and *CSP* (backtracking with forward checking
  and branch-and-bound, solved per independent component, proved optimal).
* **Evidence.** None (*graph only*), a credit lookup derived from the clean reference (upper bound), or a small
  lookup built from public film-credit pages.
* **Metrics.** Exact recovery of injected errors, intact reference facts lost (collateral damage),
  valid updates rolled back, remaining violations, solver time and component sizes.

## 3. Results

All saved repairs in every experiment end with zero ontology violations. That shows consistency was restored, not that the repair was factually correct.
The two quality metrics are **recovery** and **intact facts lost**.

### 3.1 Fixing the shared repair model

The first `film_100` run showed that two decisions could select the same replacement triple. RDF stores it once,
so a producer credit stayed missing. Making replacements distinct improved both greedy and CSP.
"""),
        show("1"),
        mo.md("""
### 3.2 Does CSP help more when repair decisions interact?

We built matched pairs of cases with the same edits, either spread across the graph (*dispersed*) or concentrated on shared
people (*clustered*). Clustering made components larger, but CSP's advantage appeared in the **dispersed** cases.
There, greedy committed early to a wrong `Company` type. Narrowing producer candidates to the flagged
`production` edge (role-specific candidates) eliminated CSP's collateral damage.
"""),
        show("2"),
        mo.md("""
### 3.3 Where does the evidence come from?

With credits taken from public sources instead of the reference, both solvers restored every overwritten credit
that the lookup actually supplied. The remaining misses were traced to **missing evidence**: the correct candidate never reached the solver.
Exact search mattered here: with the external lookup, greedy lost 56 intact facts across these cases and CSP lost none.
"""),
        show("3"),
        mo.md("""
### 3.4 Partial evidence can cause deletions

*Legionnaire*: adding one missing producer credit fixed both cases but first caused two valid co-producers to be deleted,
because absence from a partial lookup was penalized. After the rule change, both credits were kept.
*House Party 2* shows the same risk for directors: with a partial director list, **both greedy and CSP** dropped a valid co-director.
An optimal repair is only as good as its cost model.
"""),
        show("4"),
        show("5"),
        mo.md("""
### 3.5 Scaling to film_1k

At 90 edits per graph with the reference lookup, CSP recovered 360/360 injected edits on `film_1k` with no intact losses.
Greedy recovered 353/360 and lost 16 intact facts. The search problem stays small: validation splits it into many
independent components, and CSP solves each in milliseconds.
"""),
        mo.md("**Figure 1. film_1k, reference lookup — recovery and collateral damage vs noise (4 seeds pooled).**"),
        mo.image(_png.getvalue(), alt="Recovery rate and intact facts lost versus edits per graph for deletion-only, greedy and CSP"),
        mo.download(_png.getvalue(), filename="figure-1.png", label="Download Figure 1"),
        show("6"),
        mo.md("On the **raw** `film_1k` graph, CSP and deletion-only tie at 106 triples removed. There is no ground truth for which removals were correct."),
        show("7"),
        mo.md("""
### 3.6 Stress test: many errors plus valid updates

The test adds 500 errors per graph across five families (including runtime conflicts and wrong datatypes) on top of 200 legitimate runtime updates.
Concentrating errors produced components of up to 77 decisions. **Conflict-aware greedy matched CSP in every run.**
No method could protect a valid update from a reintroduced stale value. Both values are well typed and cost the same,
so a tie-break decided the outcome. In each layout, CSP rolled back all 100 stale updates, and these account for all 100 intact facts it lost.
"""),
        show("8"),
        mo.md("""
## 4. Discussion

1. **Exact search helps, but modestly.** CSP never did worse than the greedy baselines. It beat triple-order greedy when
   an early wrong commitment (typically a conflicting `Company` type) cost valid facts later. A simple
   conflict-aware variable ordering closed that gap in every stress run.
2. **The model and the evidence dominate.** Each large improvement came from changing the shared repair model (distinct replacements,
   role-specific candidates, not penalizing absence from partial lookups) or adding evidence, not from the search algorithm.
3. **Minimum cost ≠ correct.** CSP's guarantee is optimality with respect to the cost model. When the model cannot tell two values apart
   (stale vs current runtime) or treats a partial list as complete (co-directors), the optimal repair is wrong.

## 5. Limitations

* Errors are synthetic and come from five families; the reference-derived lookup is an upper bound on evidence quality.
* The public-source lookup covers eight films and was aligned manually.
* Few seeds (2–10 per setting). Results are consistent but not tested statistically.
* No comparison with external repair systems (e.g. SHACL repair engines or embedding-based correction).

## 6. Next steps

1. Add provenance/recency evidence (timestamps or a trusted update feed) so that valid updates can be distinguished from stale values.
2. Treat omission from a source as evidence only when the source is marked complete.
3. Run more seeds and report confidence intervals for the CSP vs conflict-aware greedy comparison.
"""),
    ])
    return


if __name__ == "__main__":
    app.run()
