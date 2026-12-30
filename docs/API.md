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
| GET | `/api/v1/audit/events` | Audit-Events |
| GET | `/api/v1/kill-switch` | Kill-Switch-Status |
| POST | `/api/v1/kill-switch/activate` | globale Blockade aktivieren |
| POST | `/api/v1/kill-switch/reset` | manueller Reset mit Bestätigung |
| GET | `/` | Dashboard |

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

## Sicherheit

Die Alpha-API hat keine eingebaute Authentifizierung. Betrieb muss ein authentifizierendes Gateway, Netzwerkkontrollen, Rate Limits und Secrets-Management vorsehen. Es gibt keinen öffentlichen Live-Order-Endpunkt. Das Dashboard verwendet relative URLs und keine localhost-/127.0.0.1-Browser-Calls.
