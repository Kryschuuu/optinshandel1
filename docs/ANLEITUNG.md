# Anleitung von Anfang an

Stand `0.1.0-alpha.10`. Für alle, die das Projekt zum ersten Mal benutzen. Vorkenntnisse sind nicht nötig.

Weitere Dokumente: [Befehle](BEFEHLE.md) · [Dashboard und TUI](DASHBOARD_UND_TUI.md) · [Trading-Journal](JOURNAL.md) · [Glossar](GLOSSAR.md)

> - Das Projekt handelt **nur mit Spielgeld** (Paper). Es gibt keine Funktion für echte Orders.
> - Es ist Lern- und Forschungssoftware, **keine Anlageberatung** und ohne Renditeversprechen.
> - Schlüssel gehören nur in die Datei `.env`. Nie in Chats, Screenshots oder Git.

## Inhalt

1. [Was macht das Programm?](#1-was-macht-das-programm)
2. [Optionen in fünf Minuten](#2-optionen-in-fünf-minuten)
3. [Installation](#3-installation)
4. [Erster Versuch ohne Netz](#4-erster-versuch-ohne-netz)
5. [Einstellungen (`.env`)](#5-einstellungen-env)
6. [Den Paper-Bot starten](#6-den-paper-bot-starten)
7. [Markt-Radar](#7-markt-radar)
8. [Beobachten und auswerten](#8-beobachten-und-auswerten)
9. [Täglicher Ablauf](#9-täglicher-ablauf)
10. [Notfall: Kill-Switch](#10-notfall-kill-switch)
11. [Datenquellen und Alpaca](#11-datenquellen-und-alpaca)
12. [Backtests](#12-backtests)
13. [Fehlerbehebung](#13-fehlerbehebung)
14. [Grenzen](#14-grenzen)

## 1. Was macht das Programm?

```text
Marktdaten  →  Strategie  →  Risk-Gate  →  Paper-Broker  →  Konto, Journal
(Yahoo …)      schlägt vor    erlaubt oder   simuliert die     speichert alles
                              blockiert      Ausführung
```

Der **Bot** wiederholt das alle 15 Minuten. Die **Strategie** macht Vorschläge, das **Risk-Gate** prüft sie nach festen Regeln. Fehlen Daten, passiert nichts („fail-closed“). Oft lautet die richtige Entscheidung: nicht handeln.

Drei Dinge, die man nicht verwechseln sollte:

| Programm | Aufgabe |
|---|---|
| `bot` / `radar` | Handelt (auf dem Papier). Muss laufen, damit etwas passiert. |
| `serve` (Dashboard), `tui` | Zeigen nur an. |
| `journal` | Wertet aus. |

## 2. Optionen in fünf Minuten

Eine **Put-Option** ist das Recht, einen Wert bis zu einem **Verfallstag** zu einem festen Preis (**Strike**) zu verkaufen. Wer sie **verkauft**, bekommt sofort eine **Prämie** und übernimmt das Risiko. Ein Kontrakt steht für 100 Anteile.

Die Standardstrategie `putspread`:

1. Verkauft einen Put etwas unter dem aktuellen Kurs (Delta etwa 0,35).
2. Kauft gleichzeitig einen Put 5 USD tiefer als Absicherung.
3. Steigt nur ein, wenn die Prämie im Verhältnis zur Schwankung ausreicht (IV/HV ≥ 1) und dein Tail-Risk-Score höchstens 0,80 ist.
4. Schließt, sobald 65 % der Prämie verdient sind.
5. Sonst hält sie bis zum Verfall (Ziel etwa 35 Tage) und rechnet zum inneren Wert ab.

Beispiel: Prämie 120 USD, höchster Verlust 380 USD. Der Verlust ist größer als der Gewinn; ein **Stop-Loss existiert nicht**. Rechnung Schritt für Schritt im [Glossar](GLOSSAR.md#beispiel-bull-put-spread).

Warum 10.000 USD? Standardmäßig darf ein Trade höchstens 5 % des Kontos verlieren, also 500 USD. Mit 100 USD wären es 5 USD, dafür gibt es praktisch keinen Optionshandel.

Weitere Strategien (`playbook3535`, `amp122`): [STRATEGIES.md](STRATEGIES.md).

## 3. Installation

Voraussetzungen: **Python 3.11** oder neuer und **Git**.

```bash
git clone https://github.com/Kryschuuu/optinshandel1.git
cd optinshandel1
make install                  # legt .venv an, installiert alles Nötige
. .venv/bin/activate          # in jedem neuen Terminal
pip install -e '.[tui]'       # Terminal-Oberfläche
make test                     # alle Tests; Ende: „… passed, 2 skipped“
```

Ohne `make` (Windows PowerShell):

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev,yahoo,tui]"
python -m pytest
```

## 4. Erster Versuch ohne Netz

Keine Schlüssel, keine Kosten, keine echten Kurse.

```bash
python -m app paper --strategy putspread --data examples/my_snapshots.json \
  --state var/uebung.json --fresh
python -m app journal --state var/uebung.json --output var/reports/uebung.html --open
```

Du siehst einen Einstieg, mehrmals „halten“, einen Ausstieg am Gewinnziel und einen neuen Einstieg. Die eigene State-Datei hält die Übung vom Bot-Konto getrennt.

Schritt für Schritt zum Zuschauen: `make tui`, dann mehrmals `s` drücken.

## 5. Einstellungen (`.env`)

```bash
cp .env.example .env
```

Öffne `.env` mit einem Texteditor. Für den Anfang genügen:

```bash
OPTINSHANDEL_PAPER_INITIAL_EQUITY=10000
OPTINSHANDEL_PAPER_TAIL_RISK_SCORE=0.30
OPTINSHANDEL_DATA_PROVIDER_ORDER=yahoo,sugra
```

| Einstellung | Standard | Bedeutung |
|---|---|---|
| `OPTINSHANDEL_PAPER_TAIL_RISK_SCORE` | leer | **Pflicht.** Deine Einschätzung 0–1. Über 0,80 kein Einstieg. |
| `OPTINSHANDEL_PAPER_INITIAL_EQUITY` | 10000 | Startkapital in USD (wirkt bei neuem Konto) |
| `OPTINSHANDEL_PAPER_RISK_BUDGET` | 5 % der Equity | Höchster Verlust je Trade |
| `OPTINSHANDEL_PAPER_STRATEGY` | `putspread` | Strategie |
| `OPTINSHANDEL_PAPER_SYMBOL` | `SPY` | Basiswert des Bots |
| `OPTINSHANDEL_PAPER_SPREAD_WIDTH` | 5 | Abstand der Strikes |
| `OPTINSHANDEL_PAPER_TARGET_DTE` | 35 | Gewünschte Restlaufzeit in Tagen |
| `OPTINSHANDEL_PAPER_INTERVAL_SECONDS` | 900 | Pause zwischen Entscheidungen |
| `OPTINSHANDEL_JOURNAL_AUTO` | true | Journal automatisch schreiben |

**Wie wähle ich den Tail-Risk-Score?** Es gibt keine Formel und keine Datenquelle. Eine mögliche eigene Faustregel: 0,2–0,3 in ruhigen Märkten, 0,5–0,7 bei großen Terminen oder Unruhe, über 0,8 wenn du nichts Neues willst. Prüfe den Wert regelmäßig und notiere Änderungen im Journal. Änderungen wirken nach einem Neustart des Bots.

## 6. Den Paper-Bot starten

```bash
make doctor       # prüft Datenquellen, liest nur
make bot-fresh    # erstes Mal: neues Konto
make bot          # später: fortsetzen
```

Der Bot läuft im Vordergrund, bis du `Ctrl+C` drückst. Der Rechner muss an bleiben. Zum Testen genau ein Durchlauf: `python -m app bot --once`.

**Handelszeiten.** Der Bot entscheidet nur mit frischen Daten, also während der US-Börsenzeit, montags bis freitags etwa **15:30 bis 22:00 Uhr** deutscher Zeit (in den Wochen abweichender Sommerzeit-Umstellung eine Stunde früher). An US-Feiertagen und Wochenenden meldet er nur, warum er wartet. Das ist kein Fehler.

Eine Statuszeile sieht so aus (Werte erfunden):

```text
2027-01-04 15:45:00 UTC [yahoo] entry/OK | IV/HV 1.12 | VIX 16.4 | Equity 9998.00
```

### Warum handelt er nicht?

| Code | Bedeutung | Was tun |
|---|---|---|
| `POSITION_OPEN` | Position läuft, Gewinnziel noch nicht erreicht | Normal |
| `IV_BELOW_20D_HV` | Prämie zu niedrig | Warten |
| `TAIL_RISK_BLOCK` | Score über 0,80 | Eigene Einschätzung prüfen |
| `RISK_BUDGET` | Verlust je Kontrakt über dem Budget | Kapital/Budget oder Spread-Breite prüfen |
| `NO_NET_CREDIT` | Spread bringt nichts ein | Warten |
| `MISSING_35_DELTA_PUT`, `MISSING_LONG_PUT` | Passende Option fehlt | Warten, anderes Symbol |
| `MISSING_OR_INCOMPLETE_REGIME` | Marktdaten unvollständig | `make doctor` |
| `SPREAD_LIMIT` | Geld-Brief-Spanne über 10 % | Warten |
| `LIQUIDITY_LIMIT` | Volumen unter 10 oder Open Interest unter 20 | Warten |
| `STALE_QUOTE`, `STALE_REGIME` | Daten zu alt | Handelszeit abwarten |
| `DAILY_LOSS_LIMIT`, `MAX_DRAWDOWN` | Verlustgrenze erreicht | Auswerten, bevor du weitermachst |
| `KILL_SWITCH_ACTIVE` | Notschalter an | [Abschnitt 10](#10-notfall-kill-switch) |

Alle Regeln: [RISK_GATE.md](RISK_GATE.md).

## 7. Markt-Radar

```bash
make radar-watch    # nur beobachten
make radar          # beobachten und die beste ETF-Chance handeln
make radar-fresh    # dasselbe mit neuem Konto
```

| Bereich | Standard | Handel |
|---|---|---|
| Forex | 10 Paare (EURUSD, GBPUSD, USDJPY …) | nur Beobachtung |
| Krypto | BTC, ETH, SOL, XRP, ADA, DOGE | nur Beobachtung |
| Aktien | 10 US- und DE-Werte | nur Beobachtung |
| Indizes, Rohstoffe | S&P 500, Nasdaq, DAX, Nikkei, VIX, Gold, Öl u. a. | nur Beobachtung |
| ETF-Optionen | SPY, QQQ, IWM, DIA, GLD, TLT, XLK, XLV, XLI, SMH | Put-Spread |

- `NEU` vor einem Signal: seit dem letzten Lauf dazugekommen.
- Gehandelt wird nur ein ETF, der Strategie **und** Risk-Gate besteht. Abwärtstrends kommen zuletzt, sonst zählt das höchste IV/HV. Höchstens **eine** Position.
- Forex lässt sich nicht handeln (Ausführung und Risk-Gate kennen nur Optionen). Einzelaktien nicht, weil die freien Quellen keine Earnings-Termine liefern.
- Listen ändern: `OPTINSHANDEL_RADAR_*` in `.env`.
- Ohne Tail-Risk-Score läuft nur die Beobachtung.
- `radar` und `bot` nutzen dasselbe Konto: nur einen gleichzeitig starten.

## 8. Beobachten und auswerten

In einem **zweiten Terminal**:

```bash
make serve       # Dashboard: http://localhost:8000
make tui-live    # oder Monitor im Terminal
make journal     # Bericht mit Grafiken
```

Details: [DASHBOARD_UND_TUI.md](DASHBOARD_UND_TUI.md) und [JOURNAL.md](JOURNAL.md).

## 9. Täglicher Ablauf

1. **Vor US-Börsenstart:** Tail-Risk-Score prüfen, `make radar` oder `make bot` starten.
2. **Währenddessen:** gelegentlich Dashboard ansehen.
3. **Nach Börsenschluss:** `make journal NOTE="Beobachtung des Tages"`, mit `Ctrl+C` beenden.
4. **Wöchentlich:** Journal lesen (Drawdown, Entscheidungsgründe, Trades). `var/` sichern.

Die Position bleibt gespeichert. Beim nächsten Start geht es dort weiter. Während der Bot aus ist, wird **nichts überwacht**: Das Gewinnziel wird erst beim nächsten Lauf geprüft.

## 10. Notfall: Kill-Switch

Stoppt neue Orders. Eine offene Position wird **nicht** geschlossen.

- Dashboard: links unten „Kill-Switch aktivieren“, Grund eingeben.
- Monitor: zweimal `k`.
- Aufheben: Dashboard „zurücksetzen“ mit `MANUAL_RESET`, oder im Monitor zweimal `k`.

Er ist in der Datei `var/kill_switch.json` gespeichert und gilt für `bot` und `radar`, nicht für die Übungsbefehle `paper` und `tui`. Ablauf nach einem Vorfall: [INCIDENT_RESPONSE.md](INCIDENT_RESPONSE.md).

## 11. Datenquellen und Alpaca

| Befehl | Datenquelle |
|---|---|
| `bot` | Rotation in der Reihenfolge `OPTINSHANDEL_DATA_PROVIDER_ORDER` (Massive, Sugra, Yahoo) |
| `radar` | Yahoo; für Forex/Krypto springt Massive ein |
| `paper` | nur mit `--feed massive` oder `--feed auto`, sonst Testdaten |

- **Yahoo Finance:** ohne Schlüssel, meist 15–20 Minuten verzögert, inoffizielle Schnittstelle.
- **Sugra:** `SUGRA_API_KEY=`; kostenlos 50 Anfragen pro Tag, deshalb hinter Yahoo einordnen. Noch nicht gegen echte Antworten geprüft.
- **Massive** (früher Polygon.io): `MASSIVE_API_KEY=`. Rechte gelten **pro Produkt** (Stocks, Options, Indices). Ein Gratis-Schlüssel liefert bei Aktien und Optionen oft `403 NOT_AUTHORIZED`. Für Optionsquotes ist laut Anbieter ein bezahlter Tarif nötig.

Der Bot berechnet fehlende Deltas per Black-Scholes und IV/HV aus ATM-IV und Tagesschlusskursen. Das sind Näherungen. Technische Details: [ADAPTERS.md](ADAPTERS.md).

### Optional: Alpaca-Paper-Konto

Ohne Alpaca simuliert das Programm die Fills selbst. Mit Alpaca gehen die Orders an ein externes Übungskonto.

1. Paper-Konto bei Alpaca anlegen, Options-Handel aktivieren.
2. In `.env`: `ALPACA_PAPER_API_KEY=PK…` und `ALPACA_PAPER_API_SECRET=…`
3. `make doctor`, dann `python -m app bot --broker alpaca --fresh`

Live-Schlüssel und Live-Adressen werden abgelehnt. Das Startkapital des Programms bleibt deine Einstellung, nicht der Alpaca-Kontostand.

### Einzellauf mit echten Daten (`paper`)

```bash
python -m app paper --feed auto --symbol SPY --state var/einzellauf.json --fresh
```

`paper` berechnet **keine** IV/HV- und Tail-Werte. Mit Live-Daten lautet das Ergebnis daher `MISSING_OR_INCOMPLETE_REGIME`. Für Handel mit Live-Daten dient `bot`.

## 12. Backtests

Ein Backtest wendet eine Strategie auf vergangene Snapshots an.

```bash
make backtest                                   # Testdaten
python -m app backtest --strategy putspread --data examples/my_snapshots.json \
  --fee-per-leg 1 --slippage-bps 100 --output var/backtest.json
```

Standard sind `playbook3535`, 1.000.000 USD und 20.000 USD Risikobudget; für kleine Konten `--initial-equity 10000 --risk-budget 500 --strategy putspread` angeben.

Es gibt **keinen Downloader für historische Daten**. Eigene Dateien brauchen das Format aus [examples/README.md](../examples/README.md). Die mitgelieferten Daten sind erfunden; ein gutes Ergebnis darauf sagt nichts. Mehr: [BACKTESTING.md](BACKTESTING.md).

## 13. Fehlerbehebung

| Meldung | Ursache | Abhilfe |
|---|---|---|
| `No module named app` | Umgebung nicht aktiv | `. .venv/bin/activate` bzw. `make` benutzen |
| `bot` verlangt `OPTINSHANDEL_PAPER_TAIL_RISK_SCORE` | Wert fehlt | In `.env` eintragen |
| `... Neu beginnen mit --fresh` / `refusing to resume with mixed mandates` | Gespeichertes Konto passt nicht zu den Einstellungen | `make bot-fresh` (verwirft das Konto) oder alte Werte wiederherstellen |
| `... yfinance ...` fehlt | Paket fehlt | `pip install -e '.[yahoo]'` |
| `Keine Datenquelle konnte SYMBOL liefern` | Alle Quellen gescheitert | `make doctor`, Internet prüfen |
| `Massive needs an API key` | Schlüssel fehlt | `.env` prüfen, keine Leerzeichen um `=` |
| `HTTP 401` | Schlüssel falsch | Neu kopieren |
| `HTTP 403 NOT_AUTHORIZED` | Tarif enthält das Produkt nicht | Tarif prüfen oder Yahoo voranstellen |
| `HTTP 429` | Anfragelimit | Warten |
| `ALPACA_OPTIONS_DISABLED` | Options-Handel aus | Im Alpaca-Paper-Konto aktivieren |
| `ALPACA_ACCOUNT_BLOCKED` | Konto gesperrt | Im Alpaca-Dashboard prüfen |
| `TUI requires 'textual'` | Paket fehlt | `pip install -e '.[tui]'` |
| Port 8000 belegt | Anderer Prozess | `OPTINSHANDEL_API_PORT=8001` |

Hilft nichts: Ausgabe von `make doctor` weitergeben (enthält keine Schlüssel).

## 14. Grenzen

| Thema | Stand |
|---|---|
| Echtes Geld | Nicht möglich |
| Fills | Sandbox füllt zum Limit, also optimistisch |
| Gebühren, Slippage beim Bot | Nicht modelliert (nur `paper` und `backtest`) |
| Stop-Loss | Keiner; Risiko durch Spread-Breite begrenzt |
| Positionen | Höchstens eine |
| Überwachung | Nur solange Bot/Radar läuft |
| Daten | Verzögert möglich; Delta und IV/HV sind Näherungen |
| Vorzeitige Ausübung (Assignment) | Nicht simuliert |
| Anmeldung am Dashboard | Keine, nur lokal betreiben |
| Live-Prüfung | Vendor-Anbindungen sind in der Entwicklung nur mit Testdaten geprüft |
