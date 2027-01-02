# Keep the virtual environment out of the source tree (including synced folders).
export UV_PROJECT_ENVIRONMENT ?= $(HOME)/.cache/pjt03/venv
export UV_LINK_MODE ?= copy
export PYTHONPATH := $(CURDIR)/src
export PYTHONDONTWRITEBYTECODE := 1
export AWS_EC2_METADATA_DISABLED := true
export AWS_CONFIG_FILE := /dev/null
export AWS_SHARED_CREDENTIALS_FILE := /dev/null
RUN := uv run --locked

.PHONY: demo preview verify-preview preview-zip verify-login test test-local lint check check-local sources observe-once verify-sources

demo:
	$(RUN) python -m pjt03.entrypoints.demo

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

.PHONY: check-contract check-web reader verify-reader
check-contract:
	$(RUN) python -m pytest -q tests/test_openapi.py tests/test_admin_openapi.py tests/test_reader.py tests/test_reader_http.py
	npm --prefix web run check

check-web: check-contract
	NEXT_TELEMETRY_DISABLED=1 npm --prefix web run build

reader:
	$(RUN) python -m pjt03.entrypoints.reader --papers "$(PAPERS)" --report "$(REPORT)"

verify-reader:
	$(RUN) --with playwright==1.66.0 python scripts/verify_reader.py

test-local:
	sh scripts/test_local.sh $(RUN) python -m pytest --dynamodb-local -q

.PHONY: test-local-shard
test-local-shard:
	sh scripts/test_local.sh $(RUN) python scripts/ci_checks.py --exec-shard "$(SHARD)" -- -m pytest --dynamodb-local -q

lint:
	$(RUN) ruff check src tests scripts
	$(RUN) ruff format --check src tests scripts

check: lint test demo

check-local: lint test-local demo

.PHONY: daily-demo daily-web daily-test verify-daily-web

verify-daily-web:
	$(RUN) --with playwright==1.66.0 python scripts/verify_daily_web.py

daily-test:
	$(RUN) python -m pytest -q tests/test_daily*.py tests/test_preflight*.py tests/test_candidate_period.py tests/test_revocation_race.py tests/test_desk_interruption.py

daily-demo:
	$(RUN) python -m pjt03.daily demo

daily-web:
	$(RUN) python -m pjt03.daily demo --serve

.PHONY: daily-reader verify-daily-reader
daily-reader:
	$(RUN) python -m pjt03.daily demo --reader

verify-daily-reader:
	$(RUN) --with playwright==1.66.0 python scripts/verify_daily_reader.py

.PHONY: verify-daily-papers
verify-daily-papers:
	$(RUN) --with playwright==1.66.0 python scripts/verify_daily_papers.py --papers "$(PAPERS)" --report "$(REPORT)"

.PHONY: verify-submission
verify-submission:
	$(RUN) python scripts/check_submission.py

.PHONY: test-infra
test-infra: preview-zip
	$(RUN) python -m pytest -q infra/operations/test_preflight.py
	sh scripts/test_infra.sh
