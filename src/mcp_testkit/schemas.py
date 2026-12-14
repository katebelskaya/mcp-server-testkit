"""JSON Schema helpers: dialect selection, schema validity, instance validation and local `$ref` checks."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from jsonschema.protocols import Validator
from jsonschema.validators import validator_for

DEFAULT_DIALECT = "https://json-schema.org/draft/2020-12/schema"


def validator_class(schema: Any) -> type[Validator]:
    """The validator for the schema's `$schema` dialect; draft 2020-12 (the MCP default) otherwise."""
    if isinstance(schema, dict) and isinstance(schema.get("$schema"), str):
        cls: type[Validator] = validator_for(schema, default=Draft202012Validator)
        return cls
    return Draft202012Validator


def dialect_name(schema: Any) -> str:
    if isinstance(schema, dict) and isinstance(schema.get("$schema"), str):
        return str(schema["$schema"])
    return "draft 2020-12"


def schema_problem(schema: Any) -> str | None:
    """Why `schema` is not a valid JSON Schema in its dialect, or None when it is."""
    try:
        validator_class(schema).check_schema(schema)
    except SchemaError as exc:
        path = "/".join(str(part) for part in exc.absolute_path) or "(root)"
        return f"{exc.message} (at {path})"
    return None


def instance_errors(instance: Any, schema: Any, limit: int = 3) -> list[str]:
    """Errors of `instance` against `schema`; an invalid schema gives one 'schema is invalid' entry."""
    problem = schema_problem(schema)
    if problem is not None:
        return [f"schema is invalid: {problem}"]
    validator = validator_class(schema)(schema)
    errors: list[str] = []
    for error in sorted(validator.iter_errors(instance), key=lambda e: list(map(str, e.absolute_path))):
        where = "/".join(str(part) for part in error.absolute_path)
        errors.append(f"{where}: {error.message}" if where else error.message)
        if len(errors) >= limit:
            break
    return errors


def unresolved_local_refs(schema: Any) -> list[str]:
    """Local `$ref` values (starting with '#') that do not point at anything inside the schema."""
    missing: list[str] = []
    for ref in _refs(schema):
        if ref.startswith("#") and resolve_pointer(schema, ref) is _MISSING:
            missing.append(ref)
    return missing


_MISSING = object()


def resolve_pointer(root: Any, ref: str) -> Any:
    """Follow a local JSON pointer such as '#/$defs/Item'; returns a sentinel when it points nowhere."""
    if ref in ("#", ""):
        return root
    if not ref.startswith("#/"):
        return _MISSING
    node = root
    for raw in ref[2:].split("/"):
        part = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(node, dict) and part in node:
            node = node[part]
        elif isinstance(node, list) and part.isdigit() and int(part) < len(node):
            node = node[int(part)]
        else:
            return _MISSING
    return node


def is_missing(value: Any) -> bool:
    return value is _MISSING


def as_dict(value: Any) -> dict[str, Any]:
    """`value` when it is a JSON object, else an empty one."""
    return value if isinstance(value, dict) else {}


def as_list(value: Any) -> list[Any]:
    """`value` when it is a JSON array, else an empty one."""
    return value if isinstance(value, list) else []


def _refs(node: Any) -> Iterator[str]:
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str):
            yield ref
        for value in node.values():
            yield from _refs(value)
    elif isinstance(node, list):
        for value in node:
            yield from _refs(value)
