# Makefile — dev shortcuts. Recipes call .venv/bin/... directly so no shell
# activation is needed (behaves the same in fish, bash, and CI).
VENV := .venv
BIN := $(VENV)/bin
IMAGE := k8s-carbon-advisor:dev

.PHONY: install run test lint format clean build docker-run

install:  ## create venv and install app + dev deps (editable)
	python -m venv $(VENV)
	$(BIN)/pip install --upgrade pip
	$(BIN)/pip install -e ".[dev]"

run:  ## run the API locally with autoreload at http://localhost:8000
	$(BIN)/uvicorn app.main:app --reload --host 0.0.0.0 --port 8000

test:  ## run the test suite
	$(BIN)/pytest

lint:  ## check lint + formatting (writes nothing)
	$(BIN)/ruff check .
	$(BIN)/ruff format --check .

format:  ## auto-fix lint issues and format
	$(BIN)/ruff check --fix .
	$(BIN)/ruff format .

build:  ## build the container image (multi-stage, non-root)
	docker build -t $(IMAGE) .

docker-run:  ## run the built image locally on http://localhost:8000
	docker run --rm -p 8000:8000 $(IMAGE)

clean:  ## remove venv and tooling caches
	rm -rf $(VENV) .pytest_cache .ruff_cache
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
