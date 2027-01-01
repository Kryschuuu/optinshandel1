# API

Start: `python -m app serve` oder `uvicorn app.api.main:app --host 0.0.0.0 --port 8000`.

## Endpunkte

| Methode | Pfad | Zweck |
|---|---|---|
| GET | `/health` | Version, Modus, Audit-/Kill-Switch-Status |
| GET | `/health/ready` | Readiness; 503 bei ungültigem Audit oder aktivem Kill-Switch |
| GET | `/metrics` | Prometheus-Textmetriken |
| POST | `/api/v1/regime/classify` | deterministische Regime-Klassifikation |
| POST | `/api/v1/risk/evaluate` | RiskDecision, keine Order |
| POST | `/api/v1/execution/shadow` | erzwingt Shadow-Report |
| POST | `/api/v1/execution/paper` | Paper-Report über Sandbox-Broker; nur mit `EXECUTION_MODE=PAPER` ausführbar, sonst `REJECTED`/`MODE_NOT_ENABLED_IN_CONFIG` |
| GET | `/api/v1/paper/session` | read-only Status der persistierten Paper-Session (Equity, P&L, Peak/Drawdown, Kosten-/Slippage-Summen, Kosten-Flags, offene Position mit Mark, letzte Events/Trades, Equity-Kurve); verändert keinen State; `status=no_session` ohne State-Datei |
| GET | `/api/v1/radar` | letzter Radar-Lauf (`var/radar.json`) |
| GET | `/journal` | Trading-Journal als HTML; `?refresh=N` lädt alle N Sekunden neu (mindestens 5) |
| GET | `/journal.csv` | Handelsbuch als CSV (Semikolon) |
| GET | `/api/v1/audit/events` | Audit-Events des Server-Logs |
| GET | `/api/v1/kill-switch` | Kill-Switch-Status |
| POST | `/api/v1/kill-switch/activate` | globale Blockade aktivieren |
| POST | `/api/v1/kill-switch/reset` | manueller Reset mit Bestätigung |
| GET | `/` | Redesigntes Paper-Dashboard (Sidebar-Navigation, KPIs, interaktive Equity-Kurve, Positionen/Trades, Event-Filter, Audit/Health; Kill-Switch-Dialog mit `MANUAL_RESET`; nur relative URLs) |

## Risk-/Shadow-Request

Der Body enthält `intent` und `context` als JSON. Pydantic validiert die Schemas; Dezimalwerte und ISO-Datetimes werden serialisiert.

```json
{
  "intent": { "...": "TradeIntent" },
  "context": { "...": "RiskContext" }
}
```

Eine Risk-Blockade ist eine normale API-Antwort mit `decision=BLOCK`, nicht ein stiller Order-Versuch. Der Shadow-Endpunkt akzeptiert auch bei Live-konfiguriertem Server nur Shadow. Der Paper-Endpunkt nutzt den Sandbox-Broker (In-Memory, Fills zum Limit-Preis) und ist fail-closed: Ohne `EXECUTION_MODE=PAPER` in der Server-Konfiguration antwortet er mit einem `REJECTED`-Report (`MODE_NOT_ENABLED_IN_CONFIG`), statt still im Shadow-Modus zu fahren. Jeder Paper-Versuch wird als `optinshandel_paper_reports_total` gezählt.

## Kill-Switch

Aktivierung:

```json
{"reason":"incident", "actor":"operator"}
```

Reset:

```json
{"reason":"review complete", "actor":"operator", "confirmation":"MANUAL_RESET"}
```

Ohne exakte Bestätigung liefert der Reset `409`. Aktivierung und Reset werden auditiert. Der Zustand wird über `var/kill_switch.json` mit Bot, Radar und Monitor geteilt; ein dort aufgehobener Schalter gilt beim nächsten Status-Abruf auch in der API.

`/journal` und `/journal.csv` lesen nur und verändern nichts.

## Paper-Session-Status

`GET /api/v1/paper/session` liest `OPTINSHANDEL_PAPER_STATE_PATH` (Default `var/paper_state.json`), das `bot`, `radar` und `paper` schreiben. Antwort-Status:

- `ok` — Session vorhanden; Felder u. a. `equity`, `initial_equity`, `risk_budget`, `realized_pnl`, `unrealized_pnl`, `cash`, `peak_equity`, `max_drawdown_pct` (Maximum aus der Equity-Kurve), `total_fees`, `total_slippage`, `margin_used` (Alpha-Näherung), `fees_modeled`, `slippage_modeled`, `trade_count`, `open_position` (Legs mit Mark), `events`, `trades`, `equity_curve`. Nicht-numerische Kosten-/Slippage-Werte in einem State-File degradieren definiert auf 0, statt einen Fehler zu werfen.
- `no_session` — keine State-Datei.
- `error` — State nicht lesbar oder unbekannte Version (`STATE_UNREADABLE:<Typ>`, `UNSUPPORTED_STATE_VERSION`); kein Traceback.

Der Endpunkt ist rein lesend und führt keine Orders aus.

## Dashboard

`GET /` liefert eine einzelne HTML-Datei mit Inline-CSS und Inline-JS (keine externen Skripte, Stylesheets oder Fonts; keine `localhost`-/`127.0.0.1`-URLs). Das Layout besteht aus:

- **Sidebar** mit Bereichsnavigation (Übersicht, Equity-Verlauf, Offene Positionen, Geschlossene Trades, Decisions/Events, Audit & System) und permanent erreichbarem Kill-Switch-Panel.
- **Topbar** mit Verbindungsstatus, letzter Aktualisierung, abschaltbarem Auto-Refresh (5/15/30 s) und manuellem Reload.
- **Übersicht** mit sechs KPI-Karten; **Equity-Verlauf** als SVG-Flächen-/Liniendiagramm mit Hover-Tooltip (Equity, Zeitstempel, Drawdown).
- **Tabellen** für offene Positionen (Mark-to-Market, Entry-CF, Unrealized P&L, Mark-Status) und geschlossene Trades (Entry-/Exit-CF, Realisiert P&L, Fees, Slippage).
- **Event-Feed** mit Volltextsuche und Status-Filter; **Audit & System** mit Audit-Kettenstatus, Hash-Präfix, Kostenmodell-Flags und Health-Werten.

Der Kill-Switch nutzt einen modalen Dialog statt `window.prompt`: Aktivierung erfordert einen Grund, der Reset exakt `MANUAL_RESET`. Fehler beim Laden oder ein unlesbarer Session-State werden als Banner angezeigt; Aktionen melden Toast-Nachrichten. Alle dynamischen Werte werden per `textContent` gesetzt (kein `innerHTML`). Die API-Endpunkte und ihre Sicherheitsgrenzen bleiben unverändert.

## Sicherheit

**Alpha-Sicherheitshinweis (verbindlich):**

- Die Alpha-API hat **keine eingebaute Authentifizierung und keine Autorisierung**. Betrieb nur hinter einem authentifizierenden Gateway bzw. in einem abgeschotteten Netz mit Netzwerkkontrollen, Rate Limits und Secrets-Management. Nicht direkt ins Internet exponieren.
- Es gibt **keine öffentliche Live-Order-Funktion**. Orders entstehen nur über den konfigurierten Paper-Pfad (`EXECUTION_MODE=PAPER` mit Sandbox- oder Alpaca-Paper-Broker) oder über die Live-Gates, die unverändert bleiben (`live_approved`, `live_approval_reference`, deterministischer LiveValidation-Validator, Notional-Cap, Non-Paper-Broker).
- Der Kill-Switch-Button und die Endpunkte `kill-switch/activate` bzw. `reset` sind für Operatoren gedacht; ohne Gateway-Auth kann jeder Erreichbare den Kill-Switch betätigen. Der Reset verlangt die exakte Bestätigung `MANUAL_RESET` (sonst `409`). Alle Aktionen werden auditiert.
- Das Dashboard verwendet nur relative URLs, lädt keine externen Skripte und ruft keine `localhost`-/`127.0.0.1`-Adressen im Browser auf.
