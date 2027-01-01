# Architektur

## Ziel und Grenzen

Optinshandel1 trennt Research, deterministische Risikoentscheidung und Execution. Der Agent ist kein Order-Router. Die Execution-Engine ist der einzige Ort, der einen BrokerAdapter aufrufen darf, und nur nach einem `ALLOW`-Risk-Decision.

## Abhängigkeit und Datenfluss

```text
MarketDataAdapter
  -> MarketSnapshot (point in time)
  -> StrategyContext
  -> StrategyDecision / TradeIntent
  -> RiskGate.evaluate()
  -> ExecutionEngine.execute()
  -> BrokerAdapter (nur PAPER oder freigegebener Live-Modus)
  -> ExecutionReport / Fill
  -> AuditLog / Reconciliation / Health
```

ResearchAgent kann Regime klasifizieren, ResearchTools/MCP-Clients aufrufen und Backtest-Spezifikationen orchestrieren. Er erhält keinen ExecutionEngine- oder BrokerAdapter-Referenz und kann keine Live-Freigabe erzeugen.

## Laufende Programme und Dateien

```text
bot / radar ──> PaperBot ──> PaperSession ──> RiskGate ──> Broker (Sandbox | Alpaca Paper)
                                  │
                                  ├──> var/paper_state.json, var/paper_state.bot.json
                                  ├──> var/audit/paper.sqlite3
                                  └──> var/reports/journal.html
radar ──────────> var/radar.json
serve (API, Dashboard, /journal)  ──liest──> obige Dateien
tui --live                        ──liest──> obige Dateien
alle drei Oberflächen/Bot  <──> var/kill_switch.json
```

Die Prozesse sprechen nur über Dateien miteinander. Nur ein Schreiber (`bot` **oder** `radar`) je State-Datei; es gibt keine Dateisperre.

## Module

### data_layer

- `MarketDataAdapter`: `get_snapshot(symbol, as_of)`.
- `PointInTimeMarketDataAdapter`: optionale Regime-/Quote-/Earnings-Zugriffe.
- `PointInTimeCache`: sortiert Snapshots, wählt den letzten Stand `<= as_of` und filtert future Quotes. Future genestete Daten werden als `INCOMPLETE` markiert, nicht still als vollständig ausgegeben.
- `MockMarketDataAdapter`: deterministischer Sandbox-Adapter; fehlende Stände liefern `None`.
- `RegimeClassifier`: Schwellen für VIX, IV/HV und Tail-Risiko; keine KI-Entscheidung.

### research_agent

- `ResearchTool` und `MCPClient` sind Protocols.
- `FunctionResearchTool` und `MCPResearchTool` adapterisieren nur Research-Funktionen.
- `AntiOverfittingGuard` verlangt chronologische Splits, Out-of-Sample, begrenzte Parametergrids und Crash-/Spike-Stresstests.
- `ResearchAgent.propose_trade()` liefert einen `StrategyDecision`; er sendet keine Orders.

### risk_gate

- `RiskGate` ist deterministisch für einen gegebenen Context und einen gegebenen Kill-Switch-Zustand.
- `RiskConfig` validiert Limits beim Aufbau; die optionale absolute Trade-Grenze `max_trade_risk_amount` kommt aus `OPTINSHANDEL_RISK_MAX_TRADE_RISK_AMOUNT`.
- `KillSwitch` ist thread-sicher, manuell resetbar und kann aus einem persistierten Session-State restauriert werden (`restore`).
- Positionsgrößen kommen aus der Strategie (Risk-Budget-Cap, Whole-Contracts); ein separates Sizing-Modul (früher `fractional_kelly_sizer`) wurde entfernt.

### execution_engine

- `ExecutionEngine` validiert zunächst das Risk-Gate und auditiert die Autorisierung vor einem Broker-Call.
- `SHADOW_PAPER` erzeugt einen Report mit `broker_called=false`.
- `PAPER` verlangt einen Paper-Broker.
- `TINY_LIVE` und `LIVE` verlangen exakt den konfigurierten Modus, Config-Freigabe, deterministischen Validierungs-Receipt, Non-Paper-Broker und Notional-Cap.
- `BrokerAdapter` definiert submit/get/cancel/reprice. `SandboxBrokerAdapter` ist paper-only.
- `AlpacaPaperBrokerAdapter` (`alpaca_paper.py`): paper-only REST-Adapter mit hartem Host-/Key-Riegel, stabiler `client_order_id`, Reconcile über Order-ID/Client-ID, Reprice per PATCH (Ersatzorder-ID). `create_broker_adapter` (`factory.py`) wählt explizit `sandbox` (Default) oder `alpaca`.
- GTC-Exit-Intents erzeugt die `PaperSession` selbst aus aktuellen Quotes (Profit-Target 65 % Rest-Credit); ein separater Planer wurde entfernt.
- `ExecutionEngine.reprice` (PAPER-only) geht durch RiskGate und Audit; der Kill-Switch blockiert auch diesen Pfad.

### data_layer (Marktdaten)

Quellen: `massive` (Primär), `sugra` (Fallback), `yahoo` (letzte Stufe, optional). `FailoverMarketDataAdapter` (`failover.py`) rotiert pro Anfrage in konfigurierter Reihenfolge, mit Cooldown, und liefert jeden Snapshot aus genau einer Quelle. Gemeinsamer Snapshot-Aufbau für Sugra und Yahoo: `snapshot_builder.py`.


- `MockMarketDataAdapter` (Default) und `MassiveMarketDataAdapter` (`massive.py`, früher Polygon.io; `polygon.py` ist nur noch ein Alias-Modul): Vendor-Mapping gegen dokumentierte Antwortformate (`tests/fixtures/massive_*.json`), Point-in-time-Filter, Decimal aus Strings, Pagination nur auf dem konfigurierten Host.
- `vendor_transport.py`: injizierbarer HTTP-Transport (Stdlib), Timeouts, Retries mit Backoff, Cross-Host-Redirect-Schutz. Alle Vendor-Zugriffe laufen hier durch; Tests verwenden Fakes.
- `factory.py`: `create_market_data_adapter(name)` (`massive`, Legacy-Name `polygon`); reservierte Namen werfen `AdapterNotConfigured`/`UnconfiguredMarketDataAdapter` mit actionable Hinweis.

### Bot, Radar, Journal

- `paper_session.py`: Konto und Campaign-Logik.
- `paper_bot.py`: Zyklus (Daten holen, anreichern, Schritt, speichern, Journal); keine Entscheidung bei veralteten Daten.
- `data_layer/enrich.py`: Delta (Black-Scholes), IV/HV, Tail-Risk des Betreibers.
- `market_watch.py`, `radar.py`: Tageskurse, Signale, ETF-Put-Spread-Scan. Der Options-Scan nutzt Yahoo.
- `journal.py`, `charts.py`: HTML-/CSV-Bericht mit Inline-SVG, ohne Abhängigkeiten.
- `tui.py` (Replay), `tui_live.py` (Monitor).

### audit_monitor

- `AuditLog`: `append_event`, `list_events`, `verify`.
- JSONL und SQLite implementieren eine SHA-256-Hash-Chain. Memory ist für Tests/Embedding.
- `calculate_slippage` unterscheidet Expected Fill, Actual Fill und ursprüngliches Limit.
- Automatisches Alerting (Webhook/Logging-Sinks) wurde entfernt; Alerting läuft über Dashboard, `/health*`, `/metrics` und die Audit-Events.

### backtest und worker

- `BacktestEngine`: Campaign-Level-Event-Simulation mit Kosten und Risiko-Gate. Daily P&L wird pro Kalendertag gemessen; jedes geöffnete Ticket zählt als `campaign_step`, so dass Stage-Limits (AMP 1-2-2) aktiv sind.
- `ShadowRunner`: Strategy-/Risk-/Execution-Fluss ohne Broker (auch für den CLI-Befehl `worker`); keine Live-Queue. Ein separates `ShadowWorker`-Modul wurde entfernt.

## Persistenz und Integrität

JSONL wird bei jedem Append geflusht und optional fsync'ed. Beim Start und vor Append wird die Chain verifiziert. SQLite speichert dieselben Event-JSON-Werte mit sequentieller Primary Key. Die Chain erkennt nachträgliche Änderungen, ersetzt aber keine WORM-Speicherung, Backup-, Zugriffskontrollen oder Host-Härtung.

## Extension Points

Implementiert: Marktdaten `massive` (früher Polygon.io), `sugra`, `yahoo`; Broker `sandbox`, `alpaca` (Alpaca Paper REST). Reserviert, nicht implementiert: FlashAlpha, ORATS, ThetaData, CBOE (Marktdaten); IBKR Paper (ib_async), Tradier, tastytrade, TradeStation und Schwab (Broker). Ein weiterer Adapter implementiert das jeweilige Protocol, validiert point-in-time und Credentials und wird explizit in der Factory ausgewählt. Live-Broker sind **nicht** implementiert; der Paper-Adapter kann keine Live-Endpunkte erreichen.
