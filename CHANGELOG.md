# Changelog

Alle notable Changes werden nach [Keep a Changelog](https://keepachangelog.com/) strukturiert. Die Versionierung folgt Semantic Versioning mit Alpha-Präfix.

## [0.1.0-alpha.1] - 2026-12-30

### Added

- Initial modular Python 3.11+ Alpha mit `pyproject.toml`, FastAPI, Shadow-Worker und CLI.
- Pydantic-Verträge für MarketRegime, TradeIntent, RiskDecision, ExecutionReport, AuditEvent und unterstützende Market-/Account-/Fill-Modelle.
- Deterministisches, fail-closed Risk-Gate mit Trade-Risk-, Working-Capital-, Cash-/Margin-, Spread-, Liquiditäts-, Earnings-, Freshness-, Daily-Loss- und Drawdown-Regeln.
- Fractional-Kelly-Sizer mit Clamping, Whole-Contract-Rundung und Fail-Closed-Verhalten bei ungültigen Statistiken.
- Globaler, thread-sicherer Kill-Switch mit auditiertem manuellen Reset und API-/Health-Integration.
- `Amp122CampaignStrategy` als Single-Ticket-1-2-2-Referenz mit Campaign-Stages und Vol-/Tail-Check.
- `Playbook3535Strategy` mit IV/HV-Filter, Red-Day-Skalierung, Earnings-Skip, Cash-Cap, 35-Delta-Short-Put und 65-%-GTC-Ziel.
- Point-in-Time-Cache, Mock-Marktdatenadapter, deterministischer Regime-Classifer und explizite Vendor-Extension-Points.
- ResearchAgent-/MCP-/Tool-Grenzen und Anti-Overfitting-Guardrails ohne Order-Router-Funktion.
- Event-getriebener Backtester mit Bid/Ask, Slippage, Fees, Net Expectancy, Max Drawdown, Recovery Time, Tail Loss und Equity-Curve.
- Chronologische Out-of-Sample-Splits und Crash-/Spike-Trade-Outcome-Stresstests.
- Shadow-Runner und Shadow-Worker ohne Broker-Calls.
- ExecutionEngine mit Shadow/Paper/Tiny-Live/Live-Modi, Idempotency, Timeout-/Reprice-Grenzen, Reconciliation und Live-Validierungs-Receipt.
- Paper-only SandboxBrokerAdapter und ProfitTargetPlanner für explizite Referenzpreise.
- Hash-kettige JSONL-/SQLite-/Memory-AuditLogs, Slippage-Tracking sowie Logging-/Webhook-Alert-Sinks.
- FastAPI-Health-, Readiness-, Metrics-, Risk-, Shadow-, Audit-, Regime- und Kill-Switch-Endpunkte.
- Minimales Dashboard ohne externe Assets und ohne localhost-Browser-Calls.
- Docker-/Compose-Setup, `.env.example`, ausführliches Runbook und Technikdokumentation.
- Unit-/Integrationstests für Schemas, Risk-Gate, Sizing, Adapter, Strategien, Execution, Audit, Backtest/Shadow, Research, API, CLI und Kill-Switch.

### Security

- Default ist `SHADOW_PAPER`; Live benötigt Config-Freigabe, deterministische Validierung, Non-Paper-Broker und Notional-Cap.
- Mode-Overrides können die Config nicht zu Paper/Live umgehen; Tiny-Live und Live sind getrennt.
- Audit-Fehler blockieren die Autorisierung vor einem Broker-Call.
- Naive Datetimes, gebrochene Alpha-Order-Legs und fehlende/verdächtige Daten werden abgelehnt.

### Changed

- Erstausgabe; keine früheren Release-Änderungen.

### Known Alpha Limitations

- Keine echten Vendor-/Broker-SDK-Adapter und keine Live-Zertifizierung der Referenzstrategien.
- Kein vollständiges Portfolio-/Margin-Accounting im Backtester.
- JSONL/SQLite Hash-Chain ist nicht WORM; Host- und Secret-Sicherheit bleiben Betriebspflichten.
- API-Authentifizierung muss extern bereitgestellt werden; Postgres-Audit und ZeroMQ/WebSocket-Alerts sind Extension Points.

## [Unreleased]

- Geplante echte, credential-basierte Adapter hinter denselben Protocols.
- Geplante Postgres-Audit- und weitere Alert-Adapter.
- Geplante Live-Zertifizierung erst nach dokumentiertem Paper-/Shadow-/Tiny-Live-Gate.
