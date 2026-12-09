"""Report integrity violations defined by the pinned movie ontology."""

import argparse
import calendar
import json
import re
from collections import defaultdict
from datetime import date
from itertools import combinations, product
from pathlib import Path

import rdflib
from rdflib import Graph, Literal
from rdflib.exceptions import ParserError
from rdflib.namespace import OWL, RDF, RDFS, XSD

from inspect_graph import DATA_DIR, disjoint_types


RULES = (
    "disjoint_types", "domain_conflict", "range_conflict", "inferred_type_conflict",
    "object_property_value", "datatype_range", "functional_property",
)
SUPPORTED_DATATYPES = {XSD.string, XSD.double, XSD.date, XSD.nonNegativeInteger}
DOUBLE = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
DATE = re.compile(r"(-?(?:[0-9]{4}|[1-9][0-9]{4,}))-([0-9]{2})-([0-9]{2})(Z|[+-][0-9]{2}:[0-9]{2})?")


def literal_value(term, datatype):
    """Return a comparable value for a valid literal, or None."""
    if not isinstance(term, Literal) or term.language or (term.datatype or XSD.string) != datatype:
        return None
    if datatype == XSD.string:
        return str(term)
    lexical = str(term).strip(" \t\r\n")
    if datatype == XSD.double:
        if lexical == "NaN":
            return "NaN"
        if lexical in {"INF", "+INF", "-INF"} or DOUBLE.fullmatch(lexical):
            return float(lexical)
    elif datatype == XSD.nonNegativeInteger:
        if re.fullmatch(r"[+-]?[0-9]+", lexical):
            digits = lexical.lstrip("+-").lstrip("0") or "0"
            if not lexical.startswith("-") or digits == "0":
                return digits
    elif datatype == XSD.date:
        match = DATE.fullmatch(lexical)
        if match is None:
            return None
        year, month, day = map(int, match.groups()[:3])
        if lexical.startswith("-") and year == 0:
            return None
        if not 1 <= month <= 12 or not 1 <= day <= calendar.monthrange(year, month)[1]:
            return None
        # Use Gregorian 400-year cycles for years outside datetime's range.
        cycles, cycle_year = divmod(year - 1, 400)
        minutes = (cycles * 146097 + date(cycle_year + 1, month, day).toordinal()) * 1440
        zone = match[4]
        if zone and zone != "Z":
            hours, mins = map(int, zone[1:].split(":"))
            if hours > 14 or mins >= 60 or (hours == 14 and mins):
                return None
            offset = hours * 60 + mins
            minutes += offset if zone.startswith("-") else -offset
        return (zone is not None, minutes)
    return None


def validate_ontology(graph, ontology, *, serialize_evidence=True):
    """Return findings with supporting triples, serialized for JSON by default."""
    findings = {rule: [] for rule in RULES}
    disjoint = disjoint_types(ontology)
    domains = defaultdict(set)
    for predicate, expected in ontology.subject_objects(RDFS.domain):
        domains[predicate].add(expected)
    ranges = defaultdict(set)
    for predicate, expected in ontology.subject_objects(RDFS.range):
        ranges[predicate].add(expected)
    object_properties = set(ontology.subjects(RDF.type, OWL.ObjectProperty))
    datatype_properties = set(ontology.subjects(RDF.type, OWL.DatatypeProperty))
    functional = set(ontology.subjects(RDF.type, OWL.FunctionalProperty))
    unsupported = {value for predicate in datatype_properties for value in ranges[predicate]} - SUPPORTED_DATATYPES
    if unsupported or functional - datatype_properties or any(len(ranges[p]) != 1 for p in functional):
        raise ValueError("The ontology uses datatype or functional rules outside the movie profile.")

    types = defaultdict(lambda: defaultdict(set))
    values = defaultdict(list)

    def terms(triple):
        return [term.n3() for term in triple] if serialize_evidence else triple

    for triple in sorted(graph):
        subject, predicate, obj = triple
        if predicate == RDF.type:
            types[subject][obj].add(("asserted", triple))
        for expected in sorted(domains.get(predicate, ())):
            types[subject][expected].add(("domain", triple))
        if predicate in object_properties:
            if isinstance(obj, Literal):
                findings["object_property_value"].append({"evidence": [terms(triple)]})
            else:
                for expected in sorted(ranges.get(predicate, ())):
                    types[obj][expected].add(("range", triple))
        if predicate in datatype_properties:
            for expected in sorted(ranges.get(predicate, ())):
                value = literal_value(obj, expected)
                if value is None:
                    findings["datatype_range"].append({"expected": expected.n3(), "evidence": [terms(triple)]})
                elif predicate in functional:
                    values[subject, predicate].append((value, triple))

    for entity, supports in sorted(types.items()):
        pairs = {(min(left, right), max(left, right)) for left in supports
                 for right in disjoint.get(left, ()) if right in supports}
        for left, right in sorted(pairs):
            for (left_via, first), (right_via, second) in product(sorted(supports[left]), sorted(supports[right])):
                via = {left_via, right_via}
                if via == {"asserted"}:
                    rule = "disjoint_types"
                elif "asserted" in via:
                    rule = next(iter(via - {"asserted"})) + "_conflict"
                else:
                    rule = "inferred_type_conflict"
                findings[rule].append({
                    "entity": entity.n3(), "types": [left.n3(), right.n3()],
                    "via": [left_via, right_via], "evidence": [terms(first), terms(second)],
                })

    for entries in values.values():
        for (left, first), (right, second) in combinations(entries, 2):
            if left != right:
                findings["functional_property"].append({"evidence": [terms(first), terms(second)]})
    return findings


def parse_nt(source=None, *, data=None, preserve_literals=True):
    if not preserve_literals:
        return Graph().parse(source, data=data, format="nt")
    normalize_literals = rdflib.NORMALIZE_LITERALS
    try:
        # RDFLib normally canonicalizes literals during parsing, which can hide invalid spellings.
        rdflib.NORMALIZE_LITERALS = False
        return Graph().parse(source, data=data, format="nt")
    finally:
        rdflib.NORMALIZE_LITERALS = normalize_literals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("graph", type=Path, help="N-Triples graph to validate")
    parser.add_argument("--ontology", type=Path, default=DATA_DIR / "schema/movie-ontology.ttl")
    args = parser.parse_args()

    try:
        graph = parse_nt(args.graph)
        ontology = Graph().parse(args.ontology, format="turtle")
        findings = validate_ontology(graph, ontology)
    except (OSError, ParserError, SyntaxError, ValueError) as error:
        parser.exit(1, f"Could not validate RDF: {error}\n")
    print(json.dumps({
        "graph": str(args.graph), "ontology": str(args.ontology), "triples": len(graph),
        "counts": {rule: len(rows) for rule, rows in findings.items()}, "findings": findings,
    }, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
