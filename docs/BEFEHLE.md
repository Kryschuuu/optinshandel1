# Befehlsübersicht

Alle Befehle im Projektordner ausführen. Zwei Schreibweisen:

- `make <ziel>` (Linux, macOS, WSL)
- `python -m app <befehl>` (überall; vorher virtuelle Umgebung aktivieren: `. .venv/bin/activate`, unter Windows `.venv\Scripts\activate`)

`make help` zeigt die Kurzfassung. `python -m app <befehl> --help` zeigt alle Optionen.

## Die wichtigsten zehn

| Ziel | Befehl |
|---|---|
| Installieren | `make install` |
| Verbindungen prüfen | `make doctor` |
| Bot neu starten (neues Konto) | `make bot-fresh` |
| Bot fortsetzen | `make bot` |
| Märkte beobachten, ohne Handel | `make radar-watch` |
| Märkte beobachten und handeln | `make radar` |
| Dashboard | `make serve` → http://localhost:8000 |
| Terminal-Monitor | `make tui-live` |
| Journal | `make journal` |
| Beenden | `Ctrl+C` im jeweiligen Terminal |

`bot` und `radar` nutzen **dasselbe Konto**. Immer nur einen davon starten.

## Einrichten und prüfen

| make | direkt | Wirkung |
|---|---|---|
| `install` | `python3 -m venv .venv && .venv/bin/pip install -e '.[dev,yahoo]'` | Umgebung anlegen |
| – | `pip install -e '.[tui]'` | Zusatzpaket für die Terminal-Oberfläche |
| `test` | `python -m pytest` | Tests (ohne Netz und Schlüssel) |
| `lint` | `python -m ruff check src tests` | Codeprüfung |
| `doctor` | `python -m app doctor [--symbol SPY]` | Schlüssel und Datenquellen nur lesend prüfen |
| `smoke-massive` | – | Live-Lesetest Massive (`OPTINSHANDEL_LIVE_SMOKE=1`) |
| `smoke-alpaca-paper` | – | Live-Lesetest Alpaca Paper (`OPTINSHANDEL_LIVE_SMOKE=1`) |

## Handeln (Paper)

| make | direkt | Wirkung |
|---|---|---|
| `bot` | `python -m app bot` | Alle 15 Minuten entscheiden |
| `bot-fresh` | `python -m app bot --fresh` | Wie oben, gespeichertes Konto wird verworfen |
| `radar` | `python -m app radar` | Viele Märkte, bester ETF-Spread |
| `radar-fresh` | `python -m app radar --fresh` | Mit neuem Konto |
| `radar-watch` | `python -m app radar --watch-only` | Nur beobachten |

Optionen von `bot` und `radar`:

| Option | Bedeutung |
|---|---|
| `--once` | Ein Durchlauf, dann Ende |
| `--interval 900` | Sekunden zwischen Durchläufen (mindestens 60) |
| `--fresh` | Neu beginnen |
| `--symbol QQQ` | Basiswert (`bot`) |
| `--strategy putspread` | `putspread`, `playbook3535` oder `amp122` |
| `--initial-equity 10000` | Startkapital |
| `--risk-budget 500` | Höchster Verlust je Trade |
| `--base-quantity 1` | Gewünschte Kontraktzahl |
| `--broker alpaca` | Orders an das Alpaca-Paper-Konto |
| `--state`, `--audit` | Andere Speicherpfade |

## Ansehen und auswerten

| make | direkt | Wirkung |
|---|---|---|
| `serve` | `python -m app serve` | Dashboard und API |
| `tui-live` | `python -m app tui --live` | Laufenden Bot im Terminal verfolgen |
| `journal` | `python -m app journal --csv` | Bericht (HTML) und Handelsbuch (CSV) |
| `journal NOTE="Text"` | `python -m app journal --note "Text" --csv` | Notiz speichern, dann Bericht |

Optionen von `journal`: `--output PFAD`, `--state PFAD`, `--audit PFAD`, `--csv`, `--note TEXT`, `--open` (im Browser öffnen).

## Üben ohne Schlüssel und Netz

| make | direkt | Wirkung |
|---|---|---|
| `demo` | `python -m app demo` | Alle Strategien auf Testdaten |
| `paper` | `python -m app paper --strategy putspread --data examples/my_snapshots.json` | Session auf Beispieldaten |
| `paper-costs` | – | Dasselbe mit Gebühren und Slippage, eigene Datei |
| `tui` | `python -m app tui --strategy putspread --data examples/my_snapshots.json` | Beispiel Schritt für Schritt |
| `backtest` | `python -m app backtest --strategy playbook3535` | Backtest einer Strategie |
| `backtest-2y` | `python scripts/backtest_2y.py` | 2-Jahres-Backtest über alle Strategien |
| `fetch-alpaca-history` | `python scripts/fetch_alpaca_history.py --symbols SPY` | Echte Optionshistorie von Alpaca laden |
| `shadow` | `python -m app shadow --strategy amp122` | Entscheidungen ohne Broker |
| – | `python -m app worker` | Ein Shadow-Durchlauf |

> **Achtung:** `make paper` benutzt dieselbe State-Datei wie der Bot. Wenn du ein Bot-Konto hast, übe mit einer eigenen Datei:
> `python -m app paper --data examples/my_snapshots.json --state var/uebung.json --fresh`

Optionen von `paper` zusätzlich: `--feed mock|massive|auto` (`polygon` = alter Name), `--symbol`, `--as-of`, `--fee-per-leg`, `--slippage-bps`, `--output`.

Optionen von `backtest-2y`: `--markets SPY QQQ` (Standard SPY QQQ IWM), `--strategies NAME ...` (Standard alle), `--frequency daily|weekly` (Standard daily), `--seeds N` (Marktwelten für Monte-Carlo, Standard 3), `--no-walk-forward`, `--no-random-baseline`, `--seed`, `--initial-equity`, `--risk-budget`, `--fee-per-leg`, `--slippage-bps`, `--shock-pct`, `--output-dir` (Basisverzeichnis des Archivs, Standard `var/backtests`), `--label NAME`, `--no-pdf`, `--save-data`, `--data-dir`, `--risk-profile production|no-open-interest`. Jeder Lauf landet in einem eigenen Verzeichnis unter `runs/` plus `index.md`-Übersicht; Details im Abschnitt „Archiv“ von [BACKTEST_2Y.md](BACKTEST_2Y.md).

Optionen von `fetch-alpaca-history`: `--symbols`, `--start`, `--end`, `--out`, `--feed indicative|opra`, `--open-interest none|current`, `--max-dte`, `--strike-window`, `--min-quotes`, `--spread-base`, `--spread-slope`, `--spread-cap`, `--min-volume`, `--tail-risk-score`, `--rate`, `--calls-per-minute`, `--max-contracts`, `--estimate`. Braucht `APCA_API_KEY_ID` und `APCA_API_SECRET_KEY`. Details und Grenzen: [ALPACA_IMPORT.md](ALPACA_IMPORT.md).

Optionen von `backtest`: `--data`, `--initial-equity` (Standard 1.000.000), `--risk-budget` (20.000), `--base-quantity`, `--fee-per-leg`, `--slippage-bps`, `--output`, `--out-of-sample --train-end ISO [--test-start ISO]`, `--stress-test --stress-scenario crash|spike --stress-shock-pct 0.05`.

## Tasten in der Terminal-Oberfläche

| Taste | Monitor (`tui --live`) | Replay (`tui`) |
|---|---|---|
| `s` | – | ein Schritt |
| `p` | – | Start/Pause |
| `r` | neu laden | zurücksetzen (zweimal) |
| `j` | Journal schreiben | – |
| `k` | Kill-Switch (zweimal) | Kill-Switch nur dieser Übung |
| `q` | beenden | beenden |

## Web-Adressen (bei laufendem `serve`)

| Adresse | Inhalt |
|---|---|
| `/` | Dashboard |
| `/journal`, `/journal?refresh=60` | Journal, optional mit automatischem Neuladen |
| `/journal.csv` | Handelsbuch |
| `/api/v1/paper/session`, `/api/v1/radar` | Daten als JSON |
| `/api/v1/kill-switch` | Status; `POST …/activate`, `POST …/reset` |
| `/api/v1/audit/events` | Audit-Log des Servers |
| `/health`, `/health/ready`, `/metrics` | Betrieb |

Alle Endpunkte: [API.md](API.md).

## Dateien, die entstehen (`var/`, nicht in Git)

| Datei | Inhalt |
|---|---|
| `var/paper_state.json` | Konto, Trades, Entscheidungen |
| `var/paper_state.bot.json` | Letzte Statuszeile des Bots |
| `var/paper_state.notes.jsonl` | Deine Journal-Notizen |
| `var/radar.json` | Letzter Radar-Lauf |
| `var/reports/journal.html`, `.csv` | Journal |
| `var/audit/paper.sqlite3` | Audit-Log von `paper`, `bot`, `radar` |
| `var/audit/events.jsonl` | Audit-Log des Servers |
| `var/kill_switch.json` | Vorhanden = Kill-Switch aktiv |
