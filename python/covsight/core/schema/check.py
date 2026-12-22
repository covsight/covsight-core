"""
covsight/core/schema/check.py — a small JSON Schema checker.

It covers the keywords our own schemas use, so that checking a file does not
depend on an optional package.  A schema with any other keyword raises
:class:`NotImplementedError`: a rule is never skipped silently.
"""
from __future__ import annotations

from typing import Any, Iterator, Tuple

_TYPES = {
    "object":  lambda v: isinstance(v, dict),
    "array":   lambda v: isinstance(v, list),
    "string":  lambda v: isinstance(v, str),
    "boolean": lambda v: isinstance(v, bool),
    "integer": lambda v: (isinstance(v, int) and not isinstance(v, bool))
                         or (isinstance(v, float) and v.is_integer()),
}
_NO_RULE = {"$schema", "$id", "$defs", "title", "description"}
_RULES = {"$ref", "type", "enum", "required", "properties",
          "additionalProperties", "items", "minimum", "minLength", "maxLength"}


def schema_errors(value: Any, schema: dict) -> Iterator[Tuple[tuple, str]]:
    """Yield ``(path, message)`` for every place *value* breaks *schema*."""
    yield from _check(value, schema, schema, ())


def _check(value, schema, root, path):
    unknown = schema.keys() - _RULES - _NO_RULE
    if unknown:
        raise NotImplementedError(
            f"schema keywords not supported: {', '.join(sorted(unknown))}")

    if "$ref" in schema:
        target = root
        for key in schema["$ref"].removeprefix("#/").split("/"):
            target = target[key]
        yield from _check(value, target, root, path)
        return                      # draft 7: $ref hides its siblings

    if "type" in schema and not _TYPES[schema["type"]](value):
        yield path, f"{value!r} is not of type {schema['type']!r}"
        return                      # the other rules assume the type
    if "enum" in schema and value not in schema["enum"]:
        yield path, f"{value!r} is not one of {schema['enum']!r}"

    if isinstance(value, dict):
        props = schema.get("properties", {})
        for key in schema.get("required", ()):
            if key not in value:
                yield path, f"{key!r} is a required property"
        for key, item in value.items():
            if key in props:
                yield from _check(item, props[key], root, path + (key,))
            elif schema.get("additionalProperties", True) is False:
                yield path, (f"Additional properties are not allowed "
                             f"({key!r} was unexpected)")
    elif isinstance(value, list):
        if "items" in schema:
            for i, item in enumerate(value):
                yield from _check(item, schema["items"], root, path + (i,))
    elif isinstance(value, str):
        if len(value) < schema.get("minLength", 0):
            yield path, f"{value!r} is too short"
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            yield path, f"{value!r} is too long"
    elif "minimum" in schema and value < schema["minimum"]:
        yield path, f"{value!r} is less than the minimum of {schema['minimum']!r}"
