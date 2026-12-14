from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from mcp_testkit.argsynth import (
    NULL_BYTE_SAMPLES,
    UNICODE_SAMPLES,
    happy_arguments,
    malformed_probes,
    missing_probes,
    nameless_probe,
    null_byte_probes,
    oversized_probes,
    string_parameters,
    unicode_probes,
)


def obj(properties: dict[str, Any], required: list[str] | None = None, **extra: Any) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "object", "properties": properties, **extra}
    if required is not None:
        schema["required"] = required
    return schema


def test_examples_are_preferred_and_marked_as_examples() -> None:
    plan = happy_arguments(obj({"city": {"type": "string", "examples": ["Warsaw"]}}, ["city"]))
    assert plan.args == {"city": "Warsaw"}
    assert plan.source == "examples"


def test_config_arguments_win() -> None:
    plan = happy_arguments(obj({"city": {"type": "string"}}, ["city"]), {"city": "Gdansk"})
    assert plan.args == {"city": "Gdansk"}
    assert plan.source == "config"


@pytest.mark.parametrize(
    ("prop", "expected"),
    [
        ({"const": "fixed"}, "fixed"),
        ({"type": "integer", "default": 7}, 7),
        ({"enum": ["metric", "imperial"]}, "metric"),
    ],
)
def test_const_default_and_enum_count_as_examples(prop: dict[str, Any], expected: Any) -> None:
    plan = happy_arguments(obj({"x": prop}, ["x"]))
    assert plan.args == {"x": expected}
    assert plan.source == "examples"


@pytest.mark.parametrize(
    ("prop", "expected"),
    [
        ({"type": "string"}, "example"),
        ({"type": "string", "format": "email"}, "user@example.com"),
        ({"type": "string", "minLength": 10}, "examplexxx"),
        ({"type": "string", "maxLength": 3}, "exa"),
        ({"type": "string", "pattern": "^[A-Z]{3}$"}, "ABC"),
        ({"type": "integer"}, 1),
        ({"type": "integer", "minimum": 5}, 5),
        ({"type": "integer", "exclusiveMinimum": 1}, 2),
        ({"type": "integer", "maximum": 0}, 0),
        ({"type": "integer", "minimum": 7, "multipleOf": 5}, 10),
        ({"type": "number", "exclusiveMaximum": 1}, 0.5),
        ({"type": "boolean"}, True),
        ({"type": ["null", "string"]}, "example"),
        ({"type": "array", "items": {"type": "string"}, "minItems": 2}, ["example", "example"]),
        ({"type": "object", "properties": {"a": {"type": "integer"}}, "required": ["a"]}, {"a": 1}),
        ({"anyOf": [{"type": "null"}, {"type": "integer", "minimum": 3}]}, 3),
    ],
)
def test_values_are_built_from_types_and_constraints(prop: dict[str, Any], expected: Any) -> None:
    plan = happy_arguments(obj({"x": prop}, ["x"]))
    assert plan.problem is None
    assert plan.args == {"x": expected}
    assert plan.source == "synthesized"


def test_only_required_properties_are_filled() -> None:
    plan = happy_arguments(obj({"a": {"type": "string"}, "b": {"type": "string"}}, ["b"]))
    assert plan.args == {"b": "example"}


def test_local_refs_are_followed() -> None:
    schema = obj(
        {"item": {"$ref": "#/$defs/Item"}},
        ["item"],
        **{
            "$defs": {"Item": {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]}}
        },
    )
    assert happy_arguments(schema).args == {"item": {"n": 1}}


def test_unbuildable_pattern_names_the_pattern() -> None:
    plan = happy_arguments(obj({"code": {"type": "string", "pattern": "^\\d{4}-[a-z]{2}$"}}, ["code"]))
    assert plan.args is None
    assert plan.problem is not None
    assert "pattern" in plan.problem


def test_an_invalid_schema_still_gets_arguments() -> None:
    schema = obj({"q": {"type": "string"}, "limit": {"type": "integer", "minimum": "1"}}, ["q"])
    plan = happy_arguments(schema)
    assert plan.args == {"q": "example"}
    assert plan.problem is None


def test_required_name_without_a_property_gets_a_string() -> None:
    plan = happy_arguments(obj({"title": {"type": "string"}}, ["title", "tags"]))
    assert plan.args == {"title": "example", "tags": "example"}


def test_a_non_object_schema_means_no_arguments() -> None:
    plan = happy_arguments(None)
    assert plan.args == {}
    assert plan.problem is not None


SCHEMA = obj(
    {
        "query": {"type": "string"},
        "limit": {"type": "integer"},
        "tags": {"type": "array", "items": {"type": "string"}},
        "unit": {"enum": ["g", "kg"]},
        "anything": {},
    },
    ["query", "limit"],
)
HAPPY = {"query": "example", "limit": 1}


def test_malformed_probes_change_one_type_at_a_time() -> None:
    probes = malformed_probes("search", SCHEMA, HAPPY)
    by_label = {p.label: p.params["arguments"] for p in probes}
    assert by_label["query as integer instead of string"]["query"] == 12345
    assert by_label["limit as string instead of integer"]["limit"] == "not-a-number"
    assert by_label["tags as integer instead of array"]["tags"] == 12345
    assert by_label["unit as integer instead of string"]["unit"] == 12345
    assert by_label["arguments sent as an array"] == ["unexpected"]
    assert not any("anything" in label for label in by_label)  # untyped: any value is valid
    assert all(p.params["name"] == "search" for p in probes)


def test_missing_probes_drop_each_required_name_and_then_all_arguments() -> None:
    probes = missing_probes("search", SCHEMA, HAPPY)
    assert [p.params.get("arguments") for p in probes] == [{"limit": 1}, {"query": "example"}, None]
    assert "arguments" not in probes[-1].params


def test_string_probes_cover_every_string_parameter() -> None:
    assert string_parameters(SCHEMA) == ["query", "unit"]
    assert len(oversized_probes("search", SCHEMA, HAPPY, 1024)) == 2
    assert len(oversized_probes("search", SCHEMA, HAPPY, 1024)[0].params["arguments"]["query"]) == 1024
    assert len(unicode_probes("search", SCHEMA, HAPPY)) == 2 * len(UNICODE_SAMPLES)
    nul = null_byte_probes("search", SCHEMA, HAPPY)
    assert len(nul) == 2 * len(NULL_BYTE_SAMPLES)
    assert all("\u0000" in p.params["arguments"][p.label.split()[0]] for p in nul)


def test_unicode_samples_hold_what_their_labels_promise() -> None:
    bidi = UNICODE_SAMPLES["bidi controls and zero-width characters"]
    assert chr(0x202E) in bidi  # right-to-left override
    assert chr(0x200B) in bidi  # zero-width space
    astral = UNICODE_SAMPLES["emoji ZWJ sequences and astral letters"]
    assert any(ord(ch) > 0xFFFF for ch in astral)
    assert chr(0x200D) in astral  # zero-width joiner
    combining = UNICODE_SAMPLES["combining marks and mixed scripts"]
    assert any(0x0300 <= ord(ch) <= 0x036F for ch in combining)


def test_probe_samples_are_not_typed_as_literals_in_the_source() -> None:
    # A reviewer cannot see bidi or zero-width characters, so the source must spell them as code points.
    source = (Path(__file__).parents[2] / "src" / "mcp_testkit" / "argsynth.py").read_text(encoding="utf-8")
    assert source.isascii()


def test_the_nameless_probe_has_no_name() -> None:
    probe = nameless_probe()
    assert "name" not in probe.params
    assert probe.tool == ""
