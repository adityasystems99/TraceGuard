# TraceGuard. On Windows run these from Git Bash.
SHELL := bash
ifeq ($(OS),Windows_NT)
PY := .venv/Scripts/python.exe
else
PY := .venv/bin/python
endif
RUN ?= full

.PHONY: help up down demo venv test lint dataset train results report collect-short collect-full dashboard agent agent-once rootcause-rules eval

help:            ## list targets
	@grep -E '^[a-z-]+:.*##' Makefile | sed 's/:.*##/\t/'

up:              ## bring up the whole system (kind + app + data plane + API)
	bash scripts/up.sh

down:            ## tear everything down
	bash scripts/down.sh

demo: $(PY)      ## inject a fault; watch the alert fire on Grafana before the SLO breach
	bash scripts/demo.sh

venv: $(PY)      ## create the Python 3.12 virtualenv with pinned deps
$(PY):
	@if command -v uv >/dev/null; then \
	  uv venv --python 3.12 .venv && uv pip sync requirements.lock --python $(PY) --index-strategy unsafe-best-match; \
	else \
	  python3 -m venv .venv && $(PY) -m pip install -r requirements.lock; \
	fi

test: $(PY)      ## unit tests
	$(PY) -m pytest -q

lint: $(PY)      ## ruff
	$(PY) -m ruff check .

collect-short: $(PY)  ## 30-minute collection run (needs `make up`)
	$(PY) -m traceguard.collect.run_collection --hours 0.5 --run short

collect-full: $(PY)   ## full collection run (long; run in background)
	$(PY) -m traceguard.collect.run_collection --hours 8 --run full

dataset: $(PY)   ## build labeled dataset for RUN
	$(PY) -m traceguard.data.dataset --run $(RUN)

report: $(PY)    ## dataset report for RUN
	$(PY) -m traceguard.data.report --run $(RUN)

train: $(PY)     ## train + evaluate all models for RUN
	$(PY) -m traceguard.models.train --run $(RUN) --models all --seeds 0 1 2

results: $(PY)   ## results table + plots from results/RUN/*.json
	$(PY) -m traceguard.results --run $(RUN)

dashboard: $(PY) ## regenerate the Grafana dashboard JSON
	$(PY) scripts/make_dashboard.py

agent: $(PY)     ## incident agent service on the host (port 8001; reads traceguard.alerts)
	$(PY) -m traceguard.agent.service

agent-once: $(PY) ## investigate the current live state once and print the brief
	$(PY) -m traceguard.agent.service --once

rootcause-rules: $(PY) ## compare root-cause ranking rules (chosen on dev incidents only)
	$(PY) scripts/eval_rootcause_rules.py --run $(RUN)

eval: $(PY)      ## evaluation report (results/eval/report.md + .json) from the pipeline outputs
	$(PY) -m traceguard.eval_report --run $(RUN)
