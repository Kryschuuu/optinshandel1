# Adapter-Verträge

Stand `0.1.0-alpha.3`. Jede Kategorie hat **genau eine** echte Implementierung; alle anderen Namen sind reserviert und werfen einen actionable Fehler. Die Auswahl erfolgt explizit über Konfiguration, nie implizit.

## Übersicht

| Kategorie | Schalter | Implementierung | Keys (nur Umgebung) | Netzwerk in Tests |
|---|---|---|---|---|
| Marktdaten | `OPTINSHANDEL_DATA_ADAPTER` (`mock` Default) | `mock`, `polygon` | `POLYGON_API_KEY` | nein (Fixtures/Fakes) |
| Broker | `OPTINSHANDEL_BROKER_ADAPTER` (`sandbox`/`mock` Default) | `sandbox`, `alpaca` (Alpaca Paper) | `ALPACA_PAPER_API_KEY`, `ALPACA_PAPER_API_SECRET` | nein (Fake-Transport) |

Reservierte Namen (nicht implementiert): Marktdaten `flashalpha`, `orats`, `thetadata`, `cboe`; Broker `ibkr` (IBKR Paper DU, Follow-up), `tradier`, `tastytrade`, `tradestation`, `schwab`.

## Marktdaten

```python
class MarketDataAdapter(Protocol):
    def get_snapshot(self, symbol: str, as_of: datetime) -> MarketSnapshot | None: ...
```

Vertrag: nur Daten mit Zeitstempel `<= as_of`; fehlende Daten als `None`/leer, nie erfunden; Credentials nur aus der Umgebung.

### Polygon (`polygon`)

Ein Aufruf liefert einen Snapshot aus drei REST-Endpunkten (alle über den injizierbaren Transport):

| Zweck | Endpunkt |
|---|---|
| Options-Chain inkl. Quotes, Greeks, IV, Volume, OI | `GET /v3/snapshot/options/{underlying}` (Pagination über `next_url`, nur auf demselben Host) |
| Underlying-Kurs | `GET /v2/snapshot/locale/us/markets/stocks/tickers/{symbol}` |
| VIX-Regime (optional) | `GET /v2/snapshot/locale/us/markets/indices/tickers/VIX` (404 → `UNKNOWN`, kein geratener Wert) |

Mapping (`OptionQuote`): OCC-Symbol `ROOT YYMMDD C|P STRIKE×1000` wird geparst; Expiration, Strike und Right müssen mit `details` übereinstimmen (sonst Kontrakt verworfen). `bid`/`ask` aus `last_quote` (Strings → `Decimal`, `ask ≥ bid ≥ 0`), `delta` aus `greeks`, `iv` aus `implied_volatility`, `volume` aus `day`, `open_interest`, `underlying_price` aus `underlying_asset` (nur wenn nicht neuer als `as_of`), sonst Underlying-Kurs. Felder, die Polygon nicht liefert, bleiben `None`.

Point-in-time:
- Quotes, Underlying und VIX mit Zeitstempel nach `as_of` werden nicht ausgeliefert. Quotes werden übersprungen und gezählt (`adapter.last_diagnostics["skipped_quote_reasons"]`), der Snapshot wird `INCOMPLETE`.
- Ist der Live-Underlying-Kurs neuer als ein historisches `as_of`, liefert der Adapter `None` (Live-REST kann keine Historie; nichts wird zurückdatiert).
- Jeder Snapshot läuft zusätzlich durch `PointInTimeCache` (zweite Lookahead-Sperre).
- Keine Chain ohne gültige Quotes → `PolygonDataError` (fail-closed).

Regime-Grenzen: Polygon liefert **kein** `iv_20d_hv_ratio`, **keinen** `tail_risk_score` und **keinen** Vorwärts-Earnings-Kalender. Diese Felder bleiben `None`; das Regime ist `DataQuality.INCOMPLETE`, Strategien und Risk-Gate handeln damit fail-closed. `EarningsEvents` nur über den Konstruktor (`earnings_events=`) vom Operator. Optional kann ein deterministischer `regime_provider` die fehlenden Felder aus einer externen Quelle liefern.

Transport: Timeout `OPTINSHANDEL_VENDOR_TIMEOUT_SECONDS` (Default 5), Retries `OPTINSHANDEL_VENDOR_MAX_RETRIES` (Default 3) mit exponentiellem Backoff auf 429/5xx und Transportfehler; 4xx (außer 429) sofort Fehler. Fehlermeldungen enthalten keinen Key und keinen Response-Body. Base-URL muss `https://api.polygon.io` (oder `api.massive.com`) sein.

Fixtures: `tests/fixtures/polygon_*.json` (aufgezeichnete Antworten, keine echten Daten). Live-Smoke: `make smoke-polygon` (read-only, opt-in).

## Broker

```python
class BrokerAdapter(Protocol):
    paper_mode: bool
    def submit_order(self, intent, idempotency_key, timeout_seconds=5.0) -> BrokerOrderResult: ...
    def get_order(self, order_id: str) -> BrokerOrderResult: ...
    def cancel_order(self, order_id: str) -> BrokerOrderResult: ...
    def reprice_order(self, order_id: str, intent: TradeIntent) -> BrokerOrderResult: ...
```

### Sandbox (`sandbox`, Default)

In-Memory, `paper_mode=True`, Fills sofort zum Limit (idealisiert), `supports_reprice=False`. Kosten werden in der PaperSession über `fee_per_leg`/`slippage_bps` modelliert.

### Alpaca Paper (`alpaca`)

Warum Alpaca statt IBKR als erste Paper-Umgebung: reines REST über die Standardbibliothek, deterministische Request-/Response-Abbildung, kein TWS/Gateway-Prozess. IBKR Paper (DU-Konto über `ib_async`) bleibt als Follow-up vorgesehen.

Harte Riegel (technisch, nicht nur Konfiguration):
- Endpunkt muss exakt `https://paper-api.alpaca.markets` sein; sonst `BrokerPaperGuardError` bei Konstruktion **und** vor jedem HTTP-Aufruf (Mutation des Basis-URL wird erkannt).
- Key muss mit `PK` beginnen (Paper-Key); Live-Keys (`AK…`) werden abgelehnt.
- Redirects auf andere Hosts werden verweigert; Secrets erscheinen nie in Fehlermeldungen.
- `paper_mode = True`, `supports_reprice = True`.

Abbildung:
- Idempotency: `client_order_id = "opt1-" + sha256(idempotency_key)[:32]`. Vor jedem `POST` wird per `client_order_id` nachgesehen; ein Retry erzeugt keinen zweiten Auftrag.
- Einzelleg: `order_class=simple`, `limit_price` pro Aktie (nie × 100), Seite `buy`/`sell`, `time_in_force` `day`/`gtc`.
- Mehrleg (2–4 Legs gleicher Menge): `order_class=mleg`, Netto-Limit pro Aktie (Debit positiv, Credit negativ, GCD-normierte `ratio_qty`), `position_intent` `*_to_open` bzw. `*_to_close` für Profit-Target-Exits.
- Timeout beim Submit → `BrokerTimeout` mit der stabilen Client-ID (Engine ruft `cancel_order`, das per Client-ID auflöst).
- Reprice (`PATCH /v2/orders/{id}`): Alpaca liefert die **Ersatzorder mit neuer ID**; diese ID ist danach die arbeitende Order. Abgelehnte Replace → `BrokerRepriceRequired` (Engine/Session wählt den Fallback). Nie eine Market-Order.
- Reconcile: `get_order` über Order-ID oder Client-ID; Status-Mapping `new/accepted/pending_*` → SUBMITTED, `partially_filled`, `filled`, `canceled`, `rejected`, `expired`; der alte Auftrag nach Replace (`replaced`) → CANCELLED.
- Fills werden nur mit bekanntem Intent gemappt; ohne Intent (fremder Prozess) wird der Status ohne erfundene Preise gemeldet (`FILL_MAPPING_REQUIRES_INTENT`).

Tests: `tests/test_alpaca_paper.py` (Fake-Transport + recorded Fixtures `tests/fixtures/alpaca_order_*.json`): Guards, Idempotency, Timeout, mleg-Payload, Reconcile, Reprice (akzeptiert/abgelehnt), Cancel-Idempotenz.

Live-Smoke: `make smoke-alpaca-paper` ist read-only (Lookup einer nie eingereichten Client-ID → `None` beweist die Authentifizierung), platziert keine Order und wird ohne Keys übersprungen.

### Ausgewählter Adapter in Anwendungen

- `python -m app paper --broker sandbox|alpaca` (Default `sandbox`).
- `create_app` verwendet `OPTINSHANDEL_BROKER_ADAPTER`; `alpaca` ohne Keys lässt den App-Start scheitern (fail-closed, `BrokerNotConfigured`).
- `create_market_data_adapter(name)` für Marktdaten; ohne Key liefert `polygon` einen `UnconfiguredMarketDataAdapter`, der bei Nutzung mit Hinweis auf `POLYGON_API_KEY` scheitert.

## Execution-Sicherheit

- Nur Limit-Intents sind zulässig; kein Market-Order-Fallback.
- Idempotency-Key verhindert doppelte Orders (Sandbox und Alpaca).
- Timeout löst einen Cancel-Versuch aus, wenn eine Order-ID bzw. Client-ID vorhanden ist.
- RepriceRequired wird an den Adapter delegiert; GTC-Exits werden über `ExecutionEngine.reprice` (RiskGate inkl. Kill-Switch + Audit) angepasst.
- `reconcile()` liest den Broker-Status und auditiert den Abgleich.
- Audit muss vor `submit_order` verfügbar sein; sonst wird nicht submitted.

## Live-Freigabe

Für Tiny-Live/Live sind alle folgenden Bedingungen erforderlich:

1. exakt konfigurierter Modus (`TINY_LIVE` oder `LIVE`);
2. `live_approved=true` und nicht leerer `live_approval_reference`;
3. Non-Paper-Broker;
4. `LiveValidation(passed=true, validator="deterministic", reference=<gleicher Reference>)`;
5. Notional innerhalb `live_max_notional`.

Ein Agent oder ein Mode-Override kann diese Gates nicht ersetzen. Tiny-Live und Live sind getrennt konfiguriert.

## Alerts und Audit

`AuditLog` kann durch JSONL, SQLite, Memory oder einen Postgres-Adapter implementiert werden. Automatisches Alerting (Logging-/Webhook-Sinks) wurde entfernt; Benachrichtigung läuft über Dashboard, `/health*`, `/metrics` und die Audit-Events. ZeroMQ/WebSocket-Alerts sind Extensions.

## Alpaca Paper: Diagnose und Fehlercodes (0.1.0-alpha.3)

Ablauf eines Laufs mit `--broker alpaca --data <echte Snapshots>`:

1. **Argument-Prüfung (lokal, kein Netzwerk):** Demo-Daten und fehlendes `--data`/`--feed polygon` werden mit Exit 1 abgelehnt.
2. **Preflight:** `GET /v2/account`. Gesperrtes Konto (`ALPACA_ACCOUNT_BLOCKED`) oder `options_trading_level == 0` (`ALPACA_OPTIONS_DISABLED`) → Abbruch vor der Session.
3. **Symbolprüfung vor jedem Order-Call:** OCC-Format, ganzzahlige Kontrakte. Verstoß → `INVALID_OPTION_SYMBOL` (lokal, kein HTTP).
4. **Order:** Ablehnung → `AlpacaOrderError(error_code, status_code, vendor_code)`; Event-Detail endet mit `Reason: <code>`.

| Code | Bedeutung | Typische Abhilfe |
|---|---|---|
| `INVALID_OPTION_SYMBOL` | Symbol nicht OCC-konform | Echte Snapshots mit OCC-Symbolen verwenden |
| `ALPACA_OPTIONS_DISABLED` | Options-Level 0 | Im Paper-Konto Options-Trading aktivieren |
| `ALPACA_ACCOUNT_BLOCKED` | Konto gesperrt | Alpaca-Paper-Konto prüfen |
| `ALPACA_HTTP_422_40310000` | Options nicht erlaubt (Vendor-Code) | Konto-Berechtigung prüfen |
| `ALPACA_HTTP_<status>[_<vendor_code>]` | Sonstige Ablehnung | Vendor-Code und Doku nachschlagen |

Retry-Verhalten: `ERROR`/`REJECTED`-Snapshots gelten nicht als verarbeitet und werden beim nächsten Lauf erneut versucht. Ein State mit anderem `broker_kind` wird verweigert.

Grenzen: Die Sandbox hat keinen Zugang zu `paper-api.alpaca.markets`. Die Fehlerpfade sind mit Fakes getestet; das echte Verhalten (insbesondere ob Options-Level im Account-Endpunkt erscheint) ist ausstehend und muss mit eigenem Paper-Key verifiziert werden.
