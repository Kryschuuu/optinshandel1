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
| GET | `/api/v1/paper/session` | read-only Status der persistierten Paper-Session (Equity, P&L, Kosten-Flags, offene Position mit Mark, letzte Events/Trades, Equity-Kurve); verändert keinen State; `status=no_session` ohne State-Datei |
| GET | `/api/v1/audit/events` | Audit-Events |
| GET | `/api/v1/kill-switch` | Kill-Switch-Status |
| POST | `/api/v1/kill-switch/activate` | globale Blockade aktivieren |
| POST | `/api/v1/kill-switch/reset` | manueller Reset mit Bestätigung |
| GET | `/` | Dashboard (nur relative URLs; Kill-Switch-Buttons mit `MANUAL_RESET`) |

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

Ohne exakte Bestätigung liefert der Reset `409`. Aktivierung und Reset werden auditiert.

## Paper-Session-Status

`GET /api/v1/paper/session` liest `OPTINSHANDEL_PAPER_STATE_PATH` (Default `var/paper_state.json`), das `python -m app paper` schreibt. Antwort-Status:

- `ok` — Session vorhanden; Felder u. a. `equity`, `realized_pnl`, `unrealized_pnl`, `margin_used` (Alpha-Näherung), `fees_modeled`, `slippage_modeled`, `open_position` (Legs mit Mark), `events`, `trades`, `equity_curve`. Nicht-numerische Kosten-/Slippage-Werte in einem State-File degradieren definiert auf 0, statt einen Fehler zu werfen.
- `no_session` — keine State-Datei.
- `error` — State nicht lesbar oder unbekannte Version (`STATE_UNREADABLE:<Typ>`, `UNSUPPORTED_STATE_VERSION`); kein Traceback.

Der Endpunkt ist rein lesend und führt keine Orders aus.

## Sicherheit

**Alpha-Sicherheitshinweis (verbindlich):**

- Die Alpha-API hat **keine eingebaute Authentifizierung und keine Autorisierung**. Betrieb nur hinter einem authentifizierenden Gateway bzw. in einem abgeschotteten Netz mit Netzwerkkontrollen, Rate Limits und Secrets-Management. Nicht direkt ins Internet exponieren.
- Es gibt **keine öffentliche Live-Order-Funktion**. Orders entstehen nur über den konfigurierten Paper-Pfad (`EXECUTION_MODE=PAPER` mit Sandbox- oder Alpaca-Paper-Broker) oder über die Live-Gates, die unverändert bleiben (`live_approved`, `live_approval_reference`, deterministischer LiveValidation-Validator, Notional-Cap, Non-Paper-Broker).
- Der Kill-Switch-Button und die Endpunkte `kill-switch/activate` bzw. `reset` sind für Operatoren gedacht; ohne Gateway-Auth kann jeder Erreichbare den Kill-Switch betätigen. Der Reset verlangt die exakte Bestätigung `MANUAL_RESET` (sonst `409`). Alle Aktionen werden auditiert.
- Das Dashboard verwendet nur relative URLs, lädt keine externen Skripte und ruft keine `localhost`-/`127.0.0.1`-Adressen im Browser auf.
