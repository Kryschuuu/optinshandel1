# Anleitung: Dashboard, Live-Paper-Trading und Backtests

Stand: `0.1.0-alpha.5`. Diese Anleitung ist für den Betrieb auf deinem eigenen Rechner gedacht. Alle Befehle werden **aus dem Repo-Stammverzeichnis** ausgeführt (dort, wo `Makefile`, `pyproject.toml` und `.env.example` liegen).

> **Wichtig vorab**
> - Diese Software handelt **nur im Paper-Modus**. Es gibt keine Live-Order-Funktion. Die Live-Gates (`live_approved`, Freigabe-Referenz, Notional-Cap) sind unverändert und bleiben aus.
> - Keys gehören in eine **nicht versionierte** `.env` im Repo-Root oder in deine Shell-Umgebung. Die `.env` steht in `.gitignore`. Keys nie in Befehlen, Logs, Snapshot-Dateien oder Chats posten.
> - Die Alpha-API hat **keine Authentifizierung**. Lokal daher nur auf `127.0.0.1` binden (siehe Abschnitt 2).

## Inhalt

1. [Einmalige Einrichtung](#1-einmalige-einrichtung)
2. [Dashboard laden](#2-dashboard-laden)
3. [Erstes Live-Paper-Trading mit echten Daten](#3-erstes-live-paper-trading-mit-echten-daten)
4. [Backtest mit historischen Daten](#4-backtest-mit-historischen-daten)
5. [Was der aktuelle Stand (noch) nicht kann](#5-was-der-aktuelle-stand-noch-nicht-kann)
6. [Offene Entscheidung: Regime-Eingaben](#6-offene-entscheidung-regime-eingaben)
7. [Fehlerbehebung](#7-fehlerbehebung)

---

## 1. Einmalige Einrichtung

Voraussetzung: Python 3.11 oder neuer.

```bash
make install          # legt .venv an und installiert die Abhängigkeiten
make test             # Offline-Tests (kein Netzwerk, keine Keys nötig)
make demo             # deterministischer Demo-Lauf
```

Erwartung: `make test` endet mit `250 passed, 2 skipped` (die zwei übersprungenen Tests sind die Live-Smoke-Tests ohne Keys). Exit-Code 0.

Falls du `make` in einem Unterordner des Repos aufrufst, findet das Makefile die `.venv` trotzdem (absoluter Pfad). Eine aktive virtuelle Umgebung hat Vorrang; sonst nimmt es die `.venv` im Repo, dann `python3`.

### Keys vorbereiten (nur für Abschnitt 3)

Lege im Repo-Root eine Datei `.env` an. Kopiere dazu `.env.example` und trage **nur deine eigenen Werte** ein:

```bash
cp .env.example .env
```

Die relevanten Zeilen (Namen, keine Werte hier im Dokument):

```dotenv
# Massive (früher Polygon.io): Marktdaten
MASSIVE_API_KEY=<dein Massive-Key>
# Alter Name, wird weiterhin gelesen, falls MASSIVE_API_KEY leer ist:
# POLYGON_API_KEY=<dein Key>

# Alpaca Paper: nur Paper-Keys (Präfix PK)
ALPACA_PAPER_API_KEY=<dein PK-Key>
ALPACA_PAPER_API_SECRET=<dein Secret>
```

Die `.env` wird auch dann gelesen, wenn du den Befehl aus einem Unterordner startest.

---

## Paper-Bot starten (Kurzweg)

Der Bot holt Live-Daten, entscheidet alle 15 Minuten und simuliert die Fills lokal. Es fließt kein Geld.

1. Pakete installieren (im aktiven virtualenv): `pip install -e '.[dev,yahoo]'`
2. In `.env` eintragen:

   ```bash
   OPTINSHANDEL_PAPER_INITIAL_EQUITY=10000   # Startkapital in USD
   OPTINSHANDEL_PAPER_TAIL_RISK_SCORE=0.30   # deine Einschätzung, 0 bis 1; über 0.80 kein Einstieg
   OPTINSHANDEL_DATA_PROVIDER_ORDER=yahoo,sugra   # schont die 50 Sugra-Anfragen pro Tag
   ```

3. `make doctor`, dann einmal `make bot-fresh` (neue Session mit dem konfigurierten Kapital), später `make bot` (setzt fort).
4. In einem zweiten Terminal `make serve` und http://localhost:8000 öffnen.

Standardstrategie `putspread`: verkauft einen Put mit Delta um −0,35 auf SPY und kauft den Put 5 USD darunter. Der maximale Verlust ist Breite × 100 minus Prämie (unter 500 USD). Geschlossen wird bei 65 % der Prämie; ein Stop-Loss existiert nicht. Nach Verfall wird zum inneren Wert abgerechnet. `playbook3535` braucht für SPY über 60.000 USD Deckung und handelt mit 10.000 USD nicht.

- Delta berechnet der Bot per Black-Scholes aus der IV der Quelle, IV/HV20 aus ATM-IV und Yahoo-Tagesschlusskursen. Das sind Näherungen.
- Außerhalb der US-Handelszeiten (ca. 15:30 bis 22:00 Uhr deutscher Zeit) trifft der Bot keine Entscheidung.
- Fills zum Limitpreis sind optimistischer als ein echter Markt.
- `--broker alpaca` sendet Orders an das Alpaca-Paper-Konto (`python -m app bot --broker alpaca`). Das Startkapital des Bots bleibt die Einstellung oben, nicht der Alpaca-Kontostand.

## Markt-Radar: viele Märkte beobachten

```bash
make radar-watch    # nur beobachten, keine Orders
make radar          # beobachten und die beste ETF-Chance im Paper-Konto handeln
make radar-fresh    # dasselbe mit neuem Konto
```

| Bereich | Standard | Handel |
|---|---|---|
| Forex | 10 Paare (EURUSD, GBPUSD, USDJPY …) | nur Beobachtung |
| Krypto | BTC, ETH, SOL, XRP, ADA, DOGE | nur Beobachtung |
| Aktien | 10 US- und DE-Werte | nur Beobachtung |
| Indizes und Rohstoffe | S&P 500, Nasdaq, DAX, Euro Stoxx, Nikkei, VIX, Gold, Silber, Öl | nur Beobachtung |
| ETF-Optionen | SPY, QQQ, IWM, DIA, GLD, TLT, XLK, XLV, XLI, SMH | Put-Spread im Paper-Konto |

- **Signale:** Ausbruch über das 20-Tage-Hoch oder unter das Tief, RSI über 70 oder unter 30, Kreuzung SMA20/SMA50, Tagesbewegung über zwei Standardabweichungen. `NEU` heißt: seit dem letzten Lauf dazugekommen. Signale beschreiben vergangene Kurse und sind keine Empfehlung.
- **Auswahl:** Nur ETFs, die Strategie und Risk-Gate bestehen. ETFs im Abwärtstrend kommen zuletzt, sonst zählt das höchste IV/HV. Es ist immer höchstens **eine** Position offen.
- **Forex** kann das Projekt nicht handeln: Ausführung und Risk-Gate kennen nur Optionen.
- Einzelaktien werden nicht gehandelt, weil die freien Quellen keine Earnings-Termine liefern.
- Datenquelle ist Yahoo. Für Forex und Krypto springt Massive ein (Tagesdaten, gebremst auf 5 Anfragen pro Minute).
- Listen ändern: `OPTINSHANDEL_RADAR_*` in `.env` (siehe `.env.example`). Ergebnis: Terminal, Dashboard-Abschnitt „Markt-Radar“ und `var/radar.json`.
- `radar` und `bot` nutzen dasselbe Konto. Immer nur einen davon laufen lassen.

## 2. Dashboard laden

Das Dashboard zeigt den Zustand einer Paper-Session: KPIs, Equity-Kurve, offene Positionen, Trades, Events, Audit-Kettenstatus und die Kill-Switch-Bedienung.

**Schritt 1: Server starten**

```bash
make serve
```

Der Server läuft im Vordergrund. Beende ihn mit `Ctrl+C`.

**Schritt 2: Im Browser öffnen**

```
http://localhost:8000
```

**Schritt 3: Lokal absichern (empfohlen)**

Der Default bindet an `0.0.0.0`, also an alle Netzwerkschnittstellen. Die API hat keine Anmeldung. Für rein lokale Nutzung setzt du deshalb in `.env`:

```dotenv
OPTINSHANDEL_API_HOST=127.0.0.1
```

**Woher die Daten kommen.** Das Dashboard liest nur den gespeicherten Session-State (Standard: `var/paper_state.json`, Pfad über `OPTINSHANDEL_PAPER_STATE_PATH`). Es holt selbst keine Marktdaten und sendet keine Orders. Ohne vorherigen Paper-Lauf ist die Ansicht leer. Bot und Replay teilen sich diese Datei; der Replay überschreibt eine Bot-Session nur mit `--fresh`.

Schnelle Probe mit den mitgelieferten synthetischen Beispieldaten (keine Keys, kein Netzwerk):

```bash
.venv/bin/python -m app paper --data examples/my_snapshots.json --fresh
make serve            # in einem zweiten Terminal, dann http://localhost:8000
```

Nützliche Endpunkte (alle nur lesend, außer Kill-Switch):

| Adresse | Zweck |
|---|---|
| `http://localhost:8000/` | Dashboard |
| `http://localhost:8000/api/v1/paper/session` | Session-Zustand als JSON |
| `http://localhost:8000/api/v1/kill-switch` | Status des Kill-Switch (GET) |
| `http://localhost:8000/api/v1/audit/events` | Audit-Events |
| `http://localhost:8000/health` | Lebenszeichen |

> **Kill-Switch.** Der Knopf im Dashboard stoppt neue Orders des Bots ab dem nächsten Zyklus (gemeinsame Datei `var/kill_switch.json`). Auf den Replay `python -m app paper` wirkt er **nicht**; dort mit `Ctrl+C` stoppen.

---

## 3. Erstes Live-Paper-Trading mit echten Daten

Ziel: Ein Lauf holt echte Optionsdaten von Massive, prüft dein Alpaca-Paper-Konto und legt die Session im State und Audit-Log ab. Alles bleibt im Paper-Modus.

### 3.1 Konten und Pläne

- **Massive** (Marktdaten, früher Polygon.io): Du brauchst einen Key mit Zugriff auf **Options**, **Stocks** und, für den VIX, **Indices**. Welche Produkte dein Plan enthält, siehst du im Massive-Dashboard. Je nach Plan sind Daten verzögert (`timeframe: DELAYED`).
- **Alpaca Paper**: Paper-Konto mit Key (Präfix `PK`). Options-Handel muss im Paper-Konto aktiviert sein (Alpaca: Account → Configure). Live-Keys und Live-Endpunkte werden vom Adapter abgelehnt.

### 3.1a Datenquellen und Rotation (`--feed auto`)

Massive gibt Rechte **pro Produkt** frei. Ein Key mit kostenlosem Tarif hat oft nur Crypto, Currencies und Futures. Dann scheitert der Stocks- und Options-Teil mit `403 NOT_AUTHORIZED`, obwohl der Key gültig ist.

Die Massive-Statusseite zeigt pro Markt `open` oder `closed`. Das ist **kein eindeutiger Beweis** für fehlende Rechte: Mittwoch 06:00 ET liegt im Pre-Market, dort kann Stocks auch `closed` anzeigen. Der eindeutige Beweis sind die 403-Antworten, die `make doctor` für Stocks und Options liefert.

Mit `--feed auto` rotiert die Anwendung automatisch: Massive, dann Sugra, dann Yahoo Finance. Die Reihenfolge steuert `OPTINSHANDEL_DATA_PROVIDER_ORDER`. Details und Regeln stehen in [ADAPTERS.md](ADAPTERS.md#rotation-auto-massive--sugra--yahoo).

```bash
make doctor                           # zeigt jede Quelle einzeln und die Rotation
.venv/bin/python -m app paper --feed auto --symbol SPY --fresh
# stderr zeigt, welche Quelle geliefert hat, z. B.:
# data source: sugra [massive failed (MASSIVE_HTTP_403_NOT_AUTHORIZED)]
```

Sugra-Schlüssel setzen (`SUGRA_API_KEY=` in `.env`). Yahoo braucht keinen Schlüssel, aber das Paket: `pip install -e .[yahoo]`.

**Ehrliche Grenze:** Die Sugra-Pfade entsprechen der Herstellerdoku, sind aber noch nicht gegen eine echte Antwort geprüft. Wenn `make doctor` für Sugra Schemafehler (`sugra_schema_*`) zeigt, rotiert die Anwendung weiter zu Yahoo, schätzt aber keine Werte.

### 3.2 Preflight: `make doctor`

**Was dein Key freischalten muss.** Jeder Endpunkt gehört zu genau einem Produkt. Ein Key mit nur kostenlosem Basic-Tarif bekommt bei den Snapshots und beim VIX `403 NOT_AUTHORIZED`. Das ist eine Berechtigungsfrage, kein Codefehler:

| Endpunkt | Produkt | Mindest-Tarif für die Felder, die der Paper-Lauf braucht |
|---|---|---|
| `/v2/snapshot/.../stocks/tickers/{SYMBOL}` (Underlying-Preis, `lastTrade`) | Stocks | Starter für den Snapshot; **Developer** für `lastTrade` (Trades) |
| `/v3/snapshot/options/{SYMBOL}` (Chain, Greeks, IV) | Options | Starter (15 Min. verzögert); **Advanced** für `last_quote` (bid/ask, Echtzeit) |
| `/v3/snapshot/indices?ticker=I:VIX` (VIX, nur best-effort) | Indices | Starter |

Ohne Options-Quotes (`last_quote`) gibt es keine Paper-Preise, also keine Orders. Die Stufe „Advanced“ ist daher der Mindestwert für einen Paper-Lauf mit echten Optionspreisen. Die Tarife und Freigaben gelten laut Massive-Dokumentation (Stand der Recherche); prüfe sie vor dem Kauf im Massive-Dashboard.


Bevor du einen Paper-Lauf startest, prüfe den Zugriff. Der Befehl macht nur lesende GET-Aufrufe und sendet keine Order:

```bash
make doctor                  # Standard-Underlying SPY
SYMBOL=AAPL make doctor      # anderes Underlying
```

Format der Ausgabe, wenn alles stimmt (Werte sind illustrativ, deine Ausgabe nennt deine echten Werte):

```
Massive (Marktdaten, früher Polygon.io):
  Key gesetzt, Host https://api.massive.com
  [OK] stocks snapshot: SPY last trade 512.34
  [OK] indices snapshot (VIX): I:VIX value 17.9
  [OK] options chain snapshot: 1 contract(s) on first page for SPY
Alpaca Paper (Broker):
  [OK] Konto akzeptiert Paper-Orders, options_trading_level=2
Ergebnis: alles OK
```

Exit-Code 0 bei Erfolg, 1 bei mindestens einem Problem. Jede Zeile nennt den Endpunkt, damit du siehst, welcher Baustein fehlt. Die Fehlermeldungen zu Plänen und Keys stehen in [Abschnitt 7](#7-fehlerbehebung).

### 3.3 Der Paper-Lauf

Erster Lauf (mit `--fresh`, damit ein alter State ignoriert wird):

```bash
.venv/bin/python -m app paper \
  --feed massive --symbol SPY --broker alpaca \
  --fresh \
  --state var/paper_state.json \
  --audit var/audit/paper.sqlite3 \
  --fee-per-leg 1 --slippage-bps 100
```

Was passiert:
1. Der Adapter holt den Snapshot für `SPY` zum aktuellen Zeitpunkt (`--as-of` ist optional, Format ISO 8601 mit Zeitzone).
2. Die Alpaca-Preflight-Prüfung läuft (Konto, Blocks, Options-Level). Bei Problemen stoppt der Lauf **vor** jeder Order.
3. Die Strategie prüft den Snapshot. Das Risk-Gate entscheidet. Nur dann geht eine Order an Alpaca Paper.
4. Der State wird in `var/paper_state.json` und die Entscheidungen im Audit-Log `var/audit/paper.sqlite3` gespeichert.

Der Report kommt als JSON auf die Standardausgabe. Auf stderr steht eine Zeile mit den Entscheidungen, z. B.:

```
paper decisions: skip/MISSING_OR_INCOMPLETE_REGIME=1
note: the strategy placed no orders because the regime is incomplete ...
```

**Das ist mit dem aktuellen Stand der erwartete Befund.** Massive liefert kein `iv_20d_hv_ratio` und keinen `tail_risk_score`. Die Strategien handeln dann bewusst nicht (fail-closed). Details in [Abschnitt 5](#5-was-der-aktuelle-stand-noch-nicht-kann) und [Abschnitt 6](#6-offene-entscheidung-regime-eingaben).

**Wiederholte Läufe.** Ohne `--fresh` setzt der Lauf die Session aus `var/paper_state.json` fort. Bereits verarbeitete Snapshots werden übersprungen. Fehlgeschlagene Snapshots (`ERROR`, `REJECTED`) gelten nicht als verarbeitet und werden beim nächsten Lauf erneut versucht.

```bash
.venv/bin/python -m app paper --feed massive --symbol SPY --broker alpaca \
  --state var/paper_state.json --audit var/audit/paper.sqlite3 \
  --fee-per-leg 1 --slippage-bps 100
```

Ein State aus einem anderen Broker (z. B. `sandbox`) wird abgelehnt. Dann nimm `--fresh` oder eine neue `--state`-Datei.

### 3.4 Ergebnis prüfen

```bash
make serve     # Dashboard: http://localhost:8000
```

Oder im Terminal den Session-Stand als JSON: `curl -s http://127.0.0.1:8000/api/v1/paper/session`.

---

## 4. Backtest mit historischen Daten

Der Backtester läuft auf **Snapshot-Dateien**: eine Abfolge von Zeitpunkten mit Underlying, Regime und Options-Quotes. Jeder Snapshot muss den Zeitpunkt seines Stands tragen, damit keine Zukunftsdaten in die Entscheidung fließen.

### 4.1 Format der Datei

JSON, entweder als Liste von Snapshots oder als Objekt `{"snapshots": [...]}`. Pflichtfelder pro Snapshot: `symbol`, `as_of`, `regime`, optional `quotes` und `earnings_events`. Alle Zeitangaben mit Zeitzone (z. B. `2026-01-15T12:00:00Z`). Geldbeträge als JSON-Strings (`"1.98"`), damit sie ohne Float-Rundung als `Decimal` gelesen werden.

Vorlage: `examples/my_snapshots.json` (acht synthetische `ABC`-Snapshots, **keine echten Marktdaten**). Vollständige Feldbeschreibung: `examples/README.md`.

### 4.2 Befehle

```bash
# Standard-Backtest
.venv/bin/python -m app backtest --strategy playbook3535 \
  --data examples/my_snapshots.json --output var/backtest.json

# Out-of-Sample: Training bis 1. April 2026, Test danach
.venv/bin/python -m app backtest --strategy playbook3535 \
  --data examples/my_snapshots.json \
  --out-of-sample --train-end 2026-04-01T00:00:00Z \
  --output var/bt_oos.json

# Stresstest: Crash-Schock von 5 % (Default --stress-shock-pct 0.05)
.venv/bin/python -m app backtest --strategy playbook3535 \
  --data examples/my_snapshots.json \
  --stress-test --stress-scenario crash \
  --output var/bt_stress.json

# Mit Kosten: 1 je Leg Gebühr, 100 bps Slippage
.venv/bin/python -m app backtest --strategy playbook3535 \
  --data examples/my_snapshots.json --fee-per-leg 1 --slippage-bps 100 \
  --output var/bt_costs.json
```

Ohne `--data` läuft ein eingebauter, **synthetischer** Demo-Datensatz (`make backtest`). Er dient nur dem Funktionstest.

Die JSON-Ausgabe enthält unter anderem `total_trades`, `winning_trades`, `losing_trades`, `net_pnl`, `max_drawdown_pct`, `equity_curve`, `trades` und `metadata`. Bei `--out-of-sample` zusätzlich die Blöcke `train` und `test`.

### 4.3 Eigene historische Daten beschaffen

Die Alpha-Version enthält **keinen Downloader für historische Massive-Daten**. Die Snapshot-Endpunkte liefern nur den aktuellen Stand (siehe Abschnitt 5). Deine Snapshot-Datei musst du aus einer Quelle erzeugen, die für jeden Zeitpunkt den damaligen Stand liefert. Dafür gelten die Regeln:

- Quotes nur mit Zeitstempel `<= as_of` des Snapshots.
- Keine nachträglich korrigierten oder rückwirkend angepassten Werte.
- Regime-Felder (`iv_20d_hv_ratio`, `tail_risk_score`) müssen in der Datei stehen. Fehlen sie, überspringt die Strategie jeden Snapshot (`MISSING_OR_INCOMPLETE_REGIME`), genau wie im Live-Lauf.
- Keine Keys oder Vendor-Antworten in der Datei ablegen.

---

## 5. Was der aktuelle Stand (noch) nicht kann

Ehrlich aufgelistet, damit du Ergebnisse richtig einordnest:

| Thema | Stand | Auswirkung |
|---|---|---|
| Live-Orders mit Massive-Daten | Massive liefert kein Regime (IV/HV, Tail-Risk). Die Strategien überspringen deshalb | Ein Live-Paper-Lauf mit Massive allein **erzeugt keine Orders**. Das ist fail-closed und kein Fehler. |
| Historische Massive-Daten | Kein Downloader. Snapshot-Endpunkte sind nur „jetzt“ | Backtests brauchen eigene Snapshot-Dateien |
| Kill-Switch | Wirkt auf API und `bot`, nicht auf den `paper`-Replay | Replay mit `Ctrl+C` stoppen |
| Datenverzögerung | `timeframe: DELAYED` wird nicht ausgewertet | Verzögerte Daten werden wie aktuelle behandelt |
| Historische `as_of` im Live-Feed | Live-Snapshots werden nicht zurückdatiert; liegt der Stand nach `as_of`, gibt es keinen Snapshot | `--as-of` in der Vergangenheit schlägt fehl (fail-closed) |
| Live-Verifikation | In der Entwicklungsumgebung gibt es keinen Zugang zu Massive und Alpaca | Die echten Antworten sind **nicht** gegen Live-Endpunkte geprüft. Das machst du mit `make doctor` und `make smoke-massive`. |
| Auth des Dashboards | Keine | Nur lokal (`127.0.0.1`) betreiben |

---

## 6. Offene Entscheidung: Regime-Eingaben

Damit ein Live-Lauf überhaupt handelt, braucht das Regime zwei Zahlen, die Massive nicht liefert: `iv_20d_hv_ratio` (implizite zu realisierter Volatilität) und `tail_risk_score` (0 bis 1). Dafür gibt es drei Wege. Die Wahl ist eine Produktentscheidung, keine technische Frage. Ich habe sie deshalb nicht still festgelegt.

| Option | Beschreibung | Aufwand | Risiko |
|---|---|---|---|
| **A: Eigene Regime-Datei** | Du pflegst pro Tag eine Datei mit `iv_20d_hv_ratio`, `tail_risk_score`, `red_day` aus deiner Quelle. Der Adapter liest sie über den `regime_provider`. | Gering | Die Werte stammen aus deiner Quelle. Der Lauf bleibt deterministisch. |
| **B: Berechnung aus Massive-Historie** | IV aus der ATM-Option (Massive), HV20 aus Tagesbars (Massive-Aggregates). Der Tail-Risk-Score wird als feste, dokumentierte Formel definiert. | Hoch | Die Formel für den Tail-Risk-Score muss fachlich festgelegt und getestet werden. |
| **C: Bei fehlendem Regime bleiben** | Keine Änderung. Live-Läufe zeigen nur die Entscheidungsgründe. | Keiner | Keine Orders, bis A oder B umgesetzt ist. |

Empfehlung für den nächsten Schritt: **A**, um den Paper-Pfad schnell mit echten Orders zu prüfen. Danach **B**, sobald die Tail-Risk-Definition steht.

---

## 7. Fehlerbehebung

Die Meldungen unten stammen aus dem Code. `error:` ist eine einzeilige Meldung mit Exit-Code 1, keine Stacktrace.

| Meldung (Auszug) | Ursache | Abhilfe |
|---|---|---|
| `Massive needs an API key: set MASSIVE_API_KEY in .env` | Kein Key gefunden | `.env` im Repo-Root prüfen, Name exakt `MASSIVE_API_KEY=` (oder alt `POLYGON_API_KEY=`), keine Leerzeichen um `=` |
| `Massive /v2/snapshot/... rejected the request: HTTP 401` | Key abgelehnt | Key neu kopieren, auf Tippfehler und überschüssige Zeichen prüfen |
| `... rejected the request: HTTP 403 NOT_AUTHORIZED` mit `Plan für Produkt <X> fehlt` (oder `auto`: Zeile `data source: ... [massive failed (...)]`) | Der Key ist gültig (403, nicht 401), hat das Produkt X aber nicht oder zu niedrig. Massive vergibt Rechte **pro Produkt**, nicht pro Konto. | Tabelle unten; beim Produkt den genannten Tarif buchen (massive.com/pricing), danach `make doctor` |
| `... HTTP 429` | Rate-Limit | Warten, Lauf wiederholen. Die Retries laufen bereits |
| `Massive has no last trade for SPY (snapshot empty, ...)` | Snapshot leer, typisch nachts oder am Wochenende | Während der Handelszeiten erneut versuchen. Der Adapter rät keinen Kurs |
| `Massive returned no usable option quotes ... (skipped reasons: ...)` | Chain ohne gültige Quotes | Die Klammer nennt die Gründe, z. B. `last_quote` fehlt (Plan) oder Quotes veraltet |
| `Massive returned no point-in-time snapshot` | `--as-of` liegt in der Vergangenheit, Live-Daten sind neuer | Ohne `--as-of` laufen lassen (Standard: jetzt) |
| `--broker alpaca needs real OCC option symbols` | Demo-Daten mit synthetischen Symbolen | `--feed massive` oder `--data <echte Snapshots>` verwenden |
| `Options trading is disabled on the Alpaca paper account` (`ALPACA_OPTIONS_DISABLED`) | Options-Handel im Paper-Konto nicht aktiv | Alpaca: Account → Configure, Options aktivieren |
| `Alpaca paper account is blocked` (`ALPACA_ACCOUNT_BLOCKED`) | Paper-Konto gesperrt | Im Alpaca-Dashboard prüfen |
| `Alpaca paper API returned HTTP 401/403` | Key falsch oder nicht zum Paper-Konto gehörig | Paper-Key und Secret prüfen (nur Paper-Host, Präfix `PK`) |
| Event mit `Reason: ALPACA_HTTP_422_40310000` | Alpaca lehnt die Order ab (Vendor-Code 40310000: Options nicht erlaubt) | Options-Level prüfen; danach mit `--fresh` und neuem State neu starten |
| `Paper state was recorded with broker ... use --fresh or the same --broker.` | State stammt aus einem anderen Broker | `--fresh` oder neue `--state`-Datei nehmen |
| `Paper state cost model differs from this session` | `--fee-per-leg`/`--slippage-bps` weichen vom gespeicherten State ab | Dieselben Werte wie beim ersten Lauf verwenden oder `--fresh` |
| `Vendor transport failure: URLError` | Keine Netzwerkverbindung oder DNS | Internetzugang prüfen; Firewall und Proxy prüfen |
| `error: ... requires ALPACA_PAPER_API_KEY ...` | Alpaca-Keys fehlen | `.env` ergänzen (nur Paper-Keys, Präfix `PK`) |

**Wenn nichts davon passt:** Führe `make doctor` aus und schick die Ausgabe (ohne Keys) an den Entwickler. Die Ausgabe enthält keine Geheimnisse.
