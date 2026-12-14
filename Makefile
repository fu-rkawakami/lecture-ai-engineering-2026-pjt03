# Keep the virtual environment out of the source tree (including synced folders).
export UV_PROJECT_ENVIRONMENT ?= $(HOME)/.cache/pjt03/venv
export UV_LINK_MODE ?= copy
export PYTHONPATH := $(CURDIR)/src
export PYTHONDONTWRITEBYTECODE := 1
export AWS_EC2_METADATA_DISABLED := true
export AWS_CONFIG_FILE := /dev/null
export AWS_SHARED_CREDENTIALS_FILE := /dev/null
RUN := uv run --locked

.PHONY: demo preview test test-local lint check

demo:
	$(RUN) python -m pjt03.entrypoints.demo

preview:
	$(RUN) python -m pjt03.entrypoints.preview

test:
	$(RUN) python -m pytest -q

test-local:
	$(RUN) python -m pytest --dynamodb-local -q

lint:
	$(RUN) ruff check src tests
	$(RUN) ruff format --check src tests

check: lint test demo
