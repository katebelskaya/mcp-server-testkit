UV ?= uv

.PHONY: setup lint format typecheck test test-unit demo results action-smoke ci clean

setup:
	$(UV) sync

lint:
	$(UV) run ruff check .
	$(UV) run ruff format --check .
	$(UV) run check-jsonschema --builtin-schema vendor.github-workflows .github/workflows/ci.yml
	$(UV) run check-jsonschema --builtin-schema vendor.github-actions action.yml

format:
	$(UV) run ruff format .
	$(UV) run ruff check --fix .

typecheck:
	$(UV) run mypy

test:
	$(UV) run pytest

test-unit:
	$(UV) run pytest tests/unit

demo:
	$(UV) run python examples/run_demo.py --out reports

results:
	$(UV) run python examples/run_demo.py --out reports --update-readme README.md

action-smoke:
	$(UV) run python scripts/action_smoke.py

ci: lint typecheck test demo action-smoke

clean:
	rm -rf reports mcp-testkit-report .pytest_cache .ruff_cache .mypy_cache
