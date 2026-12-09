# Full movie ontology validation

The full validator found **33 findings in `film_100` and 338 in `film_1k`**. Both source graphs contain conflicting type evidence and multiple values for functional film properties. Every value checked against a declared datatype passed, and all object-property targets were RDF resources.

## Inputs and reproduction

The facts come from the final-stage cumulative reference graphs in [KGI-Bench-Movie v1.2.0](https://doi.org/10.5281/zenodo.20591150). The local ontology is `data/schema/movie-ontology.ttl`, downloaded from [ScaDS/KGI-Bench at commit `5d09460`](https://github.com/ScaDS/KGI-Bench/blob/5d094603ee18331161c5e05770ccb7047420285a/benchmarks/kgi-bench-movie/ontology/movie-ontology.ttl). Both source graphs and the ontology matched [their recorded checksums](../data/checksums.sha256).

From the repository root:

```sh
mkdir -p data/validation
.venv/bin/python validate_ontology.py data/raw/film_100/data_agg.nt > data/validation/film_100.json
.venv/bin/python validate_ontology.py data/raw/film_1k/data_agg.nt > data/validation/film_1k.json
.venv/bin/python -m unittest -v
```

The command accepts an N-Triples graph and an optional `--ontology` Turtle file. A successful run writes JSON to stdout and exits with status 0 even when it finds violations. Input and parsing failures exit with status 1. The [film_100 evidence report](../data/validation/film_100.json) and [film_1k evidence report](../data/validation/film_1k.json) contain a count for each rule and every supporting triple. Each triple is an array of three RDF terms rendered in N3 so the report preserves identifiers, literal datatypes, and lexical spellings. For a type finding, `via` records whether each triple asserted the type or implied it through a domain or range.

## The restrictions in plain language

A knowledge graph stores facts as triples. Read `12 Monkeys → director → Terry Gilliam` as “Terry Gilliam directed *12 Monkeys*.” The subject is the film, the property is `director`, and the object is the person. The ontology tells the validator what those facts imply and which combinations conflict.

### 1. Disjoint classes

Two classes are *disjoint* when the same entity cannot belong to both. The ontology makes `Film`, `Person`, and `Company` disjoint in every pair. For example, `Bruce Willis → rdf:type → Person` and `Bruce Willis → rdf:type → Company` together trigger a finding. The validator shows both assertions so a repair method can decide which one to change.

### 2. Domain tells you what the subject is

The *domain* describes the entity on the left of a property. For example, `Sean Daniel → birthDate → "1951-08-15"` implies that Sean Daniel is a `Person` because `birthDate` has domain `Person`. If the graph also types him as a `Company`, the validator reports the birth-date assertion and the conflicting type assertion. A missing explicit `Person` type is allowed because the attribute itself supplies that type information.

### 3. Range tells you what the object is

For a relationship, the *range* describes the entity on the right. For example, `12 Monkeys → production → Charles Roven` implies that Charles Roven is a `Company`, while his explicit `Person` type conflicts with that implication. The separate `producer` property has range `Person`, so that credit is compatible with his type. Compatibility alone cannot tell us whether he actually produced the film.

Domain and range rules can also conflict with **each other**. Suppose *Example Film* links to the same entity, Alex, through both `director` and `production`. The first link implies Alex is a `Person`, and the second implies Alex is a `Company`. The validator can report both links even when Alex has no explicit type.

### 4. Relationships point to entities, and attributes store values

An *object property* such as `director` links to a graph entity. A link to the Terry Gilliam entity passes this check. Putting the plain text `"Terry Gilliam"` in the object position triggers an object-property value finding, even though the text names the right person.

A *datatype property* such as `runtime` stores a literal value. Its range specifies the kind of value allowed. The examples below are illustrative.

| Declared datatype | Property example | Accepted value | Value the validator flags |
|---|---|---|---|
| `xsd:string` | `genre` | Plain text `"Science fiction"` | A link to a genre entity |
| `xsd:double` | `runtime` | `"7740.0"^^xsd:double` | `"two hours"^^xsd:double` |
| `xsd:date` | `birthDate` | `"1951-08-15"^^xsd:date` | `"1951-02-30"^^xsd:date` |
| `xsd:nonNegativeInteger` | `employees` | `"188"^^xsd:nonNegativeInteger` | `"-1"^^xsd:nonNegativeInteger` |

Here `^^` labels the literal with its datatype. The validator checks both the label and whether the written value is valid for that datatype.

### 5. Functional properties allow at most one distinct value

A *functional* property allows zero or one distinct value per subject. The ontology declares `runtime`, `budget`, `gross`, `birthDate`, and `deathDate` functional. For example, the runtime values `7380.0` and `8160.0` for *Major Dundee* form a conflict even though both are valid numbers. Two spellings of the same number, such as doubles written `100` and `1E2`, agree.

The ontology has no minimum or maximum count for `director`. A film can therefore have no recorded director, one director, or multiple directors.

The ontology also links its terms to DBpedia and Wikidata. Those links map vocabularies. The validator applies the rules above to the benchmark's local terms. [Pinned movie ontology](https://github.com/ScaDS/KGI-Bench/blob/5d094603ee18331161c5e05770ccb7047420285a/benchmarks/kgi-bench-movie/ontology/movie-ontology.ttl)

## Rules and source results

| Check | Evidence behind one finding | `film_100` | `film_1k` |
|---|---|---:|---:|
| Explicit disjoint types | Two explicit type assertions for mutually disjoint classes | 6 | 45 |
| Domain conflict | An assertion that implies its subject's type and an explicit disjoint type | 3 | 63 |
| Object range conflict | A relationship that implies its object's type and an explicit disjoint type | 8 | 84 |
| Inferred type conflict | Two property assertions implying disjoint types for the same entity | 5 | 110 |
| Literal used as an object-property target | A relationship whose object is a literal | 0 | 0 |
| Datatype range violation | An attribute with an invalid literal, a mismatched datatype, or a resource value | 0 | 0 |
| Functional-property conflict | Two different valid values for the same subject and property | 11 | 36 |
| **Total findings** | | **33** | **338** |

The validator read 6,195 triples in `film_100` and 54,427 in `film_1k`. These are counts of evidence combinations, so a single underlying issue can produce several findings. For example, one conflicting type declaration can affect several credits, and four distinct values for one runtime produce six pairs. The datasets differ in size and coverage, so the raw totals describe these runs. They do not measure which dataset is more accurate.

### What the findings show

- **A type assertion can conflict with an attribute.** In `film_100`, Sean Daniel has an explicit `Company` type, while his `birthDate` and `birthPlace` each imply `Person`. Both attributes supply domain evidence.
- **Two relationships can jointly reveal a contradiction.** *Major Dundee* links Jerry Bresler through both `production` and `producer`. The first implies `Company`, the second `Person`. The pair remains a conflict even if both explicit type assertions are removed.
- **Valid numbers can still conflict.** *Major Dundee* has four runtime values, `7380.0`, `8160.0`, `9360.0`, and `16680.0`. They pass the datatype check and yield six functional-property pairs. The ontology alone cannot identify the appropriate value.
- **The older pilot reference needs requalification for the expanded experiment.** A separate run on its 6,175 triples returned 11 functional-property findings and zero findings in the other categories. Its earlier validation covered the original pilot rules. [Pilot reference evidence report](../data/validation/pilot-reference.json)

| Functional property | `film_100` affected records / pairs | `film_1k` affected records / pairs |
|---|---:|---:|
| `runtime` | 3 / 8 | 14 / 16 |
| `budget` | 2 / 2 | 10 / 10 |
| `gross` | 1 / 1 | 10 / 10 |
| `birthDate` | 0 / 0 | 0 / 0 |
| `deathDate` | 0 / 0 | 0 / 0 |

An affected record in this table is one subject–property combination. The same subject can appear in more than one row.

## Implementation decisions

1. **Read declarations from the ontology.** The code loads `owl:disjointWith`, domain and range declarations, object and datatype property declarations, and functional properties from the Turtle file. The pinned ontology declares three pairwise disjoint classes, eight object properties, fifteen datatype properties, and five functional properties.
2. **Track implied types with their source triples.** An assertion contributes its subject's declared domain and, for object properties with resource targets, its object's declared range. A missing type assertion is allowed. Multiple directors are allowed because `director` has no functional or cardinality restriction. Findings include explicit–explicit, explicit–inferred, and inferred–inferred contradictions.
3. **Check both spelling and value.** The CLI preserves literal spellings on input. Datatype validation checks strings, doubles, dates, and nonnegative integers as declared by the pinned ontology. It accepts plain untagged strings as `xsd:string` and requires the declared datatype on the other ranges. Functional checks compare valid values, so doubles written as `100` and `1E2` agree. Dates with explicit offsets are compared after normalization. Dates without an offset are compared as local dates. An invalid literal is reported under its datatype rule and skipped by functional comparison.
4. **Use the benchmark's local vocabulary.** The DBpedia and Wikidata equivalence declarations are mappings and are outside this validation profile. The command does not fetch external vocabularies or run a general OWL reasoner. Local integrity checks also cannot confirm factual truth when an assertion is structurally valid, as with a wrong director already typed as a person.
5. **Keep validation read-only and preserve the pilot's behavior.** The new command reports supporting assertions without selecting any repairs. The pilot generator and default comparison use the original pilot rules. Run the comparison with `--validator expanded` to turn single-triple and paired findings into repair constraints for all three methods. See the [CSP implementation guide](csp.md#2-how-validator-findings-become-constraints).

[Full validator](../validate_ontology.py) · [Rule regression test](../test_validate_ontology.py)
