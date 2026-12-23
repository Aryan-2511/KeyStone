# Keystone developer task runner.
# Recipe lines use real tabs (required by make). `check` mirrors CI exactly.

.DEFAULT_GOAL := check
.PHONY: setup format lint typecheck arch test test-all audit check verify phase-check milestone layer1-milestone demo clean

setup:  ## Pin Python, sync all groups, install garak as an isolated tool
	uv python pin 3.12
	uv sync --all-groups
	uv tool install garak

format:  ## Auto-format the codebase
	uv run ruff format src tests scripts

lint:  ## Check formatting + lint rules (no writes)
	uv run ruff format --check src tests scripts
	uv run ruff check src tests scripts

typecheck:  ## Strict static type check
	uv run mypy

arch:  ## Enforce architecture import boundaries (import-linter)
	uv run lint-imports

test:  ## Fast test suite (excludes slow-marked tests)
	uv run pytest -m "not slow"

test-all:  ## Full test suite including slow tests
	uv run pytest

# ADR-0044 (2026-12-12): orjson advisories with no fixed release on PyPI (orjson is
# transitive: nvidia-nat -> nvidia-nat-core -> pymilvus). Exactly these IDs, nothing
# else. Remove as soon as orjson ships a fix, and revisit by 2027-01-12 at the latest.
# ADR-0049 (2026-12-23): one pillow advisory (ImageMath, unused here) with no fixed
# release (transitive: streamlit, fastembed). Same terms; revisit by 2027-01-22.
PIP_AUDIT_IGNORE = --ignore-vuln PYSEC-2026-4403 --ignore-vuln PYSEC-2026-4404 --ignore-vuln PYSEC-2026-4405 --ignore-vuln PYSEC-2026-4406 --ignore-vuln CVE-2026-137940

audit:  ## Audit dependencies for known vulnerabilities
	uv run pip-audit $(PIP_AUDIT_IGNORE)

check: lint typecheck arch test audit  ## Fast inner-loop gate: lint + typecheck + arch + fast tests + audit

# verify is the skeptical, independent acceptance gate (generator/evaluator
# separation). It runs the FULL test suite (incl. slow/milestone/e2e) and the
# standalone scope validator — see docs/QUALITY.md. It must fail loudly.
verify: lint typecheck arch  ## Acceptance gate: scope validation + full test suite
	uv run python scripts/validate_feature_list.py
	uv run python scripts/validate_obligations.py
	uv run python scripts/validate_controls.py
	uv run pytest
	uv run pip-audit $(PIP_AUDIT_IGNORE)
	@echo "verify: acceptance gate passed"

phase-check:  ## Run milestone tests that prove a phase is complete
	uv run pytest -m milestone

milestone:  ## Run the live NAT-orchestrated Layer-2 assurance loop (KS-0304)
	uv run python -c "from keystone.agents.run import main_milestone; main_milestone()"

layer1-milestone:  ## Run the live NAT-orchestrated Layer-1 milestone arc (KS-0405)
	uv run python -c "from keystone.agents.run import main_layer1_milestone; main_layer1_milestone()"

demo:  ## Run the real assurance arc offline and narrate it (the console front door)
	uv run keystone demo

triage-eval:  ## LLM-vs-policy triage comparison (OPT-A-01; needs Ollama, honest report)
	uv run python scripts/triage_llm_eval.py

finetune-data:  ## Regenerate the disjoint training set from the frozen held-out eval (FINETUNE-SPIKE-01)
	uv run python scripts/finetune_gen_data.py train

finetune-eval:  ## Frozen held-out eval vs the configured Ollama model (set KEYSTONE_OLLAMA_MODEL for the fine-tune)
	uv run python scripts/finetune_eval.py --repeats 3 --verbose

ui:  ## Launch the Streamlit demo app (the visual front door)
	uv run streamlit run src/keystone/ui/app.py

clean:  ## Remove caches and build artifacts
	rm -rf .pytest_cache .mypy_cache .ruff_cache .coverage coverage.xml htmlcov build dist
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
