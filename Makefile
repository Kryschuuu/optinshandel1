.PHONY: install test lint demo backtest shadow serve paper tui

install:
	python3 -m venv .venv
	.venv/bin/pip install -e '.[dev]'

test:
	.venv/bin/python -m pytest

lint:
	.venv/bin/ruff check src tests

demo:
	.venv/bin/python -m app demo

backtest:
	.venv/bin/python -m app backtest --strategy playbook3535 --output var/backtest.json

shadow:
	.venv/bin/python -m app shadow --strategy amp122 --output var/shadow.json

serve:
	.venv/bin/python -m app serve

paper:
	.venv/bin/python -m app paper --strategy playbook3535 --data examples/my_snapshots.json

tui:
	.venv/bin/python -m app tui --strategy playbook3535 --data examples/my_snapshots.json
