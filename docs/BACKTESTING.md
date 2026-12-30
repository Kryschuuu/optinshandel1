# Backtesting, Shadow und Stresstests

## Event-Modell

`BacktestEngine` sortiert `MarketSnapshot` nach `as_of` und simuliert maximal eine offene Campaign nach der anderen. Entry verwendet die Limit-Preise des Intents; Exit verwendet Bid für SELL und Ask für BUY. Adverse Slippage wird auf Entry und Exit angewendet. Fees werden pro Leg auf Entry und Exit berechnet.

Falls am finalen Snapshot Exit-Quotes fehlen, werden Entry-Preise als Fallback verwendet. Der Trade und `metadata.missing_exit_quotes` kennzeichnen diese Annahme. Es wird kein Zukunftsquote verwendet.

Der Backtester ist eine Campaign-Simulation, kein vollständiges Portfolio-, Margin- oder Steuer-Accounting. Daily P&L wird pro Event zurückgesetzt; Drawdown wird über den Running Peak berechnet.

## Metriken

- **Net Expectancy:** Summe der Net-PnL geteilt durch Anzahl geschlossener Trades.
- **Expectancy %:** Net Expectancy / initial equity.
- **Max Drawdown:** maximaler prozentualer Abstand vom Running Equity Peak.
- **Recovery Time:** längste Anzahl nicht recovered Drawdown-Bars im Equity-Curve.
- **Tail Loss:** positive Größe des empirischen 5.-Perzentil-Net-PnL; bei sehr kleinen Stichproben kann dies der schlechteste Outcome sein.
- **Slippage / Fees:** summierte kostenbereinigte Komponenten.
- **Skips/Risk Blocks:** Gründe werden in `metadata` erhalten.

## CLI

```bash
python -m app backtest --strategy playbook3535 \
  --initial-equity 1000000 --risk-budget 20000 \
  --slippage-bps 1 --fee-per-leg 0.65
```

Ohne `--data` verwendet die CLI deterministische Demo-Snapshots. Diese sind synthetisch und keine Performance-Aussage.

### Out-of-Sample

```bash
python -m app backtest --data examples/my_snapshots.json \
  --out-of-sample --train-end 2026-06-30T23:59:59Z \
  --test-start 2026-07-01T00:00:00Z
```

Train und Test sind disjunkt und chronologisch. Beide Läufe starten unabhängig mit dem angegebenen Initial Equity. Parameter müssen vor dem Test festgelegt werden; ein Testset darf nicht zur Parameterwahl verwendet werden.

### Stress

```bash
python -m app backtest --data examples/my_snapshots.json \
  --stress-test --stress-scenario crash --stress-shock-pct 0.05

python -m app backtest --data examples/my_snapshots.json \
  --stress-test --stress-scenario spike --stress-shock-pct 0.001
```

`crash` subtrahiert pro Trade `shock_pct * initial_equity`; `spike` addiert denselben Betrag zu Slippage. Der Stresstest berechnet Equity, Drawdown, Expectancy und Tail Loss neu. Er ist eine Szenarioanalyse des bestehenden Trade-Sets, keine Regime-Prognose.

## Shadow

```bash
python -m app shadow --strategy amp122 --output var/shadow.json
```

Shadow führt Strategie und Risk-Gate aus, erzeugt aber nur `ExecutionReport(status=SHADOW)`. Der Broker wird nicht aufgerufen. `python -m app worker` bietet denselben Fluss als Batch-Worker.

## Forschung-Guardrails

`AntiOverfittingGuard` verlangt für Tool-orchestrierte Backtests chronologische Splits, `out_of_sample=true`, ein begrenztes Parametergrid und Crash-/Spike-Stresstests. Diese Guardrails reduzieren Overfitting-Risiken, beseitigen sie aber nicht.
