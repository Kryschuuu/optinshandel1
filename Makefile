.PHONY: install test lint demo backtest shadow serve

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
