# Changelog

Alle notable Changes werden nach [Keep a Changelog](https://keepachangelog.com/) strukturiert. Die Versionierung folgt Semantic Versioning mit Alpha-Präfix.

## [0.1.0-alpha.2] - 2026-12-30

### Added

- **Polygon-Datenadapter** (`PolygonMarketDataAdapter`, `OPTINSHANDEL_DATA_ADAPTER=polygon`, `paper --feed polygon`): Options-Snapshot-Chain (`/v3/snapshot/options`, Pagination über `next_url` nur auf dem konfigurierten Host), Underlying-Quote, VIX-Regime. Mapping Vendor → `OptionQuote`/`MarketRegime` mit Decimal aus Strings; fehlende Felder bleiben `None`; fehlerhafte Kontrakte werden gezählt (`last_diagnostics.skipped_quote_reasons`), nie erfunden.
- **Point-in-time-Schutz**: Quotes/Underlying/VIX mit Zeitstempel nach `as_of` werden verworfen; ein Snapshot mit neuerem Live-Stand für ein historisches `as_of` liefert `None` (fail-closed). Zusätzlich läuft jeder Snapshot durch `PointInTimeCache`.
- **Vendor-Transport** (`app.vendor_transport`): injizierbarer HTTP-Transport (Stdlib `urllib`), Timeouts, Retries mit exponentiellem Backoff auf 429/5xx/Transportfehler, keine Secrets in Fehlermeldungen, Cross-Host-Redirects werden verweigert.
- **Broker-Paper-Adapter `AlpacaPaperBrokerAdapter`** (`OPTINSHANDEL_BROKER_ADAPTER=alpaca`, `paper --broker alpaca`): `submit_order`, `get_order`, `cancel_order`, `reprice_order` über die Alpaca-Paper-REST-API; einfache Limit-Orders und `mleg`-Spreads (Netto-Limit pro Aktie, GCD-`ratio_qty`); stabile `client_order_id` aus dem Idempotency-Key (`opt1-` + SHA-256); Reconcile über `get_order` und `client_order_id`.
- **Harte Paper-Riegel**: nur `https://paper-api.alpaca.markets`, nur `PK`-Keys, Prüfung vor jedem HTTP-Aufruf; `paper_mode=True` ist fest.
- **Factories**: `create_market_data_adapter` (`mock`, `polygon`; übrige Namen → `UnconfiguredMarketDataAdapter` mit actionable Fehler) und `create_broker_adapter` (`sandbox`/`mock` Default, `alpaca`/`alpaca_paper`; ohne Keys `BrokerNotConfigured`).
- **PaperSession-Kostenmodell**: `fee_per_leg` (Entry und Exit) und `slippage_bps` (Defaults `0`); CLI `--fee-per-leg`, `--slippage-bps`; Report-Metadaten `fees_modeled`, `slippage_modeled`, `total_fees_modeled`, `total_slippage_modeled` sind dynamisch.
- **Margin-Näherung**: `margin_used` = Summe `max_loss` offener Positionen (`margin_basis=ALPHA_MAX_LOSS_APPROXIMATION`), im Report mit expliziter Alpha-Grenze.
- **GTC-Exit über Reprice**: Wenn der Broker `supports_reprice` meldet, wird ein offener GTC-Exit über `ExecutionEngine.reprice` (RiskGate + Audit, PAPER-only) angepasst; sonst fresh Limit-Intent (nie Market). Fallback ist im Report dokumentiert (`gtc_exit_fallback`).
- **Read-only Endpunkt** `GET /api/v1/paper/session` aus dem persistierten State.
- **Dashboard** `GET /`: Session-Status, offene Positionen mit Mark-to-Market, Events/Audit, Equity-Sparkline (SVG ohne Libraries), Kill-Switch-Buttons mit `MANUAL_RESET`-Bestätigung. Nur relative URLs.
- **CLI**: `paper --broker sandbox|alpaca`, `--feed mock|polygon`, `--symbol`, `--as-of`, `--fee-per-leg`, `--slippage-bps`.
- **Make-Targets**: `paper-costs`, `smoke-live`, `smoke-polygon`, `smoke-alpaca-paper` (env-gated, read-only).
- **Tests**: 45 neue Tests (Polygon-Mapping gegen JSON-Fixtures, Alpaca-Guards/Idempotency/Timeout/Reprice gegen Fake-Transport, Fee-/Slippage-/Margin-Handrechnung, Kill-Switch blockiert Exits, Dashboard/API/CLI-Fehlerpfade, `.env.example` ohne Werte).

### Changed

- `SandboxBrokerAdapter.supports_reprice = False` (explizit); der Sandbox-Broker ist unverändert paper-only.
- Im Sandbox-Modus wird modellierte Slippage auf die Limit-Preise angewendet; externe Broker-Fills werden 1:1 übernommen (realisierte Slippage = Limit − Fill).
- `.env.example`: Adapter-Schalter, Vendor-Timeouts und Secret-**Namen** (ohne Werte) ergänzt; `OPTINSHANDEL_BROKER_ADAPTER` nennt `sandbox` als Default.
- `PaperSession` Zustandsformat `version=1` mit Kosten-, Margin- und Reprice-Feldern; Resume mit abweichender Strategie/Konfiguration wird abgelehnt.

### Fixed

- CLI meldet fehlende Keys, Live-Endpunkte, Vendor-Fehler und ungültige Kostenwerte als einzeilige `error:`-Meldung mit Exit 1 statt Traceback.

### Security

- Keine Live-Order-Funktion: der Alpaca-Adapter kann nur Paper-Endpunkte erreichen; Live-Endpunkte und Live-Keys werden abgelehnt.
- Live-Gates (`live_approved`, `live_approval_reference`, deterministischer Validator, Notional-Cap, Non-Paper-Broker) unverändert; `SHADOW_PAPER` bleibt Default.
- Vendor-Keys nur über Umgebung/Secret-Manager; `SecretStr` maskiert sie in `repr`; sie erscheinen nicht in Logs, Audit oder Fehlermeldungen.
- Die Alpha-API hat weiterhin keine eingebaute Authentifizierung (siehe `docs/API.md`).

### Known Alpha Limitations

- **Keine Live-Smoke-Ausführung in dieser Umgebung**: Die Live-Smoke-Tests sind implementiert, aber ohne Keys übersprungen; die Verifikation gegen echte Vendor-Endpunkte steht aus.
- **IBKR Paper (DU, ib_async) ist nicht implementiert**; der Paper-Broker ist Alpaca Paper (Fallback laut Auftrag). Die Auswahl ist als Erweiterungspunkt in `create_broker_adapter` vorbereitet.
- Polygon liefert keinen IV/HV-Ratio, kein Tail-Risk-Score und keinen Vorwärts-Earnings-Kalender: Regime bleibt `INCOMPLETE`, Strategien und Risk-Gate fail-closed.
- `margin_used` ist eine Näherung (`max_loss`), kein SPAN-/Portfolio-Margin.
- Kein Partial-Fill-Modell im Sandbox-Broker; Fills dort sind idealisiert zum Limit (Kosten nur über die Parameter).
- Die API bleibt ohne Authentifizierung; Betrieb hinter einem Gateway ist Pflicht.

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

- Keine Live-Zertifizierung der Referenzstrategien (Stand alpha.1; siehe alpha.2 Known Limitations).
- Kein vollständiges Portfolio-/Margin-Accounting im Backtester.
- JSONL/SQLite Hash-Chain ist nicht WORM; Host- und Secret-Sicherheit bleiben Betriebspflichten.
- API-Authentifizierung muss extern bereitgestellt werden; Postgres-Audit und ZeroMQ/WebSocket-Alerts sind Extension Points.

## [Unreleased]

- IBKR-Paper-Adapter (ib_async, DU-Konto) hinter demselben BrokerAdapter-Protocol.
- ThetaData/FlashAlpha/ORATS/CBOE-Datenadapter hinter demselben MarketDataAdapter-Protocol.
- Geplante Postgres-Audit- und weitere Alert-Adapter.
- Geplante Live-Zertifizierung erst nach dokumentiertem Paper-/Shadow-/Tiny-Live-Gate.
