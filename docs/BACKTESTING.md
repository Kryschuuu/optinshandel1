# Backtesting, Shadow und Stresstests

## Event-Modell

`BacktestEngine` sortiert `MarketSnapshot` nach `as_of` und simuliert maximal eine offene Campaign nach der anderen. Entry verwendet die Limit-Preise des Intents; Exit verwendet Bid für SELL und Ask für BUY. Adverse Slippage wird auf Entry und Exit angewendet. Fees werden pro Leg auf Entry und Exit berechnet. Jedes geöffnete Ticket erhöht `campaign_step`, so dass Stage-Limits (z. B. `max_campaign_stages` bei AMP 1-2-2) im Backtest tatsächlich greifen.

Falls am finalen Snapshot Exit-Quotes fehlen, werden Entry-Preise als Fallback verwendet. Der Trade und `metadata.missing_exit_quotes` kennzeichnen diese Annahme. Es wird kein Zukunftsquote verwendet.

Der Backtester ist eine Campaign-Simulation, kein vollständiges Portfolio-, Margin- oder Steuer-Accounting. Daily P&L wird pro Kalendertag zurückgesetzt (Gemessen gegen die Equity am Tagesstart, so dass das Risk-Gate-Limit `DAILY_LOSS_LIMIT` im Backtest wirksam ist); Drawdown wird über den Running Peak berechnet.

## Exit-Policy

Die Engine kennt zwei Exit-Policies:

| Policy | Verhalten | Verwendung |
|---|---|---|
| `next_quote` (Default) | Schließt beim ersten Snapshot, der alle Legs quotet — also nach einem Snapshot-Intervall. | Bisheriges Alpha-Verhalten; bleibt der Default, damit bestehende Läufe und Tests unverändert bleiben. |
| `hold_until_exit` | Folgt der Strategie: Profit-Ziel, Stop-Loss, Verfall, Halte-Cap. | Nötig für Buchstrategien, die bis zum Ziel oder Verfall halten. |

```python
BacktestEngine(
    strategy,
    exit_policy="hold_until_exit",
    stop_loss_pct=Decimal("1"),    # Stop bei 100 % des definierten Maximalverlusts
    close_at_expiry_dte=0,          # spätestens am Verfallstag schließen
    max_holding_bars=25,            # Sicherheitsnetz gegen Endlosschleifen
)
```

Regeln der Reihenfolge (erster Treffer gewinnt): `PROFIT_TARGET` → `STOP_LOSS` →
`EXPIRY` → `MAX_HOLDING_BARS`. Am letzten Snapshot wird immer geschlossen
(`FINAL_SNAPSHOT`). Das Profit-Ziel stammt aus `intent.profit_target_pct`, der
Stop aus `intent.max_loss`; beide Werte kommen damit aus dem Buchregelwerk und
nicht aus der Engine. Die Bewertung nutzt dieselben ungunstigen Seiten wie der
echte Exit (Verkauf zum Bid, Kauf zum Ask), aber ohne Slippage, damit der Trigger
nicht doppelt belastet wird.

Jeder Trade trägt `exit_reason`, und die Auswertung zählt die Gründe — so ist
sichtbar, ob eine Strategie über das Profit-Ziel, den Verfall oder den Stop
aussteigt.

Eine vollständige 2-Jahres-Auswertung über alle Strategien beschreibt
[BACKTEST_2Y.md](BACKTEST_2Y.md).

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

## Paper-Session

```bash
python -m app paper --strategy playbook3535 \
  --data examples/my_snapshots.json \
  --state var/paper_state.json --audit var/audit/paper.sqlite3

python -m app tui --strategy playbook3535 --data examples/my_snapshots.json
```

Die Paper-Session (`PaperSession`) verarbeitet Snapshots chronologisch einzeln: Strategie-Entscheidung → Risk-Gate → Sandbox-Broker (`SandboxBrokerAdapter`, `mode=PAPER`). Maximal eine Position ist gleichzeitig offen (wie im Backtester). Positionen mit `profit_target_pct` werden geschlossen, sobald der Rückkauf zum aktuellen Ask (bzw. Verkauf zum Bid) das Ziel erreicht — bei `playbook3535` (65 %) kostet der Close dann höchstens 35 % des Entry-Credits. Danach darf im selben Snapshot eine neue Position eröffnet werden.

Der Zustand (Cash, realisierte/unrealisierte P&L, offene Position, geschlossene Trades, Equity-Kurve, verarbeitete Snapshots) wird als JSON in `--state` persistiert; ein erneuter Lauf setzt die Session fort und überspringt bereits verarbeitete Snapshots. `--fresh` ignoriert einen vorhandenen State, `--state ''` deaktiviert die Persistenz. Sämtliche Execution-Events werden zusätzlich in das SQLite-Audit-Log (`--audit`) geschrieben; schlägt das Audit fehl, wird — wie in der ExecutionEngine — keine Order an den Broker übergeben.

Kostenmodell der Paper-Session (identisch zum Backtester): `--fee-per-leg` wird je Leg auf Entry **und** Exit abgezogen; `--slippage-bps` verschlechtert Entry (SELL zu niedrigerem, BUY zu höherem Preis) und Exit auf die Referenzpreise. Die Defaults sind `0`. Im Sandbox-Broker sind Fills idealisiert zum Limit; die Slippage wird deshalb auf die Limit-Preise angewendet. Mit einem externen Paper-Broker zählen die realen Fills, und die realisierte Slippage ist Limit minus Fill.

Handrechnung (Beispiel `examples/my_snapshots.json`, Entry Bid 1.80, Exit Ask 0.44, 100 Multiplikator):

| Lauf | Entry-CF | Exit-CF | Realisiert | Fees | Slippage-Kosten |
|---|---|---|---|---|---|
| ohne Kosten | 180.00 | −44.00 | 136.00 | 0 | 0 |
| `--fee-per-leg 1` | 179.00 | −45.00 | 134.00 | 2.00 | 0 |
| `--slippage-bps 100` | 178.20 | −44.44 | 133.76 | 0 | 2.24 |
| beides | 177.20 | −45.44 | 131.76 | 2.00 | 2.24 |

Die Werte stehen als Tests in `tests/test_paper_costs.py`. Margin (`margin_used`) ist die Summe der `max_loss` offener Positionen (`margin_basis=ALPHA_MAX_LOSS_APPROXIMATION`), **keine** SPAN-/Portfolio-Margin. Partial Fills werden nicht modelliert. Der Sandbox-Broker hält Orders nur im Speicher. Mit `--broker alpaca` (Alpaca Paper, Keys aus der Umgebung) und `--feed massive` (Massive REST, `MASSIVE_API_KEY`; früher Polygon.io, `--feed polygon` bleibt als Alias) laufen echte Paper-Kurse und Paper-Orders; beides ist opt-in und ohne Keys fail-closed (siehe [ADAPTERS](ADAPTERS.md)). Die TUI (`app tui`, braucht `pip install -e '.[tui]'`) steuert dieselbe Session interaktiv: `s` Step, `p` Play/Pause, `r` Reset, `k` Kill-Switch, `q` Quit. Den laufenden Bot zeigt `app tui --live` ([DASHBOARD_UND_TUI.md](DASHBOARD_UND_TUI.md)).

Standardstrategie von `backtest` und `shadow` ist `playbook3535`, von `paper`, `tui`, `bot` und `radar` `putspread`.

## Forschung-Guardrails

`AntiOverfittingGuard` verlangt für Tool-orchestrierte Backtests chronologische Splits, `out_of_sample=true`, ein begrenztes Parametergrid und Crash-/Spike-Stresstests. Diese Guardrails reduzieren Overfitting-Risiken, beseitigen sie aber nicht.
