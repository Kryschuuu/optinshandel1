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
  -> AuditLog / AlertSink / Reconciliation
```

ResearchAgent kann Regime klasifizieren, ResearchTools/MCP-Clients aufrufen und Backtest-Spezifikationen orchestrieren. Er erhält keinen ExecutionEngine- oder BrokerAdapter-Referenz und kann keine Live-Freigabe erzeugen.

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
- `RiskConfig` validiert Limits beim Aufbau.
- `KillSwitch` ist thread-sicher und manuell resetbar.
- `fractional_kelly_sizer` ist ein reines Sizing-Werkzeug mit Whole-Contract-Ergebnis.

### execution_engine

- `ExecutionEngine` validiert zunächst das Risk-Gate und auditiert die Autorisierung vor einem Broker-Call.
- `SHADOW_PAPER` erzeugt einen Report mit `broker_called=false`.
- `PAPER` verlangt einen Paper-Broker.
- `TINY_LIVE` und `LIVE` verlangen exakt den konfigurierten Modus, Config-Freigabe, deterministischen Validierungs-Receipt, Non-Paper-Broker und Notional-Cap.
- `BrokerAdapter` definiert submit/get/cancel/reprice. `SandboxBrokerAdapter` ist paper-only.
- `ProfitTargetPlanner` erzeugt GTC-Exit-Intents aus expliziten Referenzpreisen.
- `AlpacaPaperBrokerAdapter` (`alpaca_paper.py`): paper-only REST-Adapter mit hartem Host-/Key-Riegel, stabiler `client_order_id`, Reconcile über Order-ID/Client-ID, Reprice per PATCH (Ersatzorder-ID). `create_broker_adapter` (`factory.py`) wählt explizit `sandbox` (Default) oder `alpaca`.
- `ExecutionEngine.reprice` (PAPER-only) geht durch RiskGate und Audit; der Kill-Switch blockiert auch diesen Pfad.

### data_layer (Marktdaten)

- `MockMarketDataAdapter` (Default) und `PolygonMarketDataAdapter` (`polygon.py`): Vendor-Mapping gegen aufgezeichnete Antworten, Point-in-time-Filter, Decimal aus Strings, Pagination nur auf dem konfigurierten Host.
- `vendor_transport.py`: injizierbarer HTTP-Transport (Stdlib), Timeouts, Retries mit Backoff, Cross-Host-Redirect-Schutz. Alle Vendor-Zugriffe laufen hier durch; Tests verwenden Fakes.
- `factory.py`: `create_market_data_adapter(name)`; reservierte Namen werfen `AdapterNotConfigured`/`UnconfiguredMarketDataAdapter` mit actionable Hinweis.

### audit_monitor

- `AuditLog`: `append_event`, `list_events`, `verify`.
- JSONL und SQLite implementieren eine SHA-256-Hash-Chain. Memory ist für Tests/Embedding.
- `calculate_slippage` unterscheidet Expected Fill, Actual Fill und ursprüngliches Limit.
- `AlertSink` wird durch Logging oder einen explizit konfigurierten Webhook implementiert.

### backtest und worker

- `BacktestEngine`: Campaign-Level-Event-Simulation mit Kosten und Risiko-Gate.
- `ShadowRunner`:Strategy-/Risk-/Execution-Fluss ohne Broker.
- `BacktestSuite`: echte chronologische Splits und dokumentierte Trade-Outcome-Stresstests.
- `ShadowWorker`: batch-orientierte Shadow-Schnittstelle; keine Live-Queue.

## Persistenz und Integrität

JSONL wird bei jedem Append geflusht und optional fsync'ed. Beim Start und vor Append wird die Chain verifiziert. SQLite speichert dieselben Event-JSON-Werte mit sequentieller Primary Key. Die Chain erkennt nachträgliche Änderungen, ersetzt aber keine WORM-Speicherung, Backup-, Zugriffskontrollen oder Host-Härtung.

## Extension Points

Implementiert (alpha.2): Marktdaten `polygon` (REST), Broker `alpaca` (Alpaca Paper REST). Reserviert, nicht implementiert: FlashAlpha, ORATS, ThetaData, CBOE (Marktdaten); IBKR Paper (ib_async), Tradier, tastytrade, TradeStation und Schwab (Broker). Ein weiterer Adapter implementiert das jeweilige Protocol, validiert point-in-time und Credentials und wird explizit in der Factory ausgewählt. Live-Broker sind **nicht** implementiert; der Paper-Adapter kann keine Live-Endpunkte erreichen.
