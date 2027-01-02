# Optinshandel1 — Options-Research und Paper-Trading

**Version:** `0.1.0-alpha.16`

**Status:** Alpha · nur Paper-Handel (kein echtes Geld) · Standard `EXECUTION_MODE=SHADOW_PAPER`

Python-/FastAPI-Anwendung für regelbasierte Optionsstrategien: Paper-Bot, Markt-Radar, Dashboard, Terminal-Oberfläche, Trading-Journal, Backtests und ein deterministisches Risk-Gate.

> Keine Anlageberatung, keine Renditeversprechen. LLM-/Agenten-Komponenten sind **kein Order-Router**: Limits, Mengen, Kill-Switch und Broker-Aufrufe sind deterministischer Code. Fehlende oder widersprüchliche Daten führen zu `BLOCK`.

## Schnellstart

Voraussetzung: Python 3.11+.

```bash
make install && . .venv/bin/activate && pip install -e '.[tui]'
cp .env.example .env     # OPTINSHANDEL_PAPER_TAIL_RISK_SCORE=0.30 eintragen
make doctor              # Datenquellen prüfen
make bot-fresh           # Paper-Bot mit 10.000 USD (Spielgeld)
```

Zweites Terminal:

```bash
make serve               # Dashboard: http://localhost:8000
make tui-live            # Monitor im Terminal
make journal             # Bericht mit Grafiken
```

Ohne Schlüssel und Netz ausprobieren: `make demo`, `make tui`.

## Was ist enthalten?

| Baustein | Beschreibung | Doku |
|---|---|---|
| Paper-Bot | Alle 15 Minuten: Daten, Strategie, Risk-Gate, simulierte Ausführung | [Anleitung](docs/ANLEITUNG.md) |
| Markt-Radar | Forex, Krypto, Aktien, Indizes beobachten; ETF-Put-Spreads handeln | [Anleitung](docs/ANLEITUNG.md#7-markt-radar) |
| Dashboard, TUI | Beobachten und Kill-Switch | [Oberflächen](docs/DASHBOARD_UND_TUI.md) |
| Trading-Journal | Kennzahlen, Grafiken, Handelsbuch, Notizen, CSV | [Journal](docs/JOURNAL.md) |
| Backtest, Shadow | Auswertung mit Kosten, Out-of-Sample, Stresstest | [Backtesting](docs/BACKTESTING.md) |
| 2-Jahres-Backtest | Alle Strategien über zwei Jahre täglich, Monte-Carlo, Walk-Forward, Deflated Sharpe/PBO | [2-Jahres-Backtest](docs/BACKTEST_2Y.md) |
| Echte Optionshistorie | Alpaca-Import (Kurse ab Feb. 2024) als Backtest-Daten, mit offengelegten Modellannahmen | [Alpaca-Import](docs/ALPACA_IMPORT.md) |
| Berichts-Archiv | Jeder Lauf mit eigenem Verzeichnis, `index.md`-Übersicht, Kurzfassung und PDF | [2-Jahres-Backtest](docs/BACKTEST_2Y.md#archiv-jeder-lauf-bleibt-erhalten) |
| Strategien | 17 Strategien, u. a. `putspread`, `playbook3535`, `amp122` und 14 Buchstrategien | [Strategien](docs/STRATEGIES.md) |
| Datenquellen, Broker | Massive, Sugra, Yahoo; Sandbox, Alpaca Paper | [Adapter](docs/ADAPTERS.md) |

## Dokumentation

Übersicht: [docs/README.md](docs/README.md). Direkt: [Anleitung](docs/ANLEITUNG.md) · [Befehle](docs/BEFEHLE.md) · [Glossar](docs/GLOSSAR.md) · [API](docs/API.md) · [Architektur](docs/ARCHITECTURE.md) · [Risk-Gate](docs/RISK_GATE.md) · [Runbook](docs/RUNBOOK.md) · [Changelog](CHANGELOG.md)

## Sicherheit

- Keine Live-Orders. Live-Gates bleiben fail-closed.
- Die API bindet standardmäßig an `127.0.0.1` (kein Login nötig). Für Netzwerkzugriff `OPTINSHANDEL_API_TOKEN` setzen — alle geschützten Endpunkte verlangen dann den Header `X-API-Token`, das Dashboard fragt einmal pro Browser-Session danach; ohne Token verweigert `python -m app serve` den Start bei nicht-lokalem Host. Immer zusätzlich hinter einem authentifizierenden Gateway betreiben.
- `/api/*` ist mit Request-Budget je Client-IP (`429`) und Body-Limit (`413`) abgesichert; alle Antworten tragen Security-Header (`nosniff`, `DENY`, CSP). Details: [API](docs/API.md).
- Schlüssel nur in `.env` oder Umgebung, nie in Git, Logs oder Chats. Die CLI-Flags `--api-key`/`--api-secret` des Alpaca-Imports sind veraltet (Prozessliste/Shell-Historie).
- `var/` (Konto, Audit, Berichte) ist nicht versioniert und wird mit `0600` geschrieben; selbst sichern. Keine personenbezogenen Daten in Kill-Switch-Gründen oder Notizen eintragen.

## Entwicklung

```bash
make test        # offline, ohne Schlüssel
make lint
docker compose up --build    # nach cp .env.example .env; startet API und Dashboard
```

Lizenz: MIT (siehe `LICENSE`). Keine Produktions- oder Live-Einsatzfreigabe.
