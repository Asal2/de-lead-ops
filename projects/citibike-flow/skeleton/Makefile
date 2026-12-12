PY ?= python3
export PYTHONPATH := src

.PHONY: setup lock lint typecheck test-unit test-integration test check

setup:            ## install the hashed lock + the package (CI / fresh machines)
	$(PY) -m pip install --require-hashes -r requirements-dev.lock
	$(PY) -m pip install --no-deps --no-build-isolation -e .

lock:             ## regenerate the lock from requirements-dev.in (needs uv; setuptools is locked so the editable install is hashed too)
	uv pip compile requirements-dev.in --python-version 3.13 --generate-hashes \
	  --universal -o requirements-dev.lock

lint:
	ruff check src tests
	ruff format --check src tests

typecheck:
	mypy src

test-unit:
	$(PY) -m pytest -q tests/unit

test-integration:
	$(PY) -m pytest -q tests/integration

test: test-unit test-integration

check: lint typecheck test
