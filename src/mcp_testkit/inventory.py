"""Raw listings of tools, resources, resource templates and prompts, following pagination.

Listings are kept as plain JSON objects: a non-conformant server must still be linted tool by tool,
which typed parsing of the whole page would prevent.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from mcp_testkit.connection import Connection

MAX_PAGES = 100


@dataclass
class Listing:
    method: str
    items: list[Any] = field(default_factory=list)
    error: str | None = None
    problems: list[str] = field(default_factory=list)
    pages: int = 0
    error_code: int | None = None

    def objects(self) -> list[dict[str, Any]]:
        return [item for item in self.items if isinstance(item, dict)]


async def list_all(connection: Connection, method: str, key: str, timeout: float) -> Listing:
    listing = Listing(method)
    cursor: str | None = None
    seen: set[str] = set()
    while True:
        if listing.pages >= MAX_PAGES:
            listing.problems.append(f"{method} did not end after {MAX_PAGES} pages")
            return listing
        reply = await connection.request(method, {"cursor": cursor} if cursor else None, timeout=timeout)
        listing.pages += 1
        if not reply.ok or reply.result is None:
            listing.error = reply.short()
            listing.error_code = reply.code
            return listing
        page = reply.result.get(key)
        if not isinstance(page, list):
            listing.problems.append(f"{method} returned a result without a {key!r} list")
            return listing
        listing.items.extend(page)
        next_cursor = reply.result.get("nextCursor")
        if next_cursor is None:
            return listing
        if not isinstance(next_cursor, str):
            listing.problems.append(f"{method} returned a nextCursor that is not a string: {next_cursor!r}")
            return listing
        if next_cursor in seen:
            listing.problems.append(
                f"{method} repeated the cursor {next_cursor!r}; pagination would never end"
            )
            return listing
        seen.add(next_cursor)
        cursor = next_cursor


@dataclass
class Inventory:
    tools: Listing
    resources: Listing | None = None
    templates: Listing | None = None
    prompts: Listing | None = None

    def unique_tools(self) -> list[dict[str, Any]]:
        """One definition per tool name, the earliest listed; entries without a string name are left out."""
        chosen: dict[str, dict[str, Any]] = {}
        for tool in self.tools.objects():
            name = tool.get("name")
            if isinstance(name, str) and name not in chosen:
                chosen[name] = tool
        return list(chosen.values())

    def tool(self, name: str) -> dict[str, Any] | None:
        for tool in self.unique_tools():
            if tool.get("name") == name:
                return tool
        return None


async def gather_inventory(connection: Connection, capabilities: dict[str, Any], timeout: float) -> Inventory:
    tools = await list_all(connection, "tools/list", "tools", timeout)
    inventory = Inventory(tools=tools)
    if "resources" in capabilities:
        inventory.resources = await list_all(connection, "resources/list", "resources", timeout)
        inventory.templates = await list_all(
            connection, "resources/templates/list", "resourceTemplates", timeout
        )
    if "prompts" in capabilities:
        inventory.prompts = await list_all(connection, "prompts/list", "prompts", timeout)
    return inventory
