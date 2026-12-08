PYTHON ?= .venv/bin/python
PIP = $(PYTHON) -m pip

.PHONY: setup check test lint format demo schemas

setup:
	python3 -m venv .venv
	$(PIP) install -e ".[dev]"

check: lint
	$(PYTHON) -m ruff format --check .
	$(PYTHON) -m pytest

test:
	$(PYTHON) -m pytest

lint:
	$(PYTHON) -m ruff check .

format:
	$(PYTHON) -m ruff format .
	$(PYTHON) -m ruff check --fix .

demo:
	$(PYTHON) scripts/demo.py

schemas:
	$(PYTHON) scripts/export_schemas.py
