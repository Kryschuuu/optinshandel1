# Adapter-Verträge

## Marktdaten

```python
class MarketDataAdapter(Protocol):
    def get_snapshot(self, symbol: str, as_of: datetime) -> MarketSnapshot | None: ...
```

Erweiterte Adapter können `get_regime`, `get_option_quotes` und `get_earnings_events` implementieren. Ein Adapter muss:

- nur Daten mit Zeitstempel `<= as_of` zurückgeben;
- fehlende Daten als `None`/leer melden, nicht erfinden;
- Punkt-in-Time- und Corporate-Action-Logik dokumentieren;
- Credentials aus einem Secret Manager lesen und nie in Logs/URLs schreiben.

FlashAlpha, ORATS, Polygon, ThetaData und CBOE sind Extensions. In Alpha wirft die Factory für einen nicht implementierten Namen `AdapterNotConfigured`. Es gibt keine erfundenen REST-/SDK-Aufrufe.

## Broker

```python
class BrokerAdapter(Protocol):
    paper_mode: bool
    def submit_order(self, intent, idempotency_key, timeout_seconds=5.0) -> BrokerOrderResult: ...
    def get_order(self, order_id: str) -> BrokerOrderResult: ...
    def cancel_order(self, order_id: str) -> BrokerOrderResult: ...
    def reprice_order(self, order_id: str, intent: TradeIntent) -> BrokerOrderResult: ...
```

Tradier, tastytrade, Interactive Brokers, TradeStation und Schwab können diesen Vertrag implementieren. `SandboxBrokerAdapter` ist immer `paper_mode=True` und kann keine Live-Orders senden.

### Execution-Sicherheit

- Nur Limit-Intents sind zulässig.
- Idempotency-Key verhindert doppelte Sandbox-Orders.
- Timeout löst einen Cancel-Versuch aus, wenn eine Order-ID vorhanden ist.
- RepriceRequired wird an den Adapter delegiert; es gibt keinen automatischen Market-Order-Fallback.
- `reconcile()` liest den Broker-State und auditiert den Abgleich.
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

`AuditLog` kann durch JSONL, SQLite, Memory oder einen Postgres-Adapter implementiert werden. LoggingAlertSink und WebhookAlertSink sind vorhanden; ZeroMQ/WebSocket sind Extensions. Alert-Fehler verändern nicht nachträglich einen Order-Result, werden aber als Fehler zurückgemeldet.
