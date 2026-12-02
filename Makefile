# Convenience targets. Everything here also works as a plain command.
.DEFAULT_GOAL := help
.PHONY: help install fmt lint type test check run migrate revision up down logs miniapp clean

help:  ## Show this help
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2}'

install:  ## Install python + node dependencies
	uv sync
	cd miniapp && npm install

fmt:  ## Format
	uv run ruff format src tests scripts alembic
	uv run ruff check --fix src tests scripts alembic

lint:  ## Lint
	uv run ruff format --check src tests scripts alembic
	uv run ruff check src tests scripts alembic

type:  ## Type-check
	uv run mypy

test:  ## Run tests
	uv run pytest

check: lint type test  ## Everything CI runs

run:  ## Run the app
	uv run signal-trader

migrate:  ## Apply migrations
	uv run alembic upgrade head

revision:  ## Autogenerate a migration:  make revision m="add trade table"
	uv run alembic revision --autogenerate -m "$(m)"

up:  ## Start the dev stack (postgres + app + tunnel)
	docker compose -f docker/compose.yml -f docker/compose.dev.yml up --build -d

down:  ## Stop the dev stack
	docker compose -f docker/compose.yml -f docker/compose.dev.yml down

logs:  ## Tail the dev stack
	docker compose -f docker/compose.yml -f docker/compose.dev.yml logs -f

miniapp:  ## Build the Mini App into the API's static dir
	cd miniapp && npm run build

bridge:  ## Start the hosted MT5 bridge agent (Linux/Wine host)
	python3 bridge/agent.py

clean:  ## Remove caches and build output
	rm -rf .pytest_cache .mypy_cache .ruff_cache htmlcov .coverage
	rm -rf miniapp/dist src/api/static/miniapp/assets
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
