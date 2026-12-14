"""Schema lint: static checks on the listed definitions; no tool is called (SPEC.md section 3.2)."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from typing import Any

from mcp_testkit.calls import wire_problem
from mcp_testkit.checks.base import CheckContext, Recorder, check
from mcp_testkit.schemas import as_dict, as_list, dialect_name, schema_problem, unresolved_local_refs

SEP_986 = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
PORTABLE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
VISIBLE_CONTROLS = {"\n", "\r", "\t"}


def _tool_definitions(ctx: CheckContext, rec: Recorder) -> list[dict[str, Any]] | None:
    listing = ctx.inventory.tools
    if listing.error is not None:
        rec.skip(f"tools/list failed ({listing.error}); protocol.tools reports it")
        return None
    definitions = listing.objects()
    if not definitions:
        rec.skip("the server lists no tools")
        return None
    return definitions


def _subject(tool: dict[str, Any], index: int) -> str:
    name = tool.get("name")
    return f"tool:{name}" if isinstance(name, str) and name else f"tool #{index + 1}"


@check(
    "schema.json-schema",
    "inputSchema is valid JSON Schema",
    'Every inputSchema (and outputSchema) is valid JSON Schema with "type": "object" at the root.',
)
async def json_schema(ctx: CheckContext, rec: Recorder) -> None:
    definitions = _tool_definitions(ctx, rec)
    if definitions is None:
        return
    for index, tool in enumerate(definitions):
        for field in ("inputSchema", "outputSchema"):
            if field not in tool or (field == "outputSchema" and tool[field] is None):
                continue
            problem = _schema_problem(tool[field], field)
            if problem is not None:
                rec.fail(_subject(tool, index), problem)
    rec.passed(f"{len(definitions)} tool schemas are valid JSON Schema")


def _schema_problem(schema: Any, field: str) -> str | None:
    if not isinstance(schema, dict):
        return f"{field} is not a JSON object"
    if schema.get("type") != "object":
        return f'{field} needs "type": "object" at its root (found {schema.get("type")!r})'
    problem = schema_problem(schema)
    if problem is not None:
        return f"{field} is not valid JSON Schema ({dialect_name(schema)}): {problem}"
    missing = unresolved_local_refs(schema)
    if missing:
        return f"{field} has $ref values that point nowhere: {', '.join(missing)}"
    return None


@check(
    "schema.required",
    "Required fields are present",
    "Each definition carries the MCP Tool fields, and every name in `required` is defined in `properties`.",
)
async def required_fields(ctx: CheckContext, rec: Recorder) -> None:
    definitions = _tool_definitions(ctx, rec)
    if definitions is None:
        return
    for index, tool in enumerate(definitions):
        subject = _subject(tool, index)
        problem = wire_problem("tools/list", ctx.protocol_version, {"tools": [tool]})
        if problem is not None:
            rec.fail(
                subject, f"the definition does not match the MCP Tool type: {problem.replace('tools.0.', '')}"
            )
        schema = tool.get("inputSchema")
        if isinstance(schema, dict):
            _required_problems(rec, subject, schema, "inputSchema", 0)
    rec.passed(f"{len(definitions)} tool definitions are complete")


def _required_problems(rec: Recorder, subject: str, schema: dict[str, Any], path: str, depth: int) -> None:
    if depth > 6:
        return
    properties = as_dict(schema.get("properties"))
    required = schema.get("required")
    if isinstance(required, list):
        for name, count in Counter(r for r in required if isinstance(r, str)).items():
            if count > 1:
                rec.fail(subject, f"{path}.required lists {name!r} {count} times")
            if name not in properties:
                rec.fail(
                    subject,
                    f"{path}.required lists {name!r}, which is not defined in {path}.properties, "
                    "so a client cannot know its type",
                )
    for name, prop in properties.items():
        if isinstance(prop, dict):
            _required_problems(rec, subject, prop, f"{path}.properties.{name}", depth + 1)


def _invisible(text: str) -> list[str]:
    found = {
        f"U+{ord(ch):04X}"
        for ch in text
        if unicodedata.category(ch) in ("Cc", "Cf") and ch not in VISIBLE_CONTROLS
    }
    return sorted(found)


def _described(value: Any) -> bool:
    return (
        isinstance(value, dict)
        and isinstance(value.get("description"), str)
        and bool(value["description"].strip())
    )


@check(
    "schema.descriptions",
    "Descriptions exist and are within bounds",
    "Every tool is described, within length bounds; so are parameters, prompts and prompt arguments.",
)
async def descriptions(ctx: CheckContext, rec: Recorder) -> None:
    definitions = _tool_definitions(ctx, rec)
    if definitions is None:
        return
    lint = ctx.config.lint
    for index, tool in enumerate(definitions):
        subject = _subject(tool, index)
        description = tool.get("description")
        if not isinstance(description, str) or not description.strip():
            rec.fail(subject, "has no description, so a model has only the name to decide when to call it")
        else:
            length = len(description.strip())
            if length < lint.description_min:
                rec.warn(
                    subject, f"its description is {length} characters, shorter than {lint.description_min}"
                )
            elif length > lint.description_max:
                rec.warn(
                    subject,
                    f"its description is {length} characters, longer than {lint.description_max}; "
                    "the whole text is sent to the model on every turn",
                )
            hidden = _invisible(description)
            if hidden:
                rec.warn(
                    subject,
                    f"its description contains invisible or control characters ({', '.join(hidden)}), "
                    "which can hide text from human reviewers",
                )
        schema = tool.get("inputSchema")
        properties = schema.get("properties") if isinstance(schema, dict) else None
        if isinstance(properties, dict):
            missing = [name for name, prop in properties.items() if not _described(prop)]
            if missing:
                rec.warn(subject, f"parameters without a description: {', '.join(missing)}")
            for name, prop in properties.items():
                if _described(prop) and _invisible(prop["description"]):
                    rec.warn(subject, f"the description of parameter {name!r} contains invisible characters")
    prompts = ctx.inventory.prompts.objects() if ctx.inventory.prompts else []
    for prompt in prompts:
        subject = f"prompt:{prompt.get('name')}"
        if not _described(prompt):
            rec.warn(subject, "has no description")
        arguments = as_list(prompt.get("arguments"))
        missing = [str(a.get("name")) for a in arguments if isinstance(a, dict) and not _described(a)]
        if missing:
            rec.warn(subject, f"arguments without a description: {', '.join(missing)}")
    rec.passed(f"{len(definitions)} tools and {len(prompts)} prompts are described")


def _style(name: str) -> str | None:
    if "." in name:
        return "dotted"
    if "-" in name:
        return "kebab-case"
    if "_" in name:
        return "snake_case" if name == name.lower() else "Mixed_Underscore"
    if name == name.lower():
        return None  # one lowercase word fits any style
    return "camelCase" if name[0].islower() else "PascalCase"


@check(
    "schema.naming",
    "Names follow conventions",
    "Tool names follow SEP-986, are portable across LLM tool-calling APIs, and share one naming style.",
)
async def naming(ctx: CheckContext, rec: Recorder) -> None:
    definitions = _tool_definitions(ctx, rec)
    if definitions is None:
        return
    names = [t["name"] for t in definitions if isinstance(t.get("name"), str)]
    styles: dict[str, list[str]] = {}
    for name in dict.fromkeys(names):
        subject = f"tool:{name}"
        if not SEP_986.match(name):
            rec.fail(
                subject,
                f"the name {name!r} breaks SEP-986 (1 to 128 characters from A-Z, a-z, 0-9, _, - and .): "
                f"it {_naming_reason(name)}",
            )
            continue
        if not PORTABLE.match(name):
            rec.warn(
                subject,
                f"the name {name!r} is valid MCP but not portable: "
                "some LLM tool-calling APIs accept only letters, "
                "digits, _ and -, up to 64 characters",
            )
        style = _style(name)
        if style is not None:
            styles.setdefault(style, []).append(name)
    if len(styles) > 1:
        mix = "; ".join(f"{style}: {', '.join(found[:3])}" for style, found in sorted(styles.items()))
        rec.warn("server", f"tool names mix naming styles ({mix})")
    rec.passed(f"{len(set(names))} tool names follow SEP-986 and one style")


def _naming_reason(name: str) -> str:
    if not name:
        return "is empty"
    if len(name) > 128:
        return f"is {len(name)} characters long"
    bad = sorted({ch for ch in name if not re.fullmatch(r"[A-Za-z0-9._-]", ch)})
    return "contains " + ", ".join(repr(ch) for ch in bad)


@check(
    "schema.duplicates",
    "No duplicate names",
    "No two tools, prompts or resources share a name or URI.",
)
async def duplicates(ctx: CheckContext, rec: Recorder) -> None:
    definitions = _tool_definitions(ctx, rec)
    if definitions is None:
        return
    names = Counter(t["name"] for t in definitions if isinstance(t.get("name"), str))
    for name, count in names.items():
        if count > 1:
            rec.fail(
                f"tool:{name}", f"is listed {count} times; a client keeps one definition and drops the others"
            )
    by_lower: dict[str, set[str]] = {}
    for name in names:
        by_lower.setdefault(name.lower(), set()).add(name)
    for variants in by_lower.values():
        if len(variants) > 1:
            rec.warn("server", f"tool names differ only by case: {', '.join(sorted(variants))}")
    prompts = ctx.inventory.prompts.objects() if ctx.inventory.prompts else []
    for name, count in Counter(p.get("name") for p in prompts if isinstance(p.get("name"), str)).items():
        if count > 1:
            rec.fail(f"prompt:{name}", f"is listed {count} times")
    resources = ctx.inventory.resources.objects() if ctx.inventory.resources else []
    for uri, count in Counter(r.get("uri") for r in resources if isinstance(r.get("uri"), str)).items():
        if count > 1:
            rec.fail(f"resource:{uri}", f"is listed {count} times")
    rec.passed(f"{len(names)} tool names, {len(prompts)} prompts and {len(resources)} resources, all unique")
