#!/usr/bin/env python3
"""Generate the schema, or check the installed one on other pages, with public captures under /tmp."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from publi24.cli import fixture
from publi24.listings import detail_page, search_page
from publi24.schema import SHAPES, TYPES, validate

IDENTITY = ("id", "retrieved_utc", "source_url", "title", "url")
METADATA = ("body", "retrieved_utc", "source_url", "status")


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
                types = listing_types[field] or set(SHAPES[kind]["properties"][field]["type"])  # seen in no capture: as installed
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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", action="store_true", help="Check the installed schema on the --hold-out captures")
    parser.add_argument("--hold-out", type=Path, nargs="+", help="Disjoint real capture URLs for --verify")
    parser.add_argument("capture", type=Path, nargs="*")
    options = parser.parse_args()
    training = list(rows([fixture("search"), fixture("detail"), *samples(options.capture)]))
    generated = schema(training)
    if options.verify:
        if generated["$defs"] != SHAPES:
            raise SystemExit("Installed schema differs from the schema generated on training data")
        test_real_holdout(training, list(rows(samples(options.hold_out or []))), SHAPES)
    else:
        print(json.dumps(generated, indent=2))
