# Adapter-Verträge

Stand `0.1.0-alpha.10`. Marktdaten: `massive`, `sugra`, `yahoo` (dazu `mock` und die Rotation `auto`). Broker: `sandbox`, `alpaca`. Alle anderen Namen sind reserviert und werfen einen actionable Fehler. Die Auswahl erfolgt explizit über Konfiguration, nie implizit.

## Übersicht

| Kategorie | Schalter | Implementierung | Keys (nur Umgebung) | Netzwerk in Tests |
|---|---|---|---|---|
| Marktdaten | `OPTINSHANDEL_DATA_ADAPTER` (`mock` Default) | `mock`, `massive` (früher Polygon.io; `polygon` als Legacy-Name), `sugra`, `yahoo`, `auto` | `MASSIVE_API_KEY` (Legacy: `POLYGON_API_KEY`), `SUGRA_API_KEY` | nein (Fixtures/Fakes) |
| Broker | `OPTINSHANDEL_BROKER_ADAPTER` (`sandbox`/`mock` Default) | `sandbox`, `alpaca` (Alpaca Paper) | `ALPACA_PAPER_API_KEY`, `ALPACA_PAPER_API_SECRET` | nein (Fake-Transport) |

Reservierte Namen (nicht implementiert): Marktdaten `flashalpha`, `orats`, `thetadata`, `cboe`; Broker `ibkr` (IBKR Paper DU, Follow-up), `tradier`, `tastytrade`, `tradestation`, `schwab`.

## Marktdaten

```python
class MarketDataAdapter(Protocol):
    def get_snapshot(self, symbol: str, as_of: datetime) -> MarketSnapshot | None: ...
```

Vertrag: nur Daten mit Zeitstempel `<= as_of`; fehlende Daten als `None`/leer, nie erfunden; Credentials nur aus der Umgebung.

### Massive (`massive`, früher Polygon.io)

Massive ist der neue Name von Polygon.io. Der Adapter spricht dieselbe REST-API über den Host `https://api.massive.com` (der alte Host `api.polygon.io` bleibt zulässig). Ein Aufruf liefert einen Snapshot aus drei Endpunkten, alle über den injizierbaren Transport:

| Zweck | Endpunkt (Doku-Stand 2026-12-30) | Plan-Produkt | Fehlt er |
|---|---|---|---|
| Options-Chain inkl. Quotes, Greeks, IV, Volume, OI | `GET /v3/snapshot/options/{underlying}` (Pagination über `next_url`, nur auf demselben Host) | Options | Lauf schlägt fehl (fail-closed) |
| Underlying-Kurs | `GET /v2/snapshot/locale/us/markets/stocks/tickers/{symbol}` | Stocks | Lauf schlägt fehl (fail-closed) |
| VIX-Regime (optional) | `GET /v3/snapshot/indices?ticker=I:VIX` | Indices | Regime `UNKNOWN`, Grund in `regime.metadata.vix_unavailable_reason` |

Alle Requests tragen den Key als Query-Parameter `apiKey` (nie in Logs, Fehlermeldungen oder Audit).

**Mapping.**
- Underlying: `ticker.lastTrade.p` (Preis) und `ticker.lastTrade.t` (Nanosekunden). Fallback für den Zeitstempel: `ticker.updated`. Fehlt der Last Trade (Snapshot nachts/am Wochenende geleert), bricht der Adapter mit `underlying_no_last_trade` ab; er rät keinen Kurs.
- VIX: `results[0].value` und `results[0].last_updated` (Nanosekunden). Trägt das Ergebnis ein `error` (z. B. `NOT_ENTITLED`), wird der Grund `vix_<CODE>` gesetzt.
- Options: OCC-Symbol aus `details.ticker` (ohne `O:`-Präfix) wird geparst; Expiration, Strike und Right müssen mit `details` übereinstimmen (sonst Kontrakt verworfen und gezählt). `bid`/`ask` aus `last_quote` (Strings → `Decimal`, `ask ≥ bid ≥ 0`), `delta` aus `greeks`, `iv` aus `implied_volatility`, `volume` aus `day`, `open_interest` aus der obersten Ebene, `underlying_price` aus `underlying_asset` (nur wenn nicht neuer als `as_of`), sonst Underlying-Kurs. Felder, die Massive nicht liefert, bleiben `None`.

**Fehler (fail-closed, secret-frei).** Jeder HTTP-Fehler wird zu `MassiveDataError` mit Endpunkt, HTTP-Status und, falls vorhanden, dem maschinellen Status-Token der Antwort (z. B. `NOT_AUTHORIZED`). Freitext aus der Vendor-Antwort wird nicht übernommen. Der `reason`-Code hat die Form `MASSIVE_HTTP_<status>[_<TOKEN>]`.

| HTTP | Bedeutung | Abhilfe |
|---|---|---|
| 401 | Key abgelehnt | `MASSIVE_API_KEY` in `.env` prüfen (kein Leerzeichen, richtiger Key) |
| 403 | Plan enthält den Endpunkt nicht | Plan im Massive-Dashboard für Stocks/Indices/Options prüfen; `python -m app doctor` zeigt je Endpunkt |
| 404 | Ticker unbekannt | `None` (kein Snapshot), kein Fehler |
| 429 / 5xx | Rate-Limit oder Serverfehler | Retries mit Backoff; danach Fehler |

**Diagnose.** `python -m app doctor --symbol SPY` ruft die drei Endpunkte je einmal (GET, read-only) auf und meldet pro Endpunkt `OK` oder den Fehlergrund. Das ist der schnellste Weg, um zu sehen, welcher Plan-Baustein fehlt.

**Point-in-time.**
- Quotes, Underlying und VIX mit Zeitstempel nach `as_of` werden nicht ausgeliefert. Quotes werden übersprungen und gezählt (`adapter.last_diagnostics["skipped_quote_reasons"]`); der Snapshot wird `INCOMPLETE`.
- Die Live-REST-Snapshots zeigen nur den aktuellen Stand. Liegt der Underlying-Zeitstempel nach einem historischen `as_of`, liefert der Adapter `None`; nichts wird zurückdatiert.
- Jeder Snapshot läuft zusätzlich durch `PointInTimeCache` (zweite Lookahead-Sperre).
- Keine Chain ohne gültige Quotes → `MassiveDataError` mit den häufigsten Überspring-Gründen.
- Je nach Massive-Plan können Daten verzögert sein (`timeframe: DELAYED`). Der Adapter wertet dieses Feld noch nicht aus; das Plan-Level gehört daher in den Betriebsprozess.

**Regime-Grenzen.** Massive liefert **kein** `iv_20d_hv_ratio`, **keinen** `tail_risk_score` und **keinen** Vorwärts-Earnings-Kalender. Diese Felder bleiben `None`; das Regime ist `DataQuality.INCOMPLETE`. Die eingebauten Strategien (`playbook3535`, `amp122`) und das Risk-Gate handeln damit fail-closed und melden `MISSING_OR_INCOMPLETE_REGIME`. Ein Live-Lauf mit Massive allein erzeugt deshalb **keine Orders**. Der Befehl `bot` (und `radar`) ergänzt sie: Delta per Black-Scholes, IV/HV aus ATM-IV und Yahoo-Tagesschlusskursen, Tail-Risk aus `OPTINSHANDEL_PAPER_TAIL_RISK_SCORE` (`data_layer/enrich.py`). `paper` tut das nicht.

**Transport.** Timeout `OPTINSHANDEL_VENDOR_TIMEOUT_SECONDS` (Default 5), Retries `OPTINSHANDEL_VENDOR_MAX_RETRIES` (Default 3) mit exponentiellem Backoff auf 429/5xx und Transportfehler; sonstige 4xx sofort Fehler. Cross-Host-Redirects werden verweigert.

**Konfiguration.** `MASSIVE_API_KEY` (oder `OPTINSHANDEL_MASSIVE_API_KEY`), Basis-URL `OPTINSHANDEL_MASSIVE_BASE_URL` (Default `https://api.massive.com`). Der Key wird aus `.env` im Repo-Root oder aus der Umgebung gelesen, auch wenn der Befehl aus einem Unterordner läuft.

**Legacy-Namen (Polygon.io).** Diese Namen funktionieren weiter: `POLYGON_API_KEY`, `OPTINSHANDEL_POLYGON_API_KEY`, `OPTINSHANDEL_POLYGON_BASE_URL`, `--feed polygon`, `OPTINSHANDEL_DATA_ADAPTER=polygon`, sowie der Import `app.data_layer.polygon` (Alias-Modul). Neuer Code nutzt `massive`.

**Fixtures und Tests.** `tests/fixtures/massive_*.json` bilden die oben genannten Antwortformate ab (aus der Massive-Dokumentation, keine Live-Aufnahmen; keine echten Daten). Tests laufen ohne Netzwerk. Live-Smoke: `make smoke-massive` (read-only, opt-in, ohne Key übersprungen).

### Rotation: `auto` (massive → sugra → yahoo)

`--feed auto` (oder `OPTINSHANDEL_DATA_ADAPTER=auto`) probiert die Quellen in der Reihenfolge
`OPTINSHANDEL_DATA_PROVIDER_ORDER` (Standard `massive,sugra,yahoo`). Die erste Quelle, die einen
Snapshot liefert, gewinnt.

| Regel | Verhalten |
|---|---|
| Eine Quelle pro Snapshot | Underlying, Optionen und VIX stammen immer aus **einer** Quelle; es wird nie gemischt. |
| Rotation bei Quellproblemen | 401/403/429, 5xx, Transportfehler, Schemaabweichung, leere Kette, alle anderen Ausnahmen außer `ValueError`. |
| Keine Rotation bei `None` | Eine Quelle ohne Daten beendet die Anfrage. Sonst könnte eine neuere Quelle eine Point-in-time-Reihenfolge brechen. |
| Keine Rotation bei `ValueError` | Eingabefehler (ungültiges Symbol, naives `as_of`) wären überall gleich falsch. |
| Cooldown | Eine gescheiterte Quelle wird `OPTINSHANDEL_PROVIDER_COOLDOWN_SECONDS` (Standard 300) übersprungen. |
| Ohne Key übersprungen | Quelle ohne Key wird nie mit einem geratenen Credential aufgerufen. |
| Sichtbar | `paper` schreibt `data source: <quelle> [...]` auf stderr; der Grund jeder übersprungenen Quelle steht darin. |

Wenn keine Quelle liefert, endet der Lauf mit einer Zeile (`Keine Datenquelle konnte SYMBOL liefern (massive=...; sugra=...)`).

### Sugra (`sugra`, Fallback)

- Basis `https://sugra.ai`, Header `x-api-key`, Antwort `{"data": ..., "meta": ...}`.
- Schlüssel: `SUGRA_API_KEY`. Kostenloser Key mit 50 Anfragen pro Tag unter app.sugra.ai.
- **Pfade laut Herstellerdoku:** `/api/v2/quotes/{symbol}/price` (`regularMarketPrice`), `/api/v2/quotes/{symbol}/options` (Verfallstage), `/api/v2/quotes/{symbol}/options/{date}` (Kette ohne Delta). Je Snapshot höchstens die 4 nächsten Verfälle.
- **VIX:** zuerst Kurs von `^VIX`, sonst `/api/v1/cboe/volatility`. Beides ist für den VIX **nicht dokumentiert**; klappt keins, bleibt der VIX leer und `doctor` nennt die gelieferten Feldnamen.
- Historische `as_of` werden abgelehnt (`sugra_live_only`), als veraltet markierte Antworten (`meta.stale`) ebenfalls (`sugra_stale`). HTTP 429 (Tageskontingent) wird nicht wiederholt.
- **Noch nicht gegen eine Live-Antwort verifiziert.** Nachweis mit `python -m app doctor`.

### Yahoo Finance (`yahoo`, letzte Stufe)

- Ohne Key. Benötigt das optionale Paket: `pip install -e .[yahoo]` (`yfinance`).
- Nur live: historische `as_of`-Anfragen werden mit `yahoo_live_only` abgelehnt, nicht zurückdatiert.
- Meist 15–20 Minuten verzögert, ohne Greeks (`delta` bleibt leer). Inoffizielle Schnittstelle ohne SLA.
- Liefert höchstens die `expirations_limit` nächsten Verfallstage (Standard 4), um die Anfragenzahl zu begrenzen.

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
- Reprice (`PATCH /v2/orders/{id}`): Alpaca liefert die **Ersatzorder mit neuer ID**; diese ID ist danach die arbeitende Order. Abgelehnte Replace → `BrokerRepriceRequired`; die Session verfolgt die alte Order weiter, bis der Broker sie als geschlossen meldet. Nie eine Market-Order.
- Reconcile: `get_order` über Order-ID oder Client-ID; Status-Mapping `new/accepted/pending_*` → SUBMITTED, `partially_filled`, `filled`, `canceled`, `rejected`, `expired`; der alte Auftrag nach Replace (`replaced`) wird über `replaced_by` bis zur aktiven Ersatzorder verfolgt.
- Angenommene, noch nicht ausgeführte Entry-Orders merkt sich die `PaperSession` (auch im State-File) und sendet keine zweite.
- Grenze: Alpaca erlaubt höchstens 4 Legs. `amp122` baut 5 Legs und wird deshalb vom Alpaca-Adapter immer abgelehnt.
- Fills werden nur mit bekanntem Intent gemappt; ohne Intent (fremder Prozess) wird der Status ohne erfundene Preise gemeldet (`FILL_MAPPING_REQUIRES_INTENT`).

Tests: `tests/test_alpaca_paper.py` (Fake-Transport + recorded Fixtures `tests/fixtures/alpaca_order_*.json`): Guards, Idempotency, Timeout, mleg-Payload, Reconcile, Reprice (akzeptiert/abgelehnt), Cancel-Idempotenz.

Live-Smoke: `make smoke-alpaca-paper` ist read-only (Lookup einer nie eingereichten Client-ID → `None` beweist die Authentifizierung), platziert keine Order und wird ohne Keys übersprungen.

### Ausgewählter Adapter in Anwendungen

- `python -m app paper --broker sandbox|alpaca` (Default `sandbox`).
- `create_app` verwendet `OPTINSHANDEL_BROKER_ADAPTER`; `alpaca` ohne Keys lässt den App-Start scheitern (fail-closed, `BrokerNotConfigured`).
- `create_market_data_adapter(name)` für Marktdaten; ohne Key liefert `massive` einen `UnconfiguredMarketDataAdapter`, der bei Nutzung mit Hinweis auf `MASSIVE_API_KEY` scheitert.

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

## Alpaca Paper: Diagnose und Fehlercodes

Ablauf eines Laufs mit `--broker alpaca --data <echte Snapshots>`:

1. **Argument-Prüfung (lokal, kein Netzwerk):** Demo-Daten und fehlendes `--data`/`--feed massive` werden mit Exit 1 abgelehnt.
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
