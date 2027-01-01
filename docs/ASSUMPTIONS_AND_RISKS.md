# Annahmen und Risiken

## Daten und Research

- Demo-Snapshots sind synthetisch. Keine reale Marktperformance wird behauptet.
- IV/HV, GEX/DEX/VEX, VIX-State und Earnings müssen von einem geprüften Adapter stammen.
- Point-in-Time-Cache verhindert future Quotes, ersetzt aber keine vollständige Corporate-Action-/Adjusted-Price-Logik.
- Anti-Overfitting-Guardrails reduzieren, beseitigen aber keine Overfitting-, Data-Mining- oder Regime-Wechselrisiken.

## Strategien

- AMP 1-2-2 und 35-35-35 sind Referenzlogik, keine live-zertifizierten Strategien.
- AMP Risk-Budget-Cap ist keine echte Margin-/Worst-Case-Berechnung.
- Short-Put-Verlust schätzt Underlying=0 minus Credit; Fees, Assignment, Pin Risk und Broker-Spezifikationen fehlen.
- Delta-/IV-Werte können sich ändern; statische Intent-Erzeugung ist kein dynamisches Management.
- GTC-Exit benötigt externe Referenzpreise und ist kein autonomer Preisüberwachungsdienst.

## Backtest

- Campaign-Level statt vollständigem Portfolio-/Margin-Accounting.
- Slippage/Fees sind explizite Annahmen, keine Garantie für reale fills.
- Fehlende finale Exit-Quotes werden mit Entry-Preisen geflaggt.
- Crash-/Spike-Stresstests sind Outcome-Schocks, keine Regime-Simulation.
- Kleine Stichproben machen Tail-/Expectancy-Schätzungen unsicher.

## Execution und Sicherheit

- Default ist Shadow. Live ist nicht mit dieser Alpha freigegeben.
- Implementiert sind der Sandbox-Broker und ein Alpaca-**Paper**-Adapter. Es gibt keinen Live-Broker.
- API-Authentifizierung muss extern bereitgestellt werden; kein öffentlicher Live-Endpunkt.
- JSONL/SQLite Hash-Chain ist nicht WORM. Host, Secrets, Backup und Zugriffskontrollen sind kritisch.
- Timeout/Reprice/Reconciliation müssen mit jedem echten Broker Adapter getestet werden.
- Es gibt keine garantierte Rendite, kein risikofreies Trading und keine Anlageberatung.

## Paper-Bot, Radar und Journal

- Delta und IV/HV sind Näherungen; Yahoo ist inoffiziell und verzögert.
- Der Tail-Risk-Score ist eine Einschätzung des Betreibers, keine Messung.
- Fills zum Limit, keine Gebühren und keine Slippage beim Bot: Ergebnisse sind optimistisch.
- Kein Stop-Loss, kein Assignment; Überwachung nur, solange der Prozess läuft.
- Radar-Signale beschreiben vergangene Kurse.
- Journal-Kennzahlen sind bei weniger als 30 Trades nicht aussagekräftig.

## Betrieb

- Postgres-Audit, optionale Alerting-Extensions (z. B. Webhook/ZeroMQ) und vendorspezifische Adapter sind Extensions.
- Kill-Switch.Reset ist manuell und erfordert Review; er ist kein Self-Healing.
- Vor produktivem Einsatz sind Threat Model, Penetration Tests, Broker-Reconciliation und ein dokumentierter Notfallprozess erforderlich.
