# Incident Response und Kill-Switch

## Auslöser

- Risk-Gate-Fehler oder unerwartetes `BLOCK`;
- Daily-Loss-/Max-Drawdown-Kill-Switch;
- Datenfrische-, Quote-, Earnings- oder Reconciliation-Probleme;
- doppelter/unklarer Broker-State, Timeout oder Reprice-Fehler;
- Audit-Unverfügbarkeit oder Hash-Chain-Verletzung;
- verdacht auf Agenten-Loop, Martingale oder Revenge-Roll.

## Sofortmaßnahmen

1. **Globalen Kill-Switch aktivieren** (Dashboard-Knopf, im Monitor `tui --live` zweimal `k`, oder per API). Offene Positionen werden dadurch nicht geschlossen:

   ```bash
   curl -X POST https://<api-host>/api/v1/kill-switch/activate \
     -H 'Content-Type: application/json' \
     -d '{"reason":"incident description","actor":"operator"}'
   ```

   Alternativ kann ein Operator den Account-State mit `daily_loss_lockout=true` setzen. Der globale Kill-Switch blockiert alle neuen Intents unabhängig vom Strategy-Typ.

2. **Readiness und Status prüfen:** `/health/ready` muss nicht bereit sein; `/api/v1/kill-switch` muss `active=true` zeigen.
3. **Keine neuen Orders:** Shadow darf zur Diagnose weiterlaufen, aber kein Paper-/Live-Submit durchführen.
4. **Broker-State reconcilieren:** offene Orders, fills, GTC-Exits und Idempotency-Keys mit `ExecutionEngine.reconcile()` vergleichen. Bei unsicherem State keine neue Order mit gleichem Key senden.
5. **Audit sichern:** `var/audit/`, `var/paper_state*`, Journal (`make journal`) und JSONL/SQLite kopieren, Hash-Chain verifizieren und Vorfall/Zeitstempel/Operator dokumentieren. Bei Audit-Ausfall keine Autorisierung für neue Orders.
6. **Betroffene Stellen benachrichtigen:** Alpha hat kein automatisches Alerting; informiere Operator manuell und dokumentiere die Meldung im Incident-Log.

## Analyse und Reset

- Ursache, betroffene Intents, Fills, Slippage und Datenstände rekonstruieren.
- Risk-Tests und Adapter-Tests ergänzen; keine Limits nachträglich zur Schönfärberei lockern.
- Reset nur nach manueller Review mit `confirmation="MANUAL_RESET"`:

  ```bash
  curl -X POST https://<api-host>/api/v1/kill-switch/reset \
    -H 'Content-Type: application/json' \
    -d '{"reason":"review complete","actor":"operator","confirmation":"MANUAL_RESET"}'
  ```

- Nach Reset wieder mit Shadow beginnen. Tiny-Live/Live benötigt eine neue dokumentierte Freigabe.

## Eskalation

Bei möglichem Broker-Finanzverlust, kompromittierten Credentials oder nicht rekonzillierbarem Order-State sofort Broker/Support und verantwortlichen Operator kontaktieren. Credentials nicht in Tickets, Logs oder Chat schreiben.
