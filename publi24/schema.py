"""Validate the packaged schema subset used by search and detail."""
from datetime import datetime
from importlib.resources import files
import json
import re

from .http import Failure

SHAPES = json.loads(files("publi24").joinpath("fixtures/listing-schema.json").read_text())["$defs"]
TYPES = {str: "string", int: "number", float: "number", bool: "boolean",
         list: "array", dict: "object", type(None): "null"}


def warn(warnings, field):
    message = f"{field} is missing or malformed"
    if warnings is not None and message not in warnings:
        warnings.append(message)


def validate(row, kind, warnings=None, *, shapes=SHAPES):
    shape = shapes[kind]
    for field, rules in shape["properties"].items():
        required = field in shape["required"]
        value = row.get(field)
        valid = TYPES.get(type(value)) in rules["type"]
        if valid and isinstance(value, str):
            valid = (len(value.strip()) >= rules.get("minLength", 0)
                     and ("pattern" not in rules or re.match(rules["pattern"], value)))
            if valid and rules.get("format") == "date-time":
                try:
                    valid = datetime.fromisoformat(value).tzinfo is not None
                except ValueError:
                    valid = False
        path = f"{kind}.{field}"
        if required:
            if value is None or not valid:
                raise Failure(4, f"{path} is missing or malformed", "drift")
        elif not valid or value is None or value in ("", [], {}) or (
            isinstance(value, str) and not value.strip()
        ):
            warn(warnings, path)
            if not valid and field in row:
                row[field] = None
    return row
