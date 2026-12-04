export PYTHONPATH := src

run:
	python src/main.py

fmt:
	ruff format src --check || true && ruff format src

lint:
	ruff check src --show-fixes

fmt+lint:
	make fmt
	make lint

lint-unsafe:
	ruff check src --show-fixes --unsafe-fixes

mypy:
	mypy src

check:
	ruff check src --no-fix
	make mypy

TEST ?= src/_tests
COVERAGE ?= --cov=src --cov-report=term-missing
F ?= -q

test:
	pytest $(TEST) $(F)

test-cov:
	pytest $(TEST) $(COVERAGE) $(F)
