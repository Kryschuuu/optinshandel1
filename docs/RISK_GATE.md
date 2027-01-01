# Risk-Gate

## Fail-closed-Prinzip

`RiskGate.evaluate(intent, context)` gibt immer eine `RiskDecision` zurück. Bei fehlenden Pflichtinputs, ungültigen Daten oder einem internen Evaluationsfehler ist die Entscheidung `BLOCK`. Es gibt keinen Agent-Fallback. `require_allowed()` wirft `RiskBlockedError`.

Die Evaluation verwendet keine Zufallszahlen, Netzwerkzugriffe oder Broker-APIs. Sie ist für denselben Intent, Context, RiskConfig und Kill-Switch-Zustand reproduzierbar.

## Formeln und Defaults

| Regel | Formel / Default | Reason Code |
|---|---|---|
| Trade-Risiko | `intent.max_loss / account.equity <= 0.05` | `TRADE_RISK_LIMIT` |
| Absolute Grenze | optional `max_trade_risk_amount` (Env: `OPTINSHANDEL_RISK_MAX_TRADE_RISK_AMOUNT`) | `TRADE_RISK_LIMIT` |
| Working Capital | `sum(position.capital_at_risk or market_value) + intent.capital_at_risk <= 0.50 * account.working_capital` | `WORKING_CAPITAL_LIMIT` |
| Cash/Margin | `account.cash - intent.capital_at_risk >= max(0.10 * equity, margin_used)` | `CASH_BUFFER_LIMIT` |
| Daily Loss | `max(0, -daily_pnl / day_start_equity) >= 0.03` | `DAILY_LOSS_LIMIT` |
| Lockout | `account.daily_loss_lockout == true` | `DAILY_LOSS_LOCKOUT` |
| Drawdown | `max(0, (peak_equity - equity) / peak_equity) >= 0.10` | `MAX_DRAWDOWN` |
| Freshness | Alter <= 900 s und nicht mehr als 1 s in der Zukunft, gemessen an `evaluated_at` (falls gesetzt, sonst `max(created_at, Snapshot-Zeit)`) | `STALE_REGIME`, `STALE_ACCOUNT`, `STALE_QUOTE` (Quotes: nur die gehandelten Legs) |
| Spread | `(ask-bid)/mid <= 0.10`, mid > 0, ask >= bid, ask > 0 | `SPREAD_LIMIT`, `INVALID_QUOTE` |
| Liquidität | volume >= 10, open_interest >= 20 | `LIQUIDITY_LIMIT` |
| Earnings | 0–7 Tage vor Leg-Verfall oder 1-Tag-Blackout | `EARNINGS_BLOCK` |
| Order | nur LIMIT, Intent nicht abgelaufen (Expiry ebenfalls gegen `evaluated_at`), Account-ID gleich | `MARKET_ORDER_NOT_ALLOWED`, `INTENT_EXPIRED`, `ACCOUNT_MISMATCH` |
| Loops | Revenge-Roll/Martingale/Doubling oder aktiver unklassifizierter Loop | `AGENT_LOOP_BLOCKED`, `AGENT_LOOP_UNCLASSIFIED`, `AGENT_LOOP_LIMIT` |
| Global | manueller Kill-Switch aktiv | `KILL_SWITCH_ACTIVE` |

`capital_at_risk` ist die konservative Cash-/Margin-Verpflichtung des Intents. Wenn sie fehlt, setzt `TradeIntent` sie standardmäßig auf `max_loss`. Das ist absichtlich konservativ, aber kein Ersatz für eine brokerspezifische Marginberechnung.

## Quotes und Earnings

Für jedes Leg muss genau ein passender Quote vorhanden sein. Option-Symbol, Underlying, Expiration, Strike und Right müssen übereinstimmen. Mehrdeutige Quotes werden blockiert. Quotes mit anderem Underlying werden von den Referenz-Strategien nicht ausgewählt.

Earnings-Ereignisse werden nach Underlying-Symbol matched. Ein unbestätigtes Ereignis kann ebenfalls einen Block auslösen; das ist im Alpha bewusst konservativ. Die Strategy-eigene Earnings-Skip-Logik und das Risk-Gate sind zwei unabhängige Schutzschichten.

## Kill-Switch

`KillSwitch.activate(reason, actor=...)` setzt den globalen Zustand. Jede weitere Evaluation wird zu `BLOCK` mit `KILL_SWITCH_ACTIVE`; Drawdown-/Daily-Loss-Kill-Switches setzen zusätzlich `kill_switch_active=true` in der Decision.

`KillSwitch.reset()` verlangt `confirmation="MANUAL_RESET"`. Die API auditiert Aktivierung und Reset. Ein Reset ist eine manuelle Operator-Entscheidung nach Incident-Review, kein automatischer Recovery-Mechanismus.

## Fractional Kelly

```text
b = avg_win / avg_loss
raw = win_rate - (1 - win_rate) / b
kelly = min(max(raw, 0), kelly_cap)
fractional = kelly * fractional_setting
budget = min(equity * fractional, max_risk_per_trade)
units = floor(budget / (avg_loss * contract_multiplier))
```

`avg_win` und `avg_loss` sind pro Contract in Konto-Währung. Negative Expectancy und ungültige Eingaben liefern null Contracts. Das Ergebnis ist kein Versprechen positiver Expectancy.

## Testmatrix

Die Tests in `tests/test_risk_gate.py`, `tests/test_sizing.py` und `tests/test_kill_switch.py` decken unter anderem ab:

- fehlende Account-/Regime-/Quote-Daten;
- incomplete und stale Snapshots;
- Earnings innerhalb/außerhalb des Fensters;
- Daily-Loss-Lockout und Drawdown-Kill-Switch;
- verbotene Agenten-Loops und Metadaten-Loops;
- Spread-, Liquiditäts-, Invalid-Quote- und Capital-Grenzen;
- Kelly-Clamp, negative Expectancy und ungültige Statistiken;
- globales Aktivieren/Reset des Kill-Switches.
