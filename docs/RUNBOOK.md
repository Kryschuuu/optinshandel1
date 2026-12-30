# Betrieb-Runbook

## Setup

1. Python 3.11+ installieren und `.venv` erstellen.
2. `pip install -e '.[dev]'` ausführen.
3. `.env.example` nach `.env` kopieren; keine Secrets committen.
4. Default `OPTINSHANDEL_EXECUTION_MODE=SHADOW_PAPER` beibehalten.
5. `pytest`, `ruff check src tests` und `python -m app demo` ausführen.

## Täglicher Shadow-Betrieb

- Snapshots über einen geprüften MarketDataAdapter oder eine versionierte JSON-Datei laden.
- Backtest und Shadow mit denselben Snapshots und Kostenannahmen ausführen.
- Skip-/Risk-Block-Gründe, Missing Exit Quotes, Slippage und Tail Loss prüfen.
- Audit-Hash-Chain mit `audit.verify()` und `/health/ready` kontrollieren.
- Keine Promotion allein aufgrund eines positiven Backtests.

## Paper → Shadow → Tiny-Live

Die manuellen Kriterien stehen im README Abschnitt 8. Insbesondere sind Out-of-Sample-, Stress-, Broker-Margin-, Idempotency-, Timeout-/Reprice- und Reconciliation-Tests erforderlich. Tiny-Live benötigt separate Config-Freigabe und deterministischen Validierungs-Receipt. Kein automatisches Upgrade.

## Incident Response

Siehe [INCIDENT_RESPONSE.md](INCIDENT_RESPONSE.md). Kurzfassung: Kill-Switch aktivieren, Broker-State reconcilieren, Audit sichern, Ursache analysieren, Reset nur manuell nach Review.

## Backup und Recovery

- `var/audit/` regelmäßig sichern und Restore/Hash-Verifikation testen.
- Runtime-Reports nicht in Git committen.
- Bei Host-Kompromittierung ist die Hash-Chain allein nicht ausreichend; WORM/Backup und Zugangskontrollen sind erforderlich.
- Nach Recovery zuerst Shadow, dann Paper; Live erfordert neue Freigabe.
