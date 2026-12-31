.PHONY: install test lint demo backtest shadow serve paper paper-costs tui doctor \
	smoke-live smoke-massive smoke-polygon smoke-alpaca-paper

# Interpreter resolution: repo-local .venv first (absolute path, so `make` works from any
# sub-directory of the checkout), then the active virtualenv, then python3.
ROOT := $(dir $(abspath $(lastword $(MAKEFILE_LIST))))
ifneq ($(wildcard $(ROOT).venv/bin/python),)
PY := $(ROOT).venv/bin/python
else ifdef VIRTUAL_ENV
PY := $(VIRTUAL_ENV)/bin/python
else
PY := python3
endif

install:
	python3 -m venv .venv
	.venv/bin/pip install -e '.[dev]'

# Offline by design: no network, no keys required (CI-safe).
test:
	$(PY) -m pytest

lint:
	$(PY) -m ruff check src tests

# ---- Offline quick start (no keys) -----------------------------------------
demo:
	$(PY) -m app demo

backtest:
	$(PY) -m app backtest --strategy playbook3535 --output var/backtest.json

shadow:
	$(PY) -m app shadow --strategy amp122 --output var/shadow.json

serve:
	$(PY) -m app serve

# Sandbox broker (in-memory) paper session on the bundled snapshots.
paper:
	$(PY) -m app paper --strategy playbook3535 --data examples/my_snapshots.json

# Same session with a modeled fee (1.00 per leg) and 100 bps adverse slippage.
paper-costs:
	$(PY) -m app paper --strategy playbook3535 --data examples/my_snapshots.json \
		--fee-per-leg 1 --slippage-bps 100 --state var/paper_state_costs.json --fresh \
		--audit var/audit/paper_costs.sqlite3

tui:
	$(PY) -m app tui --strategy playbook3535 --data examples/my_snapshots.json

# ---- Opt-in, env-gated, READ-ONLY live smoke (never part of `make test`) ----
# Requires OPTINSHANDEL_LIVE_SMOKE=1 plus the vendor key(s) in the environment.
# Without them the tests are SKIPPED (exit 0). No order is ever placed.
smoke-live:
	OPTINSHANDEL_LIVE_SMOKE=$${OPTINSHANDEL_LIVE_SMOKE:-0} $(PY) -m pytest tests/test_live_smoke.py -rs

smoke-massive:
	OPTINSHANDEL_LIVE_SMOKE=1 $(PY) -m pytest tests/test_live_smoke.py -k massive -rs

# Legacy name (Polygon.io was renamed to Massive); same read-only check.
smoke-polygon: smoke-massive

# Read-only preflight: which Massive endpoints the key may use, and the Alpaca paper account.
doctor:
	$(PY) -m app doctor --symbol $${SYMBOL:-SPY}

smoke-alpaca-paper:
	OPTINSHANDEL_LIVE_SMOKE=1 $(PY) -m pytest tests/test_live_smoke.py -k alpaca -rs
