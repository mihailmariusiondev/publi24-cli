#!/usr/bin/env python3
"""Generate and independently replay the schema with public captures under /tmp."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from publi24.cli import fixture
from publi24.http import Failure
from publi24.listings import detail_page, search_page
from publi24.schema import SHAPES, TYPES, validate

IDENTITY = ("id", "retrieved_utc", "source_url", "title", "url")
METADATA = ("body", "retrieved_utc", "source_url", "status")
OPTIONAL_TYPES = {
    "address_text": "string", "created_at": "string", "floor": "string", "land_m2": "number",
    "modified_at": "string", "previous_price": "number", "site_price_history": "array",
    "views": "number",
}


def samples(paths):
    for path in paths:
        if not path.resolve().is_relative_to("/tmp"):
            raise ValueError(f"Expected a capture under /tmp: {path}")
        capture = json.loads(path.read_text())
        yield capture.get("web", capture)


def rows(captures):
    for capture in captures:
        yield "response", capture
        url = capture["source_url"]
        if capture["status"] != 200 or "/anunturi/imobiliare/" not in url:
            continue
        if url.endswith(".html"):
            yield "detail", detail_page(capture)[0]
        else:
            for row in search_page(capture)["rows"]:
                yield "search", row


def schema(training):
    observed = defaultdict(lambda: defaultdict(set))
    counts = Counter()
    for kind, row in training:
        counts[kind] += 1
        for field in METADATA if kind == "response" else IDENTITY:
            if row.get(field) is None:
                raise ValueError(f"{kind} observation lacks required field {field}")
        for field, value in row.items():
            if kind != "response" or field in METADATA:
                observed[kind][field].add(TYPES[type(value)])
    listing_types = defaultdict(set)
    for kind in ("search", "detail"):
        for field, types in observed[kind].items():
            listing_types[field].update(types - {"null"})
    definitions = {}
    for kind, properties in sorted(observed.items()):
        required = METADATA if kind == "response" else IDENTITY
        fields = {}
        for field, types in sorted(properties.items()):
            if field not in required:
                types = listing_types[field] or {OPTIONAL_TYPES[field]}
                types = types | {"null"}
            fields[field] = {"type": sorted(types)}
        if kind != "response":
            for field in required:
                fields[field]["minLength"] = 1
            fields["id"]["pattern"] = "^[a-z0-9]{32}$"
            fields["url"]["pattern"] = "^https://www\\.publi24\\.ro/"
        fields["retrieved_utc"]["format"] = "date-time"
        fields["source_url"]["pattern"] = "^https://www\\.publi24\\.ro/"
        definitions[kind] = {"type": "object", "required": list(required), "properties": fields}
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", "$defs": definitions,
            "$comment": f"Generated from {counts['search']} search and {counts['detail']} detail observations."}


def test_real_holdout(training, held_out, shapes):
    trained_urls = {row["source_url"] for kind, row in training if kind == "response"}
    held_urls = {row["source_url"] for kind, row in held_out if kind == "response"}
    if not held_urls or trained_urls & held_urls:
        raise SystemExit("Use held-out response URLs disjoint from training")
    counts = Counter()
    for kind, row in held_out:
        validate(row.copy(), kind, [], shapes=shapes)
        counts[kind] += 1
    print(f"test_real_holdout: {dict(counts)} on {len(held_urls)} distinct URLs, 0 exit-4 errors")


def test_required_mutations(observations, shapes):
    counts = Counter()
    for kind, shape in shapes.items():
        bases = [row for name, row in observations if name == kind]
        recorded = len(bases)
        if recorded < 20:
            # Exercise detail on 20 distinct bases even when recorded details are scarce.
            for index in range(20 - recorded):
                row = bases[index % recorded]
                bases.append({**row, "description": None, "photo_urls": [], "floor": f"etaj {index}"})
        for index in range(20):
            row = bases[index * (len(bases) - 1) // 19]
            for field in shape["required"]:
                missing = row.copy()
                del missing[field]
                for invalid in (missing, {**row, field: ["changed"]}):
                    try:
                        validate(invalid, kind, [], shapes=shapes)
                    except Failure as exc:
                        if (exc.exit_code, exc.kind, str(exc)) != (
                            4, "drift", f"{kind}.{field} is missing or malformed"
                        ):
                            raise
                    else:
                        raise SystemExit(f"Undetected mutation of {kind}.{field}")
                    counts[kind] += 1
        print(f"{kind} mutation bases: {min(recorded, 20)} recorded, {max(20 - recorded, 0)} synthetic variants")
    print(f"test_required_mutations: {dict(counts)}, {sum(counts.values())} detected")


def test_optional_variants(observations, shapes):
    checks = 0
    for kind, row in observations:
        for field, rules in shapes[kind]["properties"].items():
            if field in shapes[kind]["required"]:
                continue
            missing = {key: value for key, value in row.items() if key != field}
            wrong = {"changed": True} if "object" not in rules["type"] else ["changed"]
            empty = {} if "object" in rules["type"] else [] if "array" in rules["type"] else ""
            for invalid in (missing, {**row, field: None}, {**row, field: empty}, {**row, field: wrong}):
                warnings = []
                validate(invalid, kind, warnings, shapes=shapes)
                assert f"{kind}.{field} is missing or malformed" in warnings
                checks += 1
        validate({**row, "new_site_key": "new field"}, kind, [], shapes=shapes)
        checks += 1
    print(f"test_optional_variants: {checks} checks, 0 exit-4 errors")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", action="store_true", help="Run the independent holdout and mutation checks")
    parser.add_argument("--hold-out", type=Path, nargs="+", help="Disjoint real capture URLs for --verify")
    parser.add_argument("capture", type=Path, nargs="*")
    options = parser.parse_args()
    training = list(rows([fixture("search"), fixture("detail"), *samples(options.capture)]))
    generated = schema(training)
    if options.verify:
        if generated["$defs"] != SHAPES:
            raise SystemExit("Installed schema differs from the schema generated on training data")
        held_out = list(rows(samples(options.hold_out or [])))
        test_real_holdout(training, held_out, SHAPES)
        test_required_mutations(held_out + training, SHAPES)
        test_optional_variants(held_out, SHAPES)
        for kind, shape in SHAPES.items():
            expected = [row for name, row in training + held_out if name == kind]
            for field in shape["required"]:
                assert all(row.get(field) is not None for row in expected), (kind, field)
            print(f"{kind}: each of {len(shape['required'])} required fields present and non-null in {len(expected)}/{len(expected)} samples")
    else:
        print(json.dumps(generated, indent=2))
