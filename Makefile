.PHONY: install test lint demo backtest backtest-2y shadow serve paper paper-costs tui bot bot-fresh radar radar-fresh radar-watch journal tui-live help doctor \
	smoke-live smoke-massive smoke-polygon smoke-alpaca-paper

# Interpreter resolution: the active virtualenv first (so `make` and `python -m app`
# use the same packages), then the repo-local .venv, then python3.
ROOT := $(dir $(abspath $(lastword $(MAKEFILE_LIST))))
ifdef VIRTUAL_ENV
PY := $(VIRTUAL_ENV)/bin/python
else ifneq ($(wildcard $(ROOT).venv/bin/python),)
PY := $(ROOT).venv/bin/python
else
PY := python3
endif

install:
	python3 -m venv .venv
	.venv/bin/pip install -e '.[dev,yahoo]'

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

# 2-Jahres-Backtest über alle Strategien (synthetische Benchmark-Daten).
# Aufruf: make backtest-2y [SEED=7] [SEEDS=5] [FREQUENCY=daily|weekly]
#         [MARKETS="SPY QQQ"] [STRATEGIES="weekly14 kaching"]
backtest-2y:
	$(PY) scripts/backtest_2y.py $(if $(SEED),--seed $(SEED)) \
		$(if $(SEEDS),--seeds $(SEEDS)) $(if $(FREQUENCY),--frequency $(FREQUENCY)) \
		$(if $(MARKETS),--markets $(MARKETS)) $(if $(STRATEGIES),--strategies $(STRATEGIES))

shadow:
	$(PY) -m app shadow --strategy amp122 --output var/shadow.json

serve:
	$(PY) -m app serve

# Sandbox broker (in-memory) paper session on the bundled snapshots.
paper:
	$(PY) -m app paper --strategy putspread --data examples/my_snapshots.json

# Same session with a modeled fee (1.00 per leg) and 100 bps adverse slippage.
paper-costs:
	$(PY) -m app paper --strategy putspread --data examples/my_snapshots.json \
		--fee-per-leg 1 --slippage-bps 100 --state var/paper_state_costs.json --fresh \
		--audit var/audit/paper_costs.sqlite3

tui:
	$(PY) -m app tui --strategy putspread --data examples/my_snapshots.json

# ---- Paper bot: live data, simulated fills (needs OPTINSHANDEL_PAPER_TAIL_RISK_SCORE)
bot:
	$(PY) -m app bot

# Discards the saved paper session and starts again with the configured capital.
bot-fresh:
	$(PY) -m app bot --fresh

# ---- Market radar: many markets watched, best ETF put spread paper-traded
radar:
	$(PY) -m app radar

radar-fresh:
	$(PY) -m app radar --fresh

# Observe only: no orders, the paper account stays untouched.
radar-watch:
	$(PY) -m app radar --watch-only

# ---- Trading journal: make journal [NOTE="Text"] -> var/reports/journal.html + .csv
journal:
	$(PY) -m app journal --csv $(if $(NOTE),--note "$(NOTE)")

# Terminal monitor of the running bot/radar.
tui-live:
	$(PY) -m app tui --live

help:
	@echo "Einrichten:  install | test | lint | doctor"
	@echo "Handeln:     bot | bot-fresh | radar | radar-fresh | radar-watch"
	@echo "Ansehen:     serve (Dashboard :8000) | tui-live | journal [NOTE=\"Text\"]"
	@echo "Üben:        demo | paper | paper-costs | tui | backtest | backtest-2y | shadow"
	@echo "Details:     docs/BEFEHLE.md"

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
