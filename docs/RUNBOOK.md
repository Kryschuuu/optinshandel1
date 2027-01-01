# Betrieb-Runbook

## Setup

1. Python 3.11+ installieren und `.venv` erstellen.
2. `pip install -e '.[dev,yahoo,tui]'` ausführen (oder `make install`).
3. `.env.example` nach `.env` kopieren; keine Secrets committen.
4. Default `OPTINSHANDEL_EXECUTION_MODE=SHADOW_PAPER` beibehalten.
5. `pytest`, `ruff check src tests` und `python -m app demo` ausführen.

## Täglicher Paper-Betrieb (Bot oder Radar)

1. Vor US-Handelsbeginn: Tail-Risk-Score prüfen, `make doctor`.
2. Genau **einen** Prozess starten: `make bot` oder `make radar`.
3. Beobachten: `make serve` oder `make tui-live`.
4. Nach Handelsschluss: `make journal NOTE="…"`, Prozess mit `Ctrl+C` beenden.
5. Wöchentlich: Journal auswerten, `var/` sichern.

Neustart nach Absturz: denselben Befehl ohne `-fresh` starten. Anleitung: [ANLEITUNG.md](ANLEITUNG.md).

## Täglicher Shadow-Betrieb

- Snapshots über einen geprüften MarketDataAdapter oder eine versionierte JSON-Datei laden.
- Backtest und Shadow mit denselben Snapshots und Kostenannahmen ausführen.
- Skip-/Risk-Block-Gründe, Missing Exit Quotes, Slippage und Tail Loss prüfen.
- Audit-Hash-Chain mit `audit.verify()` und `/health/ready` kontrollieren.
- Keine Promotion allein aufgrund eines positiven Backtests.

## Paper mit echten Daten/Orders (opt-in)

Empfohlener Ablauf mit Rotation: `make doctor` (zeigt je Quelle, was geht), dann `python -m app paper --feed auto --symbol SPY --fresh`. Die stderr-Zeile `data source:` zeigt, welche Quelle geliefert hat. Der Ausfall einer einzelnen Quelle wird in dieser Zeile sichtbar und bricht den Lauf nicht ab. Der Lauf endet nur, wenn **alle** konfigurierten Quellen ausfallen.

1. Keys ausschließlich in der Umgebung/Secret-Manager oder einer nicht versionierten `.env` setzen: `MASSIVE_API_KEY` (früher `POLYGON_API_KEY`, wird weiter gelesen), `ALPACA_PAPER_API_KEY` (PK-Prefix), `ALPACA_PAPER_API_SECRET`. Nie in `.env`-Commits, Logs oder Chat.
2. Read-only Preflight: `make doctor` (je Massive-Endpunkt OK/Fehler, Alpaca-Konto). Smoke: `make smoke-massive` und `make smoke-alpaca-paper` (benötigen `OPTINSHANDEL_LIVE_SMOKE=1`; ohne Keys werden sie übersprungen).
3. Paper-Session: `python -m app paper --feed massive --symbol SPY --broker alpaca --fresh --state var/paper_state.json --audit var/audit/paper.sqlite3 --fee-per-leg 1 --slippage-bps 100` (ausführliche Schritt-für-Schritt-Anleitung: [ANLEITUNG.md](ANLEITUNG.md)). Ohne Keys bricht der Lauf mit einer einzeiligen Fehlermeldung (Exit 1) ab.
4. Dashboard `/` beobachten (Auto-Refresh 5/15/30 s, KPIs, Equity-Kurve, Positionen/Trades, filterbare Events, Audit-Kettenstatus); bei Auffälligkeiten Kill-Switch über das Sidebar-Panel aktivieren (Grund erforderlich). Reset nur im Review mit exakt `MANUAL_RESET`. Alternativ `GET /api/v1/paper/session` für den reinen Read-Only-State.

**Status der Live-Verifikation:** In der Entwicklungsumgebung sind keine Vendor-Keys vorhanden und kein Netzwerkzugang zu Massive/Alpaca. Die Live-Smoke-Läufe gegen Massive und Alpaca Paper sind daher **ausstehend** und müssen vom Betreiber mit eigenen Paper-Keys ausgeführt und dokumentiert werden.

## Paper → Shadow → Tiny-Live

Eine Promotion ist manuell: (1) Daten abgeglichen und ohne Lookahead, (2) Out-of-Sample, Stresstests, Kosten-Analyse, (3) Shadow über mehrere Regime mit verifizierter Audit-Kette, (4) alle Tests grün, (5) Validierung eines Non-Paper-Brokers, (6) `TINY_LIVE`/`LIVE` mit `live_approved=true`, Freigabe-Referenz, deterministischem `LiveValidation` und Notional-Cap. Ein Agent kann die Freigabe nicht erteilen. Insbesondere sind Out-of-Sample-, Stress-, Broker-Margin-, Idempotency-, Timeout-/Reprice- und Reconciliation-Tests erforderlich. Tiny-Live benötigt separate Config-Freigabe und deterministischen Validierungs-Receipt. Kein automatisches Upgrade.

## Incident Response

Siehe [INCIDENT_RESPONSE.md](INCIDENT_RESPONSE.md). Kurzfassung: Kill-Switch aktivieren, Broker-State reconcilieren, Audit sichern, Ursache analysieren, Reset nur manuell nach Review.

## Backup und Recovery

- `var/audit/` regelmäßig sichern und Restore/Hash-Verifikation testen.
- Runtime-Reports nicht in Git committen.
- Bei Host-Kompromittierung ist die Hash-Chain allein nicht ausreichend; WORM/Backup und Zugangskontrollen sind erforderlich.
- Nach Recovery zuerst Shadow, dann Paper; Live erfordert neue Freigabe.
