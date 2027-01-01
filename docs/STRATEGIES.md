# Referenz-Strategien

Es gibt drei Strategien: `putspread` (Standard für Paper-Handel), `playbook3535` (Standard für `backtest`/`shadow`) und `amp122`. Alle sind deterministische Intent-Fabriken. Sie liefern keine Orders und machen keine Live-Aussagen über Profitabilität. Die finale Freigabe erfolgt ausschließlich durch `RiskGate` und die Execution-Modus-Gates.

## PutSpreadStrategy (`putspread`)

Bull-Put-Spread mit begrenztem Verlust, gedacht für kleine Konten. Erklärung für Einsteiger: [GLOSSAR.md](GLOSSAR.md#beispiel-bull-put-spread).

### Struktur und Filter

- SELL Put mit Delta nahe 0,35; BUY Put mit gleichem Verfall, möglichst 5 USD tiefer (`OPTINSHANDEL_PAPER_SPREAD_WIDTH`).
- Regime vollständig, `iv_20d_hv_ratio >= 1.0`, `tail_risk_score <= 0.80`.
- Netto-Prämie (`short.bid - long.ask`) größer 0 und kleiner als die Breite.

### Menge

```text
loss_per_contract = (breite - credit) * 100
quantity = min(base_quantity, floor(risk_budget / loss_per_contract), floor(cash / loss_per_contract))
```

Unter einem Kontrakt: kein Trade (`RISK_BUDGET`). `max_loss = capital_at_risk = quantity * loss_per_contract`.

### Ausstieg

GTC-Gewinnziel 65 % der Prämie. Kein Stop-Loss, kein Rollen. Nach Verfall Abrechnung zum inneren Wert. Nicht modelliert: Assignment, Early Exercise, Pin-Risk.

## Amp122CampaignStrategy

### Struktur

Die Referenz erwartet fünf Quotes desselben Underlyings und Rights:

1. ein Long nahe 35 Delta;
2.–5. vier Short-Legs nahe 20, 30, 40 und 50 Delta.

Die Auswahl ist deterministisch nach Delta-Abstand, Expiration, Strike und Symbol sortiert. Entry-Preise sind konservativ Ask für BUY und Bid für SELL. Alle fünf Legs stehen in einem `TradeIntent` (`single_ticket=true`).

### Campaign-Stages

`campaign_step` steuert, wann ein Ticket gebaut wird. Es gibt keine automatischen Doubling-/Martingale-Schritte. `max_campaign_stages=3` default; Stage 3 oder höher wird abgelehnt.

### Vol-/Tail-Check

Fehlende `iv_20d_hv_ratio` oder `tail_risk_score`, Tail Score über `0.60` sowie STRESS/CRASH/SPIKE-Regime blockieren den Build. Missing Quotes liefern einen expliziten Grund statt eines erfundenen Legs.

### Wichtige Alpha-Annahme

Alpaca nimmt höchstens vier Legs an; `amp122` (fünf Legs) wird dort abgelehnt.

`max_loss` und `capital_at_risk` sind ein Risk-Budget-Cap für Sandbox, nicht die echte Worst-Case- oder Margin-Berechnung eines Brokers. Vor Tiny-Live muss ein Adapter diese Werte mit echten Kontrakt-/Margin-Regeln validieren.

## Playbook3535Strategy

### Entry-Filter

- Underlying muss zum Regime-Symbol passen.
- Put nahe 35 Delta wird deterministisch ausgewählt.
- `iv_20d_hv_ratio >= 1.0` ist erforderlich.
- Tail Score über `0.80` blockiert.
- Earnings innerhalb des konfigurierten Pre-Expiry-Fensters oder Blackouts wird übersprungen.

### Unit-Scaling und Cash-Cap

Default ist `red_day_multiplier=0.5`: Ein Red Day halbiert die Base Unit, nicht verdoppelt sie. Nach Whole-Contract-Rundung kann weniger als ein Contract bleiben; dann wird kein Trade gebaut.

```text
cash_per_contract = strike * 100
cash_cap = min(account.cash, account.working_capital) * 0.25
max_by_cash = floor(cash_cap / cash_per_contract)
loss_per_contract = max(cash_per_contract - entry_bid * 100, 0)
max_by_risk = floor(risk_budget / loss_per_contract)
quantity = min(scaled_unit, max_by_cash, max_by_risk)
```

Der Short-Put-Verlust wird konservativ bei Underlying=0 minus Entry-Credit geschätzt. Fees, Assignment-, Pin-Risk- und Broker-Margin-Kosten sind nicht enthalten und müssen vor Live ergänzt werden.

### 65-%-GTC-Exit

`profit_target_pct=0.65` bedeutet: 65 % des ursprünglichen Credits werden realisiert, 35 % bleiben als Rest-Credit. Die `PaperSession` erzeugt den GTC-Exit-Intent aus den aktuellen Quotes (Rückkauf zum Ask, opposite Legs mit `TimeInForce.GTC`); unterstützt der Broker Reprice, wird die offene Exit-Order angepasst statt neu gesendet.

Beispiel für einen Short-Put mit Entry-Credit 180: Ziel-Exit-Cost = `180 * (1 - 0.65) = 63`. Fehlende Referenzpreise oder ein nicht positiver Referenz-Basket werden abgelehnt; es werden keine Preise erfunden.

## Gemeinsame Risiken

- Delta kann sich vor Verfall ändern; die Intent-Fabrik ist kein dynamisches Rebalancing-System.
- Liquidität, Gap-Risiko, Assignment, Early Exercise, Corporate Actions und Broker-Spezifikationen müssen separat validiert werden.
- Keine Strategie ist als „sicher“ oder mit garantiertem ROI ausgewiesen.
- Live-Nutzung erfordert die in [RUNBOOK.md](RUNBOOK.md) beschriebene manuelle Promotion und einen geprüften BrokerAdapter.
