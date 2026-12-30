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

## Paper mit echten Daten/Orders (opt-in)

1. Keys ausschließlich in der Umgebung/Secret-Manager setzen: `POLYGON_API_KEY`, `ALPACA_PAPER_API_KEY` (PK-Prefix), `ALPACA_PAPER_API_SECRET`. Nie in `.env`-Commits, Logs oder Chat.
2. Read-only Smoke: `make smoke-polygon` und `make smoke-alpaca-paper` (benötigen `OPTINSHANDEL_LIVE_SMOKE=1`; ohne Keys werden sie übersprungen).
3. Paper-Session: `python -m app paper --feed polygon --symbol SPY --broker alpaca --state var/paper_state.json --audit var/audit/paper.sqlite3 --fee-per-leg 1 --slippage-bps 100`. Ohne Keys bricht der Lauf mit einer einzeiligen Fehlermeldung (Exit 1) ab.
4. Dashboard `/` beobachten (Auto-Refresh 5/15/30 s, KPIs, Equity-Kurve, Positionen/Trades, filterbare Events, Audit-Kettenstatus); bei Auffälligkeiten Kill-Switch über das Sidebar-Panel aktivieren (Grund erforderlich). Reset nur im Review mit exakt `MANUAL_RESET`. Alternativ `GET /api/v1/paper/session` für den reinen Read-Only-State.

**Status der Live-Verifikation:** In der Entwicklungsumgebung sind keine Vendor-Keys vorhanden. Die Live-Smoke-Läufe gegen Polygon und Alpaca Paper sind daher **ausstehend** und müssen vom Betreiber mit eigenen Paper-Keys ausgeführt und dokumentiert werden.

## Paper → Shadow → Tiny-Live

Die manuellen Kriterien stehen im README Abschnitt 9. Insbesondere sind Out-of-Sample-, Stress-, Broker-Margin-, Idempotency-, Timeout-/Reprice- und Reconciliation-Tests erforderlich. Tiny-Live benötigt separate Config-Freigabe und deterministischen Validierungs-Receipt. Kein automatisches Upgrade.

## Incident Response

Siehe [INCIDENT_RESPONSE.md](INCIDENT_RESPONSE.md). Kurzfassung: Kill-Switch aktivieren, Broker-State reconcilieren, Audit sichern, Ursache analysieren, Reset nur manuell nach Review.

## Backup und Recovery

- `var/audit/` regelmäßig sichern und Restore/Hash-Verifikation testen.
- Runtime-Reports nicht in Git committen.
- Bei Host-Kompromittierung ist die Hash-Chain allein nicht ausreichend; WORM/Backup und Zugangskontrollen sind erforderlich.
- Nach Recovery zuerst Shadow, dann Paper; Live erfordert neue Freigabe.
