"""Arguments for tool calls.

Happy-path arguments come from the config, else from the schema's own `examples`, `default`, `const`
or `enum`, else from the declared types and constraints. Robustness probes start from the happy-path
arguments and break one thing at a time.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from mcp_testkit.schemas import instance_errors, is_missing, resolve_pointer

ArgsSource = Literal["config", "examples", "synthesized"]

FORMAT_SAMPLES = {
    "email": "user@example.com",
    "uri": "https://example.com/",
    "url": "https://example.com/",
    "uri-reference": "https://example.com/",
    "iri": "https://example.com/",
    "hostname": "example.com",
    "ipv4": "192.0.2.1",
    "ipv6": "2001:db8::1",
    "date": "2026-01-15",
    "date-time": "2026-01-15T12:00:00Z",
    "time": "12:00:00Z",
    "duration": "PT1H",
    "uuid": "123e4567-e89b-42d3-a456-426614174000",
}

STRING_CANDIDATES = ["example", "a", "A", "1", "abc", "ABC", "a1", "A1", "abc123", "example-1", "example_1"]

MAX_DEPTH = 8


class CannotBuild(Exception):
    """No value can be built for a schema without help from the config."""


@dataclass(frozen=True)
class ArgsPlan:
    args: dict[str, Any] | None
    source: ArgsSource
    problem: str | None = None


def happy_arguments(schema: Any, configured: Mapping[str, Any] | None = None) -> ArgsPlan:
    """Arguments a correct server should accept. `args` is None when none could be built."""
    if configured is not None:
        return ArgsPlan(dict(configured), "config")
    if not isinstance(schema, dict):
        return ArgsPlan(
            {}, "synthesized", "the inputSchema is not an object, so the call carries no arguments"
        )
    builder = _Builder(schema)
    try:
        value = builder.build(schema, 0)
    except CannotBuild as exc:
        return ArgsPlan(None, "synthesized", f"{exc}; set [tools.<name>] args in the config")
    args = value if isinstance(value, dict) else {}
    source: ArgsSource = "synthesized" if builder.guessed else "examples"
    errors = instance_errors(args, schema, limit=1)
    if errors and not errors[0].startswith("schema is invalid"):
        return ArgsPlan(
            None,
            source,
            f"could not build arguments that match the inputSchema ({errors[0]}); set [tools.<name>] args",
        )
    return ArgsPlan(args, source)


class _Builder:
    def __init__(self, root: dict[str, Any]) -> None:
        self.root = root
        self.guessed = False

    def build(self, schema: Any, depth: int) -> Any:
        if depth > MAX_DEPTH:
            raise CannotBuild("the schema nests too deeply")
        if schema is True or schema == {}:
            self.guessed = True
            return "example"
        if not isinstance(schema, dict):
            raise CannotBuild("a property schema is neither an object nor true")
        schema = self._resolve(schema, depth)
        if "const" in schema:
            return schema["const"]
        examples = schema.get("examples")
        if isinstance(examples, list) and examples:
            return examples[0]
        if "default" in schema:
            return schema["default"]
        enum = schema.get("enum")
        if isinstance(enum, list) and enum:
            return enum[0]
        for key in ("anyOf", "oneOf"):
            options = schema.get(key)
            if isinstance(options, list) and options:
                usable = [
                    o for o in options if not (isinstance(o, dict) and o.get("type") == "null")
                ] or options
                rest = {k: v for k, v in schema.items() if k != key}
                return self.build(_merge(rest, usable[0]), depth + 1)
        all_of = schema.get("allOf")
        if isinstance(all_of, list) and all_of:
            merged = {k: v for k, v in schema.items() if k != "allOf"}
            for part in all_of:
                if isinstance(part, dict):
                    merged = _merge(merged, self._resolve(part, depth))
            return self.build(merged, depth + 1)
        kind = _primary_type(schema)
        if kind == "object":
            return self._object(schema, depth)
        if kind == "array":
            return self._array(schema, depth)
        if kind == "null":
            return None
        self.guessed = True
        if kind == "string":
            return _string(schema)
        if kind == "integer":
            return _number(schema, integer=True)
        if kind == "number":
            return _number(schema, integer=False)
        if kind == "boolean":
            return True
        raise CannotBuild(f"unknown JSON type {kind!r}")

    def _resolve(self, schema: dict[str, Any], depth: int) -> dict[str, Any]:
        for _ in range(MAX_DEPTH):
            ref = schema.get("$ref")
            if not isinstance(ref, str):
                return schema
            target = resolve_pointer(self.root, ref)
            if is_missing(target) or not isinstance(target, dict):
                raise CannotBuild(f"cannot resolve $ref {ref!r}")
            schema = _merge({k: v for k, v in schema.items() if k != "$ref"}, target)
        raise CannotBuild("$ref chain too long")

    def _object(self, schema: dict[str, Any], depth: int) -> dict[str, Any]:
        properties = schema.get("properties")
        properties = properties if isinstance(properties, dict) else {}
        required = [r for r in schema.get("required", []) if isinstance(r, str)]
        return {name: self.build(properties.get(name, True), depth + 1) for name in dict.fromkeys(required)}

    def _array(self, schema: dict[str, Any], depth: int) -> list[Any]:
        prefix = schema.get("prefixItems")
        if isinstance(prefix, list) and prefix:
            return [self.build(item, depth + 1) for item in prefix]
        min_items = schema.get("minItems")
        max_items = schema.get("maxItems")
        count = max(min_items if isinstance(min_items, int) else 0, 1)
        if isinstance(max_items, int):
            count = min(count, max_items)
        items = schema.get("items", True)
        return [self.build(items, depth + 1) for _ in range(count)]


def _merge(base: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in extra.items():
        if key == "properties" and isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = {**merged[key], **value}
        elif key == "required" and isinstance(value, list) and isinstance(merged.get(key), list):
            merged[key] = [*merged[key], *value]
        else:
            merged.setdefault(key, value)
    return merged


def _primary_type(schema: dict[str, Any]) -> str:
    kind = schema.get("type")
    if isinstance(kind, list):
        usable = [k for k in kind if isinstance(k, str) and k != "null"] or [
            k for k in kind if isinstance(k, str)
        ]
        kind = usable[0] if usable else None
    if isinstance(kind, str):
        return kind
    if "properties" in schema or "required" in schema:
        return "object"
    if "items" in schema or "prefixItems" in schema:
        return "array"
    return "string"


def _string(schema: dict[str, Any]) -> str:
    fmt = schema.get("format")
    value = FORMAT_SAMPLES.get(fmt, "example") if isinstance(fmt, str) else "example"
    raw_min, raw_max = schema.get("minLength"), schema.get("maxLength")
    min_len = raw_min if isinstance(raw_min, int) else 0
    max_len = raw_max if isinstance(raw_max, int) else None
    pattern = schema.get("pattern")
    candidates = [value, *STRING_CANDIDATES]
    regex: re.Pattern[str] | None = None
    if isinstance(pattern, str):
        try:
            regex = re.compile(pattern)
        except re.error:
            regex = None
    for candidate in candidates:
        fitted = _fit_length(candidate, min_len, max_len)
        if regex is None or regex.search(fitted):
            return fitted
    raise CannotBuild(f"cannot build a string matching the pattern {pattern!r}")


def _fit_length(value: str, min_len: int, max_len: int | None) -> str:
    if len(value) < min_len:
        value = value + "x" * (min_len - len(value))
    if max_len is not None and len(value) > max_len:
        value = value[:max_len]
    return value


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _number(schema: dict[str, Any], *, integer: bool) -> int | float:
    minimum, maximum = _num(schema.get("minimum")), _num(schema.get("maximum"))
    exclusive_min, exclusive_max = _num(schema.get("exclusiveMinimum")), _num(schema.get("exclusiveMaximum"))
    multiple = _num(schema.get("multipleOf"))
    value = 1.0
    if minimum is not None and value < minimum:
        value = minimum
    if exclusive_min is not None and value <= exclusive_min:
        value = exclusive_min + 1
    if maximum is not None and value > maximum:
        value = maximum
    if exclusive_max is not None and value >= exclusive_max:
        value = exclusive_max - (1 if integer else 0.5)
    if multiple:
        value = math.ceil(value / multiple) * multiple
    if integer:
        return math.ceil(value)
    return value


@dataclass(frozen=True)
class Probe:
    """One tools/call with deliberately unusual params. `tool` is empty for server-level probes."""

    tool: str
    label: str
    params: dict[str, Any]


def _from_code_points(*parts: int | str) -> str:
    return "".join(chr(part) if isinstance(part, int) else part for part in parts)


# Built from code points rather than typed as literals: bidi controls and zero-width characters in source code
# are invisible to a reviewer. The formatter is paused so each sample stays one readable group.
# fmt: off
UNICODE_SAMPLES: dict[str, str] = {
    "bidi controls and zero-width characters": _from_code_points(
        0x202E, "evil", 0x202C, " ", 0x2066, "x", 0x2069, " a", 0x200B, "b", 0x200C, "c", 0x200D, "d",
        0x2060, "e", 0xFEFF,
    ),
    "emoji ZWJ sequences and astral letters": _from_code_points(
        0x1F469, 0x200D, 0x1F469, 0x200D, 0x1F467, 0x200D, 0x1F466, " ",
        0x1F3F3, 0xFE0F, 0x200D, 0x1F308, " ",
        0x1D54C, 0x1D55F, 0x1D55A, 0x1D554, 0x1D560, 0x1D555, 0x1D556,
    ),
    "combining marks and mixed scripts": _from_code_points(
        "Z", 0x0337, 0x031B, "a", 0x0336, "l", 0x0334, "g", 0x0335, "o / ",
        0x041F, 0x0440, 0x0438, 0x043C, 0x0435, 0x0440, " ", 0x00B7, " ",
        0x4F8B, 0x5B50, " ", 0x00B7, " ",
        0x0645, 0x062B, 0x0627, 0x0644, " ", 0x00B7, " ",
        0x0909, 0x0926, 0x093E, 0x0939, 0x0930, 0x0923,
    ),
}
# fmt: on

NULL_BYTE_SAMPLES: dict[str, str] = {
    "a lone NUL byte": "\u0000",
    "a NUL byte inside text": "before\u0000after",
}

_WRONG_VALUES: list[Any] = [12345, "not-a-number", {"unexpected": "object"}, ["unexpected", "array"]]


def declared_types(schema: Any, root: Any) -> set[str]:
    """JSON types a property schema allows, following local $refs and anyOf/oneOf; empty when untyped."""
    if not isinstance(schema, dict):
        return set()
    ref = schema.get("$ref")
    if isinstance(ref, str):
        target = resolve_pointer(root, ref)
        return set() if is_missing(target) else declared_types(target, root)
    kind = schema.get("type")
    if isinstance(kind, str):
        return {kind}
    if isinstance(kind, list):
        return {k for k in kind if isinstance(k, str)}
    for key in ("anyOf", "oneOf"):
        options = schema.get(key)
        if isinstance(options, list):
            types: set[str] = set()
            for option in options:
                types |= declared_types(option, root)
            return types
    if isinstance(schema.get("enum"), list):
        return {_json_type(v) for v in schema["enum"]}
    return set()


def _json_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    return "object"


def _fits(value: Any, types: set[str]) -> bool:
    kind = _json_type(value)
    return kind in types or (kind == "integer" and "number" in types)


def _properties(schema: Any) -> dict[str, Any]:
    if isinstance(schema, dict) and isinstance(schema.get("properties"), dict):
        return dict(schema["properties"])
    return {}


def string_parameters(schema: Any) -> list[str]:
    return [name for name, prop in _properties(schema).items() if "string" in declared_types(prop, schema)]


def malformed_probes(tool: str, schema: Any, happy: Mapping[str, Any]) -> list[Probe]:
    probes: list[Probe] = []
    for name, prop in _properties(schema).items():
        types = declared_types(prop, schema)
        if not types:
            continue
        wrong = next((v for v in _WRONG_VALUES if not _fits(v, types)), None)
        if wrong is None:
            continue
        args = {**happy, name: wrong}
        label = f"{name} as {_json_type(wrong)} instead of {'/'.join(sorted(types))}"
        probes.append(Probe(tool, label, {"name": tool, "arguments": args}))
    probes.append(Probe(tool, "arguments sent as an array", {"name": tool, "arguments": ["unexpected"]}))
    return probes


def nameless_probe() -> Probe:
    return Probe("", "tools/call without a tool name", {"arguments": {}})


def missing_probes(tool: str, schema: Any, happy: Mapping[str, Any]) -> list[Probe]:
    required = schema.get("required", []) if isinstance(schema, dict) else []
    names = [r for r in dict.fromkeys(required) if isinstance(r, str)]
    probes = [
        Probe(
            tool,
            f"required {name!r} left out",
            {"name": tool, "arguments": {k: v for k, v in happy.items() if k != name}},
        )
        for name in names
    ]
    if names:
        probes.append(Probe(tool, "arguments left out", {"name": tool}))
    return probes


def oversized_probes(tool: str, schema: Any, happy: Mapping[str, Any], size: int) -> list[Probe]:
    text = "A" * size
    return [
        Probe(tool, f"{name} as a {size:,} byte string", {"name": tool, "arguments": {**happy, name: text}})
        for name in string_parameters(schema)
    ]


def unicode_probes(tool: str, schema: Any, happy: Mapping[str, Any]) -> list[Probe]:
    return [
        Probe(tool, f"{name} with {label}", {"name": tool, "arguments": {**happy, name: sample}})
        for name in string_parameters(schema)
        for label, sample in UNICODE_SAMPLES.items()
    ]


def null_byte_probes(tool: str, schema: Any, happy: Mapping[str, Any]) -> list[Probe]:
    return [
        Probe(tool, f"{name} with {label}", {"name": tool, "arguments": {**happy, name: sample}})
        for name in string_parameters(schema)
        for label, sample in NULL_BYTE_SAMPLES.items()
    ]
