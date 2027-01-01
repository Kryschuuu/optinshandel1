# Optinshandel1 — Alpha Options Research & Execution

**Version:** `0.1.0-alpha.9`

**Status:** Alpha / Research & Sandbox

**Standard:** `EXECUTION_MODE=SHADOW_PAPER`

**Anleitung:** Dashboard starten, erstes Paper-Trading mit echten Daten und Backtests mit historischen Daten: [docs/ANLEITUNG.md](docs/ANLEITUNG.md). Schnellstart: `make install && make test && make demo`.

Optinshandel1 ist eine modulare Python-/FastAPI-Anwendung für regelbasierte Options-Recherche, Backtests, Shadow-Auswertung und ein deterministisches Risk-Gate. Sie enthält Referenzimplementierungen für **AMP 1-2-2** und **35-35-35**. Es gibt **keine garantierte ROI**, keine Renditeversprechen und keine automatisch promoted Live-Strategie. Diese Software ist keine Anlageberatung.

> **Sicherheitsprinzip:** LLM-/Agenten-Komponenten klassifizieren Regime, orchestrieren Research-Tools und erzeugen JSON-Vorschläge. Sie sind **kein Order-Router**. Limits, Sizing, Kill-Switches und Broker-Aufrufe sind deterministischer Code. Fehlende oder widersprüchliche Daten führen grundsätzlich zu `BLOCK`.

## 1. Schnellstart

Voraussetzungen: Python 3.11+ und optional Docker Compose.

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install --upgrade pip
pip install -e '.[dev]'
cp .env.example .env
pytest
ruff check src tests
python -m app demo
```

Der Demo-Lauf verwendet ausschließlich synthetische, deterministische Snapshots. Er ist kein Marktdaten-Feed und kein Performance-Beleg.

### Backtest und Shadow

```bash
# Backtest mit Kostenannahmen; Ausgabe als JSON und optional in var/
python -m app backtest \
  --strategy playbook3535 \
  --initial-equity 1000000 \
  --risk-budget 20000 \
  --slippage-bps 1 \
  --fee-per-leg 0.65 \
  --output var/backtest.json

# Shadow: gleiche Intent-/Risk-Logik, aber kein Broker-Call
python -m app shadow --strategy amp122 --output var/shadow.json

# Ein Shadow-Worker-Batch
python -m app worker --strategy playbook3535
```

Ohne `--data` wird `app.backtest.demo.make_demo_snapshots()` verwendet. `examples/my_snapshots.json` ist ein synthetisches Beispiel (keine Marktdaten) über 2026-01-15 bis 2026-07-30 und kann direkt verwendet oder durch eine eigene Datei ersetzt werden:

```bash
python -m app backtest --data examples/my_snapshots.json --strategy playbook3535
```

Das JSON-Format ist `{"snapshots": [...]}` oder eine Liste von `MarketSnapshot`-Objekten. Alle Datetimes müssen Zeitzonen enthalten; Geldwerte werden als `Decimal` verarbeitet. Details und die Beispieldatei: [examples/README.md](examples/README.md).

### Chronologischer Out-of-Sample-Split

```bash
python -m app backtest \
  --data examples/my_snapshots.json \
  --out-of-sample \
  --train-end 2026-06-30T23:59:59Z \
  --test-start 2026-07-01T00:00:00Z
```

Train und Test werden getrennt mit unabhängigem Startkapital gerechnet. Der Split ist chronologisch und überschneidungsfrei; die Parameterwahl darf nicht auf dem Testset erfolgen.

### Crash-/Spike-Stresstest

```bash
python -m app backtest \
  --data examples/my_snapshots.json \
  --stress-test --stress-scenario crash --stress-shock-pct 0.05

python -m app backtest \
  --data examples/my_snapshots.json \
  --stress-test --stress-scenario spike --stress-shock-pct 0.001
```

Der Stresstest verändert die bereits simulierten Trade-Outcomes: `crash` subtrahiert pro Trade `shock_pct * initial_equity`, `spike` erhöht zusätzlich Slippage um denselben Betrag. Metriken werden neu berechnet. Das ist eine Szenarioanalyse des beobachteten Trade-Sets, keine Prognose, dass ein Crash-Regime diese Trades erzeugt.

## 2. Paper-Session und TUI

Die Paper-Session spielt Snapshots Schritt für Schritt durch Strategie, Risk-Gate und einen Paper-Broker. Standard ist der Sandbox-Broker (In-Memory, ohne Keys). Mit `--broker alpaca` (opt-in, siehe Abschnitt 8) gehen Orders an die **Alpaca-Paper-API** (`paper-api.alpaca.markets`, nur `PK`-Keys). Kosten sind konfigurierbar: `--fee-per-leg` (Fee je Leg auf Entry und Exit, Default `0`) und `--slippage-bps` (adverse Slippage, Default `0`); Defaults `0` entsprechen dem bisherigen, kostenfreien Verhalten. Die Session ist resumbar: Der Zustand (offene Position, Trades, Cash, Equity, aktiver Kill-Switch) wird in eine JSON-Datei geschrieben; ein erneuter Lauf mit denselben Daten setzt die Session fort, ohne Snapshots doppelt zu verarbeiten — abweichende Mandatswerte (Equity, Risk-Budget, Quantity, Account) werden abgelehnt. Teilfills halten die Position offen, statt sie zu Modellpreisen zu buchen. Alle Entscheidungen landen zusätzlich im SQLite-Audit-Log.

```bash
python -m app paper --strategy playbook3535 \
  --data examples/my_snapshots.json \
  --state var/paper_state.json --audit var/audit/paper.sqlite3

python -m app paper --strategy playbook3535 --fresh   # State ignorieren, neu starten

# Kosten-Modell (Defaults 0): 1.00 je Leg und 100 bps adverse Slippage
python -m app paper --strategy playbook3535 --data examples/my_snapshots.json \
  --fee-per-leg 1 --slippage-bps 100 --fresh
# Broker wählen (Default sandbox; alpaca braucht ALPACA_PAPER_API_KEY/_SECRET)
python -m app paper --broker sandbox --data examples/my_snapshots.json --fresh
```

Handrechnung für das Beispiel (1 Put, Entry Bid 1.80, Exit Ask 0.44, 100 Shares je Kontrakt): ohne Kosten realisiert **136.00**; mit `--fee-per-leg 1` **134.00** (2 Fees); mit `--slippage-bps 100` **133.76** (Entry 1.782 → 178.20, Exit 0.4444 → 44.44; Slippage-Kosten 2.24); mit beidem **131.76**. Der Report setzt `fees_modeled`/`slippage_modeled` entsprechend der tatsächlich aktiven Kosten.

Semantik wie im Backtester: maximal eine offene Campaign; Positionen mit Profit-Target (`playbook3535`: 65 %) werden geschlossen, sobald die Schlusskurse das Ziel erreichen (Rückkauf zum Ask). Die TUI zeigt dieselbe Session interaktiv (Step `s`, Play/Pause `p`, Reset `r` **mit doppelter Bestätigung und Audit-Eintrag**, Kill-Switch `k` — ebenfalls auditiert, Quit `q`) und braucht das optionale Extra:

```bash
pip install -e '.[tui]'
python -m app tui --strategy playbook3535 --data examples/my_snapshots.json
```

**Grenzen der Alpha-Version:** Der Standardlauf nutzt Mock-/Demo-/Dateidaten und den flüchtigen Sandbox-Broker (Fills idealisiert zum Limit; Kosten werden dort über `--fee-per-leg`/`--slippage-bps` modelliert). Echte Daten (`--feed massive`) und echte Paper-Orders (`--broker alpaca`) sind **opt-in** und erfordern Keys. `margin_used` ist eine Alpha-Näherung (Summe `max_loss` offener Positionen), kein SPAN-/Portfolio-Margin. Ein API-Endpunkt `POST /api/v1/execution/paper` existiert, antwortet aber nur dann mit Fills, wenn der Server mit `EXECUTION_MODE=PAPER` gestartet wurde (fail-closed, sonst `MODE_NOT_ENABLED_IN_CONFIG`).

### Paper-Bot

```bash
# .env: OPTINSHANDEL_PAPER_TAIL_RISK_SCORE=0.30 (Pflicht, eigene Einschätzung)
make bot-fresh   # neue Session, Startkapital OPTINSHANDEL_PAPER_INITIAL_EQUITY (Standard 10000 USD)
make bot         # Session fortsetzen
```

Details, Strategie `putspread` und Grenzen: `docs/ANLEITUNG.md`.

### Markt-Radar

```bash
make radar-watch   # Forex, Krypto, Aktien, Indizes und ETF-Optionen beobachten
make radar         # zusätzlich die beste ETF-Chance im Paper-Konto handeln
```

## 3. API und Dashboard

```bash
python -m app serve
# oder: uvicorn app.api.main:app --host 0.0.0.0 --port 8000
```

- `/` — Paper-Dashboard mit Sidebar-Navigation, KPI-Karten (Equity, realisiertes/unrealisiertes P&L, Cash, Margin, Drawdown, Snapshots), interaktiver Equity-Kurve (Hover-Tooltip mit Zeitstempel und Drawdown), Mark-to-Market-Tabelle offener Positionen, Tabelle geschlossener Trades, filterbarem Decision-Event-Feed (Suche + Status-Select), Audit-/Health-Panel sowie Auto-Refresh (5/15/30 s, abschaltbar). Der Kill-Switch wird über einen Bestätigungs-Dialog bedient (Aktivierung mit Grund, Reset nur mit exakt `MANUAL_RESET`); alle Aktionen werden auditiert. Nutzt ausschließlich relative URLs, Inline-CSS/JS und `textContent` (keine externen Assets, kein `innerHTML`).
- `GET /api/v1/paper/session` — read-only Status der persistierten Paper-Session (aus `OPTINSHANDEL_PAPER_STATE_PATH`); verändert keinen State. Liefert zusätzlich `risk_budget`, `peak_equity`, `max_drawdown_pct`, `total_fees`, `total_slippage` und `trade_count` für das Dashboard.
- `/health` — Version, Modus, Audit- und Kill-Switch-Status.
- `/health/ready` — nicht bereit, wenn Audit ungültig oder Kill-Switch aktiv ist.
- `/metrics` — Prometheus-Textformat.
- `POST /api/v1/regime/classify` — deterministische Regime-Klassifikation.
- `POST /api/v1/risk/evaluate` — Risk-Entscheidung ohne Order.
- `POST /api/v1/execution/shadow` — erzwingt Shadow, auch wenn der Server später Live-fähig wäre.
- `POST /api/v1/execution/paper` — Paper über Sandbox-Broker; nur mit `EXECUTION_MODE=PAPER` ausführbar, sonst fail-closed `REJECTED`.
- `GET /api/v1/audit/events` — hash-kettige Audit-Events.
- `GET /api/v1/kill-switch`, `POST /api/v1/kill-switch/activate`, `POST /api/v1/kill-switch/reset` — Operator-Kontrolle.

**Alpha-Sicherheitshinweis:** Die API hat keine eingebaute Authentifizierung/Autorisierung. Sie gehört hinter eine authentifizierende Gateway-/Netzwerkschicht, bevor sie nicht vertrauenswürdigen Clients ausgesetzt wird. Es gibt bewusst keinen öffentlichen Live-Order-Endpunkt.

## 4. Architektur

```text
MarketDataAdapter / PointInTimeCache
        |
        v
MarketSnapshot -> StrategyContext -> Strategy (AMP122 / Playbook3535)
        |                              |
        |                              v
        |                    TradeIntent (JSON)
        |                              |
        v                              v
RiskGate (deterministic, fail-closed) <---- Account / Regime / Quotes / Earnings
        |
        v
ExecutionEngine -> SHADOW_PAPER | PAPER | TINY_LIVE | LIVE
        |                              |
        |                              +-> BrokerAdapter (Protocol)
        v                              |       +-> SandboxBrokerAdapter (paper only)
AuditLog (JSONL / SQLite / Memory)     |       +-> production adapter (explicit implementation)
        |
        +-> Reconciliation / Health / Metrics

ResearchAgent -> RegimeClassifier / ResearchTool / MCPClient
              -> Backtest-/Screener-Orchestrierung / JSON-Vorschlag
              -X-> kein Broker-Zugriff
```

Module:

| Modul | Verantwortung |
|---|---|
| `src/app/data_layer/` | Markt-/Optionsdaten, IV/HV und Earnings-Kontexte, Point-in-Time-Cache, Regime-Classifer |
| `src/app/research_agent/` | Tool-/MCP-Grenze, Hypothesen-Orchestrierung, Anti-Overfitting-Guardrails |
| `src/app/risk_gate/` | Deterministische Limits, globaler Kill-Switch |
| `src/app/execution_engine/` | Risk-Validierung, Shadow/Paper/Live-Gate, Idempotency, Timeout/Reprice, Reconciliation |
| `src/app/audit_monitor/` | Hash-kettige JSONL-/SQLite-Logs, Slippage |
| `src/app/backtest/` | Event-getriebener Backtest, Shadow-Runner, Split-/Stress-Suite |
| `src/app/api/` | FastAPI und Dashboard |

Die zentralen Pydantic-Verträge liegen in `src/app/schemas.py`: `MarketRegime`, `TradeIntent`, `RiskDecision`, `ExecutionReport`, `AuditEvent` sowie `OptionQuote`, `AccountState`, `RiskContext`, `Fill` und weitere.

## 5. Risk-Gate: verbindliche Regeln

Die Standards sind konservative Alpha-Defaults, keine Markt- oder Broker-Empfehlung. Alle Limits sind in `RiskConfig` bzw. den `OPTINSHANDEL_RISK_*`-Umgebungsvariablen configurierbar, aber mit Validierungen.

| Prüfung | Default / Formel | Verhalten |
|---|---|---|
| Trade-Risiko | `max_loss / equity <= 0.05`; hart max. `0.10` | Überschreitung: `TRADE_RISK_LIMIT` |
| Absolute Trade-Grenze | optional `max_trade_risk_amount` | Überschreitung: `TRADE_RISK_LIMIT` |
| Working Capital | bestehende Exposure + neues `capital_at_risk <= 0.50 * working_capital` | `WORKING_CAPITAL_LIMIT` |
| Cash-/Margin-Puffer | `cash - capital_at_risk >= max(0.10 * equity, margin_used)` | `CASH_BUFFER_LIMIT` |
| Tagesverlust | `-daily_pnl / day_start_equity >= 0.03` oder Lockout | `DAILY_LOSS_LIMIT` / `DAILY_LOSS_LOCKOUT` |
| Drawdown | `(peak_equity - equity) / peak_equity >= 0.10` | `MAX_DRAWDOWN`, Kill-Switch aktiv |
| Datenfrische | Account/Regime/Quotes max. 900 s alter bzw. nicht mehr als 1 s Zukunft | `STALE_*` |
| Spread | `(ask - bid) / mid <= 0.10` | `SPREAD_LIMIT` |
| Liquidität | Volume >= 10 und Open Interest >= 20 | `LIQUIDITY_LIMIT` |
| Earnings | 7 Tage vor Verfall plus 1-Tag-Blackout um das Event | `EARNINGS_BLOCK` |
| Orderart | nur `LIMIT` | `MARKET_ORDER_NOT_ALLOWED` |
| Agenten-Loops | Revenge-Roll, Martingale, Doubling; aktiver unklassifizierter Loop | `AGENT_LOOP_*` |
| Globale Kill-Switch | manuell aktiviert | `KILL_SWITCH_ACTIVE` |

Fehlende Account-, Regime- oder Quote-Daten, unvollständige Snapshots, mehrdeutige Quotes, ungültige Bid/Ask und Quote-Mismatches sind Fail-Closed-Fälle. Frische wird gegen `evaluated_at` geprüft (falls gesetzt, sonst `max(created_at, Snapshot-Zeit)`) — ein Intent, der mit alten Daten gebaut wurde, wird beim späteren Gate-Lauf als `STALE_*`/`INTENT_EXPIRED` abgelehnt. Das Gate verändert Context oder Intent nicht. `RiskGate.require_allowed()` wirft bei Blockade `RiskBlockedError`. Die absolute Trade-Grenze `max_trade_risk_amount` ist optional über `OPTINSHANDEL_RISK_MAX_TRADE_RISK_AMOUNT` konfigurierbar.

### Globaler Kill-Switch

```bash
# Aktivieren (Operator/Gateway erforderlich)
curl -X POST https://<api-host>/api/v1/kill-switch/activate \
  -H 'Content-Type: application/json' \
  -d '{"reason":"incident: data reconciliation failed","actor":"operator"}'

# Status
curl https://<api-host>/api/v1/kill-switch

# Reset nur mit expliziter manueller Bestätigung
curl -X POST https://<api-host>/api/v1/kill-switch/reset \
  -H 'Content-Type: application/json' \
  -d '{"reason":"post-incident review complete","actor":"operator","confirmation":"MANUAL_RESET"}'
```

Aktivierung blockiert neue Intents und macht `/health/ready` nicht bereit. Reset ist kein automatischer Self-Healing-Schritt. Details: [docs/INCIDENT_RESPONSE.md](docs/INCIDENT_RESPONSE.md).

## 6. Referenz-Strategien und Annahmen

### `Amp122CampaignStrategy`

- Benötigt fünf passende, liquide Quotes desselben Underlyings: ein Long nahe 35 Delta und vier Short-Legs nahe 20/30/40/50 Delta.
- Erzeugt **ein Single-Ticket-Intent** mit fünf Legs; Campaign-Stages steuern den Zeitpunkt, nicht eine Verdopplung.
- Vol-/Tail-Check blockiert fehlende IV/HV-/Tail-Daten sowie Stress-/Crash-/Spike-Regime nach Default.
- `max_loss`/`capital_at_risk` sind für Sandbox ein **Risk-Budget-Cap**, keine broker-spezifische Marginberechnung. Vor Live muss ein Adapter eine echte Worst-Case-/Margin-Validierung liefern.

### `Playbook3535Strategy`

- Wählt einen Short-Put nahe 35 Delta desselben Underlyings.
- Benötigt `IV / 20d HV >= 1`, prüft Tail-Risiko und überspringt Earnings-Konflikte.
- Red-Day-Skalierung ist standardmäßig `0.5 * base_quantity`, abgerundet auf ganze Contracts; weniger als ein Contract bedeutet kein Trade. Es gibt kein Martingale/Verdoppeln.
- Cash-Cap und Worst-Case-Short-Put-Verlust (`strike * multiplier - Entry-Credit`, ohne Fees/Assignment-Kosten) begrenzen die Menge.
- `profit_target_pct=0.65` und GTC: Das Exit-Ziel ist **65 % des ursprünglichen Credits realisiert**, also 35 % Rest-Credit. Die Paper-Session erzeugt den Exit-Intent selbst aus den aktuellen Quotes (GTC-Limit, Reprice statt Doppel-Order, wenn der Broker das unterstützt).

Beide Strategien sind Research-/Paper-Vorlagen. Sie sind noch keine live-zertifizierten Strategien. Details: [docs/STRATEGIES.md](docs/STRATEGIES.md).

## 7. Backtest-Metriken und Kosten

Der Alpha-Backtester simuliert eine offene Campaign nach der anderen. Entry verwendet Ask/Bid und Exit verwendet Bid/Ask. Slippage wird auf Entry und Exit als adverser Kostenannahme aufgeschlagen; Fees werden pro Leg berechnet. Fehlende Exit-Quotes am Final-Snapshot werden mit Entry-Preisen geschlossen und im Trade sowie in `metadata.missing_exit_quotes` markiert.

Ausgegeben werden:

- `net_pnl`, `net_expectancy` (durchschnittlicher Net-PnL pro Trade), `expectancy_pct`
- `win_rate`, `max_drawdown_pct`, `recovery_time_bars`
- `tail_loss` (positive Größe des empirischen 5.-Perzentil-Outcomes; bei kleinen Stichproben konservativ)
- `slippage`, `fees`, Equity-Curve und vollständige Trade-Details
- Skip-/Risk-Block-Gründe und Annahmen in `metadata`

Der Backtester ist eine Campaign-Simulation, kein vollständiges Portfolio-/Margin-Accounting. Daily P&L wird pro Event zurückgesetzt; Drawdown wird über den Running Peak gemessen. Details: [docs/BACKTESTING.md](docs/BACKTESTING.md).

## 8. Adapter und Credentials

Alpha-Stand (`0.1.0-alpha.9`), jeweils **genau eine** Implementierung je Kategorie, explizit per Name aktiviert:

| Kategorie | Name | Aktivierung | Keys (nur Umgebung) |
|---|---|---|---|
| Marktdaten | `mock` (Default) | `OPTINSHANDEL_DATA_ADAPTER=mock` | keine |
| Marktdaten | `massive` (früher Polygon.io) | `OPTINSHANDEL_DATA_ADAPTER=massive` bzw. `--feed massive` | `MASSIVE_API_KEY` (Legacy: `POLYGON_API_KEY`) |
| Marktdaten (Rotation) | `auto`: massive → sugra → yahoo | `--feed auto` bzw. `OPTINSHANDEL_DATA_ADAPTER=auto` | `MASSIVE_API_KEY`, `SUGRA_API_KEY`; Yahoo ohne Key (`pip install -e .[yahoo]`) |
| Broker | `sandbox` / `mock` (Default) | `OPTINSHANDEL_BROKER_ADAPTER=sandbox` | keine |
| Broker | `alpaca` (Alpaca Paper) | `OPTINSHANDEL_BROKER_ADAPTER=alpaca` bzw. `--broker alpaca` | `ALPACA_PAPER_API_KEY` (`PK`-Prefix), `ALPACA_PAPER_API_SECRET` |

Details: [docs/ADAPTERS.md](docs/ADAPTERS.md). Alle Vendor-Zugriffe laufen über einen injizierbaren Transport; Tests nutzen Fixtures/Fakes und **kein Netzwerk**. Live-Smoke-Tests sind opt-in (`make smoke-massive`, `make smoke-alpaca-paper`; `make doctor` prüft je Massive-Endpunkt den Zugriff), lesen nur und werden ohne Keys übersprungen.

Marktdaten und Broker sind Protocols, keine erfundenen SDK-Aufrufe:

- Marktdaten-Erweiterungspunkte: FlashAlpha, ORATS, ThetaData, CBOE. Massive (früher Polygon.io) ist implementiert.
- Broker-Erweiterungspunkte: Tradier, tastytrade, Interactive Brokers, TradeStation, Schwab.
- Alpha enthält `MockMarketDataAdapter` und `SandboxBrokerAdapter` (`paper_mode=True`).
- Ein nicht implementierter Vendor-Name wirft `AdapterNotConfigured`; er erfindet keine Endpoint- oder SDK-Logik.
- Credentials gehören in einen Secret Manager bzw. eine nicht versionierte `.env`. `.env.example` enthält keine Secrets.

### API-Keys und Secrets

Für Mock-/Shadow-Läufe sind keine API-Keys erforderlich. Für spätere Adapter werden die jeweiligen Vendor-Schlüssel ausschließlich über den Secret Manager der Deployment-Umgebung bereitgestellt (beispielsweise `MASSIVE_API_KEY`, `FLASHALPHA_API_KEY`, `THETADATA_API_KEY` oder `CBOE_API_KEY`). Broker-Zugänge werden erst nach einer expliziten Adapter-Implementierung und Freigabe konfiguriert. Schlüssel niemals in `.env`-Commits, Logs, Snapshot-Dateien, URLs oder Chat schreiben.

**Alpaca-Diagnose:** Mit `--broker alpaca` läuft vor der Session ein Preflight (`GET /v2/account`). Ist das Konto gesperrt oder hat keine Options-Berechtigung (`options_trading_level == 0`), bricht der Lauf mit einer einzeiligen Meldung ab. Orders benötigen echte OCC-Symbole (z. B. `AAPL260821P00100000`), daher ist `--data` mit echten Snapshots Pflicht (Demo-Daten werden abgelehnt). Abgelehnte Orders zeigen `Reason: <code>` im Event (z. B. `ALPACA_HTTP_422_40310000`). Fehlgeschlagene Snapshots werden beim Resume erneut versucht. Ohne Netzwerkzugriff lässt sich das Verhalten nur mit Fakes prüfen; die echte Paper-Antwort bitte mit eigenem Key lokal verifizieren.

Der Alpaca-Paper-Adapter ist technisch paper-only: Host muss exakt `paper-api.alpaca.markets` sein (https), Keys müssen `PK` tragen, `paper_mode=True`; Live-Endpunkte und Live-Keys werden abgelehnt (Test `tests/test_alpaca_paper.py`). Idempotency-Key → stabile `client_order_id` (`opt1-…`), Timeout → `BrokerTimeout` mit Client-ID für Cancel, Reprice → `BrokerRepriceRequired` bei Ablehnung.

## 9. Paper → Shadow → Tiny-Live-Gate

Eine Promotion ist manuell und nicht automatisch:

1. **Daten:** Punkt-in-Time-Reconciliation, vollständige Quotes/Earnings, keine Lookahead-Verletzung.
2. **Research:** chronologischer Out-of-Sample-Split, Parameter-Guardrails, Crash-/Spike-Stresstests und Kosten-/Tail-Analyse.
3. **Shadow:** Intent-/Risk-Parität über mehrere Regime; keine Broker-Calls; die Audit-Kette verifiziert.
4. **Deterministic Gates:** Unit-/Integrationstests für fehlende Daten, Earnings, Drawdown, Daily Loss, Liquidität, Cash-Cap und Agenten-Loops müssen grün sein.
5. **Broker-Validierung:** echter Non-Paper-Adapter, Margin-/Worst-Case-Prüfung, Idempotency-, Timeout-, Reprice- und Reconciliation-Tests in einer kontrollierten Umgebung.
6. **Freigabe:** Config `TINY_LIVE`/`LIVE`, `live_approved=true`, eindeutiger `live_approval_reference`, deterministischer `LiveValidation`-Receipt und Notional-Cap. Tiny-Live darf nicht zu Live eskaliert werden, ohne neue Freigabe.

Auch nach bestandenem Gate bleibt jedes Order durch das Risk-Gate abhängig. Ein Agent kann die Freigabe nicht selbst erteilen.

## 10. Tests, Docker und Betrieb

```bash
pytest                         # Unit-/IntegrationTests (offline, ohne Keys)
ruff check src tests          # statische Checks
python -m app demo            # deterministischer Smoke-Lauf

make doctor                   # read-only Preflight: Massive-Endpunkte und Alpaca-Paper-Konto
make smoke-massive            # opt-in, read-only; ohne MASSIVE_API_KEY+OPTINSHANDEL_LIVE_SMOKE=1 wird übersprungen
make smoke-alpaca-paper       # opt-in, read-only Auth-Check; platziert keine Order

# Docker (nach cp .env.example .env)
docker compose up --build
```

Runtime-Daten und Reports gehören unter `var/` und sind per `.gitignore` ausgeschlossen. JSONL ist append-only mit SHA-256-Hash-Chain und optional fsync; SQLite bietet denselben AuditLog-Vertrag. Eine Hash-Chain ist in Alpha **kein WORM-/Unveränderbarkeits-Garantie-Ersatz** für einen kompromittierten Host. Postgres kann denselben `AuditLog`-Protocol implementieren; ein Postgres-Adapter ist in diesem Alpha nicht mitgeliefert.

Weitere Dokumente:

- [Architektur](docs/ARCHITECTURE.md)
- [Risk-Gate](docs/RISK_GATE.md)
- [Strategien](docs/STRATEGIES.md)
- [Backtesting](docs/BACKTESTING.md)
- [Adapter](docs/ADAPTERS.md)
- [API](docs/API.md)
- [Runbook](docs/RUNBOOK.md)
- [Incident Response](docs/INCIDENT_RESPONSE.md)
- [Annahmen und Risiken](docs/ASSUMPTIONS_AND_RISKS.md)
- [Changelog](CHANGELOG.md)

## 11. Version und Lizenz

Alpha `0.1.0-alpha.9` (Paper-Trading-Stufe: Datenquellen-Rotation `--feed auto` (Massive → Sugra → Yahoo Finance), Massive-Datenfeed (früher Polygon.io), Alpaca-Paper-Broker, Kosten-/Margin-Modell, Paper-Dashboard, `doctor`-Preflight je Quelle). Vorheriger Stand `0.1.0-alpha.6`, siehe [CHANGELOG](CHANGELOG.md). Lizenz: MIT (siehe `LICENSE`). Keine Produktions- oder Live-Einsatzfreigabe ist mit dieser Version verbunden.
