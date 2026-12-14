# Keep the virtual environment out of the source tree (including synced folders).
export UV_PROJECT_ENVIRONMENT ?= $(HOME)/.cache/pjt03/venv
export UV_LINK_MODE ?= copy
export PYTHONPATH := $(CURDIR)/src
export PYTHONDONTWRITEBYTECODE := 1
export AWS_EC2_METADATA_DISABLED := true
export AWS_CONFIG_FILE := /dev/null
export AWS_SHARED_CREDENTIALS_FILE := /dev/null
RUN := uv run --locked

.PHONY: demo model-probe preview verify-preview preview-zip verify-login test test-local lint check check-local sources observe-once verify-sources

demo:
	$(RUN) python -m pjt03.entrypoints.demo

model-probe:
	$(RUN) python -m pjt03.entrypoints.model_probe

sources:
	$(RUN) python -m pjt03.entrypoints.sources

observe-once:
	$(RUN) python -m pjt03.entrypoints.observe

preview:
	$(RUN) python -m pjt03.entrypoints.preview

preview-zip:
	$(RUN) python scripts/build_owner_preview.py

verify-login: preview-zip
	$(RUN) --with playwright==1.66.0 python scripts/verify_login.py

verify-preview: preview
	$(RUN) --with playwright==1.66.0 python scripts/verify_preview.py

verify-sources: preview
	$(RUN) --with playwright==1.66.0 python scripts/verify_sources.py

test:
	$(RUN) python -m pytest -q

test-local:
	$(RUN) python -m pytest --dynamodb-local -q

lint:
	$(RUN) ruff check src tests scripts
	$(RUN) ruff format --check src tests scripts

check: lint test demo

check-local: lint test-local demo

.PHONY: daily-demo daily-web

daily-demo:
	$(RUN) python -m pjt03.daily demo

daily-web:
	$(RUN) python -m pjt03.daily demo --serve
