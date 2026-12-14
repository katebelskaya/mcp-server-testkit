"""Recipe box: a small, well-behaved MCP server, the passing fixture of mcp-server-testkit.

Every tool has a description, typed parameters with descriptions and examples, validated input and
handlers that never block the event loop. The data is a handful of synthetic recipes defined below.

    python examples/good_server/server.py                      # stdio
    python examples/good_server/server.py --http --port 8765   # Streamable HTTP on http://127.0.0.1:8765/mcp
"""

from __future__ import annotations

import argparse
from typing import Annotated, Literal

import anyio
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field


class Ingredient(BaseModel):
    name: str
    amount: float
    unit: str


class Recipe(BaseModel):
    id: str
    title: str
    servings: int
    minutes: int
    tags: list[str]
    ingredients: list[Ingredient]
    steps: list[str]


def _recipe(
    rid: str,
    title: str,
    servings: int,
    minutes: int,
    tags: list[str],
    ingredients: list[tuple[str, float, str]],
    steps: list[str],
) -> Recipe:
    return Recipe(
        id=rid,
        title=title,
        servings=servings,
        minutes=minutes,
        tags=tags,
        ingredients=[Ingredient(name=n, amount=a, unit=u) for n, a, u in ingredients],
        steps=steps,
    )


RECIPES: dict[str, Recipe] = {
    r.id: r
    for r in [
        _recipe(
            "shakshuka",
            "Shakshuka",
            2,
            25,
            ["vegetarian", "breakfast"],
            [("eggs", 4, "piece"), ("canned tomatoes", 400, "g"), ("onion", 1, "piece"), ("cumin", 1, "tsp")],
            [
                "Soften the onion.",
                "Add tomatoes and cumin, simmer 10 minutes.",
                "Crack in the eggs, cover, cook 6.",
            ],
        ),
        _recipe(
            "pierogi-ruskie",
            "Pierogi ruskie",
            4,
            90,
            ["vegetarian", "dinner"],
            [("flour", 500, "g"), ("potatoes", 600, "g"), ("twarog cheese", 250, "g"), ("onion", 2, "piece")],
            ["Make the dough.", "Mash potatoes with cheese and fried onion.", "Fill, seal, boil 3 minutes."],
        ),
        _recipe(
            "lentil-soup",
            "Red lentil soup",
            4,
            35,
            ["vegan", "soup"],
            [
                ("red lentils", 250, "g"),
                ("carrot", 2, "piece"),
                ("vegetable stock", 1.2, "l"),
                ("lemon", 1, "piece"),
            ],
            ["Sweat carrot.", "Add lentils and stock, simmer 20 minutes.", "Blend, finish with lemon."],
        ),
        _recipe(
            "oat-pancakes",
            "Oat pancakes",
            2,
            20,
            ["vegetarian", "breakfast"],
            [
                ("rolled oats", 120, "g"),
                ("milk", 250, "ml"),
                ("eggs", 2, "piece"),
                ("baking powder", 1, "tsp"),
            ],
            ["Blend everything.", "Rest 5 minutes.", "Fry small pancakes, 2 minutes a side."],
        ),
    ]
}

PANTRY: set[str] = {"eggs", "flour", "onion", "milk", "rolled oats", "red lentils", "lemon"}

MASS_G: dict[str, float] = {"g": 1.0, "kg": 1000.0, "oz": 28.349523125, "lb": 453.59237}
VOLUME_ML: dict[str, float] = {"ml": 1.0, "l": 1000.0, "cup": 240.0, "tbsp": 15.0, "tsp": 5.0}
Unit = Literal["g", "kg", "oz", "lb", "ml", "l", "cup", "tbsp", "tsp"]

mcp = MCPServer(
    name="recipe-box",
    version="1.0.0",
    instructions="Search recipes, scale them to a number of servings, convert units and check the pantry.",
)


class RecipeSummary(BaseModel):
    id: str
    title: str
    minutes: int
    tags: list[str]


class SearchResults(BaseModel):
    query: str
    results: list[RecipeSummary]


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
def search_recipes(
    query: Annotated[
        str,
        Field(
            min_length=1,
            max_length=200,
            description="Words to look for in recipe titles and tags.",
            examples=["breakfast"],
        ),
    ],
    max_results: Annotated[
        int, Field(ge=1, le=20, description="Largest number of recipes to return.", examples=[5])
    ] = 5,
) -> SearchResults:
    """Find recipes whose title or tags contain all the words of the query."""
    words = query.lower().split()
    hits = [
        RecipeSummary(id=r.id, title=r.title, minutes=r.minutes, tags=r.tags)
        for r in RECIPES.values()
        if all(w in (r.title.lower() + " " + " ".join(r.tags)) for w in words)
    ]
    return SearchResults(query=query, results=hits[:max_results])


class ScaledRecipe(BaseModel):
    id: str
    title: str
    servings: int
    ingredients: list[Ingredient]


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
def scale_recipe(
    recipe_id: Annotated[
        str,
        Field(
            min_length=1,
            max_length=64,
            description="Recipe id, as returned by search_recipes.",
            examples=["shakshuka"],
        ),
    ],
    servings: Annotated[
        int, Field(ge=1, le=50, description="Servings to scale the recipe to.", examples=[4])
    ],
) -> ScaledRecipe:
    """Scale a recipe's ingredient amounts to a new number of servings."""
    recipe = RECIPES.get(recipe_id)
    if recipe is None:
        raise ToolError(f"Unknown recipe id {recipe_id!r}. Use search_recipes to find ids.")
    factor = servings / recipe.servings
    return ScaledRecipe(
        id=recipe.id,
        title=recipe.title,
        servings=servings,
        ingredients=[
            Ingredient(name=i.name, amount=round(i.amount * factor, 2), unit=i.unit)
            for i in recipe.ingredients
        ],
    )


class Conversion(BaseModel):
    amount: float
    unit: str


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True, open_world_hint=False))
def convert_units(
    amount: Annotated[float, Field(gt=0, le=1e6, description="Quantity to convert.", examples=[250])],
    from_unit: Annotated[Unit, Field(description="Unit of the given amount.", examples=["g"])],
    to_unit: Annotated[Unit, Field(description="Unit to convert to.", examples=["oz"])],
) -> Conversion:
    """Convert a kitchen quantity between metric and imperial units of the same kind (mass or volume)."""
    for table in (MASS_G, VOLUME_ML):
        if from_unit in table and to_unit in table:
            value = amount * table[from_unit] / table[to_unit]
            return Conversion(amount=round(value, 3), unit=to_unit)
    raise ToolError(f"Cannot convert {from_unit} to {to_unit}: one is a mass and the other a volume.")


class PantryStatus(BaseModel):
    in_stock: list[str]
    missing: list[str]


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
async def check_pantry(
    ingredients: Annotated[
        list[Annotated[str, Field(min_length=1, max_length=100)]],
        Field(
            min_length=1,
            max_length=50,
            description="Ingredient names to look up in the pantry.",
            examples=[["eggs", "flour"]],
        ),
    ],
) -> PantryStatus:
    """Check which ingredients are in stock. The lookup takes about 100 ms, like a remote inventory call."""
    await anyio.sleep(0.1)  # non-blocking: other requests are served meanwhile
    wanted = [i.strip().lower() for i in ingredients]
    return PantryStatus(
        in_stock=[i for i in wanted if i in PANTRY], missing=[i for i in wanted if i not in PANTRY]
    )


@mcp.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True, open_world_hint=False))
def delete_recipe(
    recipe_id: Annotated[
        str,
        Field(min_length=1, max_length=64, description="Id of the recipe to delete.", examples=["shakshuka"]),
    ],
) -> str:
    """Delete a recipe from the box. This cannot be undone."""
    if RECIPES.pop(recipe_id, None) is None:
        raise ToolError(f"Unknown recipe id {recipe_id!r}.")
    return f"Deleted {recipe_id}."


@mcp.resource(
    "recipes://index",
    name="index",
    description="Every recipe in the box, one per line.",
    mime_type="text/markdown",
)
def recipe_index() -> str:
    return "\n".join(f"- `{r.id}`: {r.title} ({r.minutes} min)" for r in RECIPES.values())


@mcp.resource(
    "recipes://{recipe_id}",
    name="recipe",
    description="One recipe card in Markdown.",
    mime_type="text/markdown",
)
def recipe_card(recipe_id: str) -> str:
    recipe = RECIPES.get(recipe_id)
    if recipe is None:
        raise ValueError(f"Unknown recipe id {recipe_id!r}")
    lines = [f"# {recipe.title}", "", f"Serves {recipe.servings}, {recipe.minutes} minutes.", ""]
    lines += [f"- {i.amount:g} {i.unit} {i.name}" for i in recipe.ingredients]
    lines += ["", *[f"{n}. {s}" for n, s in enumerate(recipe.steps, 1)]]
    return "\n".join(lines)


@mcp.prompt(name="plan_meals", description="Plan meals for a few days from the recipes in the box.")
def plan_meals(
    days: Annotated[str, Field(description="How many days to plan, 1 to 7.")],
    diet: Annotated[str, Field(description="Diet to respect, such as vegetarian or vegan.")] = "any",
) -> str:
    return (
        f"Plan meals for {days} days ({diet} diet) using only recipes from recipes://index. "
        "For each day pick breakfast and dinner, then list the ingredients missing from the pantry."
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--http", action="store_true", help="serve Streamable HTTP instead of stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    if args.http:
        mcp.run("streamable-http", host=args.host, port=args.port)
    else:
        mcp.run()


if __name__ == "__main__":
    main()
