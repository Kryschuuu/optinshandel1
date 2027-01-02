# Changelog

Alle notable Changes werden nach [Keep a Changelog](https://keepachangelog.com/) strukturiert. Die Versionierung folgt Semantic Versioning mit Alpha-Präfix.

## [0.1.0-alpha.16] - 2027-01-02

### Security (Ergebnis des Code-/Sicherheitsaudits, siehe `AUDIT_BERICHT.md`)

- **API-Defaults sicher gemacht.** `OPTINSHANDEL_API_HOST` ist jetzt `127.0.0.1` statt `0.0.0.0` (auch in `.env.example`); `python -m app serve` **verweigert den Start**, wenn ein nicht-lokaler Host ohne Token konfiguriert ist (fail-closed). `docker-compose.yml` publiziert nur noch `127.0.0.1:8000:8000` auf dem Host; das Dockerfile dokumentiert die Grenze.
- **Optionales Token-Gate für die API.** Neues `OPTINSHANDEL_API_TOKEN`: wenn gesetzt, verlangen alle Endpunkte außer `/health`, `/health/ready`, `/metrics` und dem Dashboard-Shell-HTML den Header `X-API-Token` (konstante Zeitvergleich). Das Dashboard fragt das Token einmal pro Browser-Session über den bestehenden Modal-Dialog ab und hält es nur in `sessionStorage`.
- **DoS-Schutz eingebaut.** Neue Middleware: Request-Budget je Client-IP für `/api/*` (Standard 120/min, konfigurierbar über `OPTINSHANDEL_API_RATE_LIMIT_PER_MINUTE`, Antwort `429`) und Obergrenze für Request-Bodies state-verändernder Endpunkte (Standard 1 MB, `OPTINSHANDEL_API_MAX_BODY_BYTES`, Antwort `413`).
- **Security-Header** auf allen Antworten: `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer` und eine same-origin-CSP.
- **`/api/v1/audit/events` paginiert.** Neuer `limit`-Parameter (Standard 200, harter Cap 1000) statt eines unbegrenzten Dumps des gesamten Audit-Logs; `list_events(limit=…)` gibt es jetzt in allen drei Audit-Adaptern (SQLite per SQL-LIMIT, JSONL/Memory per Slice).
- **`/health` verifiziert die Audit-Kette nicht mehr bei jedem Poll.** Die Full-Chain-Prüfung (O(n)) läuft nur noch, wenn sich die Event-Anzahl geändert hat (neue günstige `count()`-Methode je Adapter); eine Manipulation mit unveränderter Anzahl fällt weiterhin beim nächsten Append (Tip-Hash), im Journal-Status oder bei `verify()` auf.
- **Betriebsdaten mit `0600`.** Neues `app.utils.write_private_text`: Paper-State, Bot-Status, Kill-Switch-Datei und Journal-HTML werden atomar mit Restriktionsrechten geschrieben (vorher umask-abhängig `0644`); bestehende Dateien werden per `chmod` nachgezogen.

### Fixed

- **Historischer Alpaca-Import lieferte `no_contracts`.** `option_contracts` fragte `/v2/options/contracts` hart mit `status=active` ab; bereits verfallene Kontrakte sind bei Alpaca jedoch `inactive`, sodass jedes komplett in der Vergangenheit liegende Zeitfenster (z. B. `--start 2024-02-01 --end 2026-01-01`) leer blieb und der Import mit `no_contracts` abbrach. Der Client fragt jetzt beide Statuswerte (`active` + `inactive`, neues Konstanten-Set `CONTRACT_STATUSES`) ab, dedupliziert nach OCC-Symbol und meldet erst dann einen Fehler, wenn beide Antworten leer sind. Regressionstests decken das historische Fenster, die Deduplizierung und die Zurückweisung unbekannter Statuswerte ab; `docs/ALPACA_IMPORT.md` erklärt die Falle.
- **`backtest_2y.py --data-dir` ohne importierte Daten warf einen Traceback** (`FileNotFoundError: Snapshot file not found: var/backtests/data/SPY.json`). Das Skript fängt jetzt fehlende Snapshot-Dateien und ungültige Werte ab und druckt eine einzeilige, auf Deutsch erklärende Fehlermeldung mit dem passenden Import-Befehl; `load_snapshots` nennt zusätzlich, wie die Daten erzeugt werden.
- **`IntentRegistry` ist jetzt thread-sicher** (Lock um `remember`/`get`/`__contains__`/`__len__`): die synchronen API-Endpunkte laufen im Threadpool, das Eviction-Race war theoretisch möglich.

### Changed

- **Ein Black-Scholes-Kern statt drei Kopien** (`app.black_scholes.price_and_delta`): Benchmark, Alpaca-Import (IV-Inversion) und Live-Enrichment (Delta) teilen sich jetzt dieselbe Implementierung; die alten Funktionsnamen bleiben als dünne Wrapper erhalten.
- **CLI-Schlüssel-Flags als veraltet markiert.** `fetch_alpaca_history.py --api-key/--api-secret` gibt eine Warnung aus (Prozessliste/Shell-Historie) und wird in einer künftigen Version entfernt; `.env`/Umgebung sind der dokumentierte Weg.
- **`scripts/backtest_2y.py` validiert Dezimal-Argumente** (`--initial-equity`, `--risk-budget`, `--fee-per-leg`, `--slippage-bps`, `--shock-pct`) mit einzeiliger Fehlermeldung statt `InvalidOperation`-Traceback.
- **Abhängigkeiten:** pytest-Pin auf `>=9.0.3,<10` angehoben (behebt PYSEC-2026-1845); das Dockerfile aktualisiert pip/setuptools vor dem Projekt-Install (behebt PYSEC-2025-49, PYSEC-2026-1918/3447, GHSA-xmj3-9gf7-h52w im Image).
- **CI ergänzt** (`.github/workflows/ci.yml`): ruff + offline pytest auf Python 3.11/3.13 und `pip-audit` je Push/PR; Dependabot für pip, Docker und GitHub Actions. `.dockerignore`: überflüssige `.var`-Zeile entfernt.

### Known limitations (dokumentiert, nicht behoben)

- `JsonlAuditLog` hält alle Events im Speicher (vollständige Kettenverifikation beim Laden); für Langzeit-Bots bleibt der SQLite-Audit-Log (Default bei `bot`/`radar`/`paper`) empfohlen.
- Massive/Polygon verlangt den API-Key im Query-String (Vendor-API-Design); Keys verlassen das System nur HTTPS-gesichert Richtung Vendor-Host und erscheinen nie in Fehlern/Logs.
- Pillow (transitiv über das `pdf`-Extra) hat zum Veröffentlichungsstand keine gefixte Version für CVE-2026-137940; das Extra bleibt optional und die App verarbeitet keine fremden Bilder.

## [0.1.0-alpha.15] - 2027-01-02

### Fixed

- **Kontraktspezifikationen kamen vom falschen Host.** `option_contracts` rief `data.alpaca.markets/v1beta1/options/contracts` auf und bekam bei jedem echten Lauf HTTP 404 — der Datenhost liefert nur Bars und Snapshots. Kontrakte liegen auf der Trading-API (`paper-api.alpaca.markets/v2/options/contracts`). Der Import funktioniert damit erstmals wirklich gegen Alpaca; ein Regressionstest prüft jetzt Host *und* Pfad je Aufruf.
- **`import app.backtest.pdf_report` scheiterte ohne `reportlab`.** Die Diagrammklassen nutzten `mm` bereits bei der Klassendefinition, weshalb das Modul ohne das optionale Paket nicht importierbar war — und `scripts/backtest_2y.py` importiert es unbedingt. Das Layout liegt jetzt in `_pdf_layout.py` (lädt `reportlab` beim Import), die öffentliche Schnittstelle prüft die Verfügbarkeit und meldet `PdfUnavailable`. Damit läuft der Backtest ohne `.[pdf]` durch und schreibt MD/JSON/CSV/SVG; nur das PDF fehlt.

### Changed

- Fehlermeldungen bei HTTP-Fehlern nennen jetzt Host und Pfad (z. B. `Alpaca rejected https://paper-api.alpaca.markets/v2/options/contracts`) plus eine Ursache je Statuscode — 401 falscher Key, 403 fehlender Plan, 404 falscher Host/Endpunkt, 429 zu schnell.

## [0.1.0-alpha.14] - 2027-01-02

### Added

- **Berichts-Archiv**: Jeder Backtest schreibt in ein eigenes Verzeichnis `var/backtests/runs/<Zeitstempel>_<Auflösung>_<Märkte>_<Strategien>_seeds<N>[_<Label>]/` und überschreibt nichts mehr. Namenskollisionen bekommen ein Suffix, `--label` setzt eine eigene Bezeichnung.
- `var/backtests/index.md` und `index.json`: Übersicht aller Läufe (Datum, Kennung, Datenherkunft, Märkte, Trades, Netto-PnL, PBO, Links auf Bericht/PDF), neueste zuerst, nach jedem Lauf automatisch aktualisiert.
- **Kurzfassung** am Anfang jedes Berichts: Prosa statt Tabelle — Umfang des Laufs, Ergebnis (Trades, Netto, beste/schwächste Strategie), Belastbarkeit (PBO, Deflated Sharpe) und Herkunft der Daten. Bei null Trades erklärt sie stattdessen, dass das Gate oder das Zeitfenster die Ursache ist.
- **PDF-Bericht** (`src/app/backtest/pdf_report.py`, optionales Extra `.[pdf]`): Deckblatt, klickbares Inhaltsverzeichnis, Tabellen, Balkendiagramm Netto-PnL je Strategie, Equity-Kurve des besten Laufs und `file://`-Links auf alle Dateien des Laufs. Ohne `reportlab` läuft alles weiter, das PDF wird mit Installationshinweis übersprungen.
- Credentials: Der Alpaca-Import liest jetzt auch die **`.env`** und akzeptiert `ALPACA_PAPER_API_KEY`/`ALPACA_PAPER_API_SECRET` (Repo-Konvention) sowie die `OPTINSHANDEL_`-Varianten; `APCA_*` bleibt die erste Wahl, die Shell hat Vorrang vor der Datei. Das Skript nennt beim Start den Variablennamen, nie den Wert.
- Neue Skript-Optionen `--label` und `--no-pdf`; `--output-dir` ist jetzt das Basisverzeichnis des Archivs (Standard `var/backtests`).

### Changed

- `docs/BACKTEST_2Y.md` beschreibt Archiv, Namensschema, Kurzfassung und PDF; `docs/ALPACA_IMPORT.md` die Reihenfolge der akzeptierten Variablennamen.
- `write_reports` schreibt weiterhin nur MD/JSON/CSV/SVG in ein Zielverzeichnis; das Archiv und das PDF liegen darüber und bleiben einzeln testbar.

## [0.1.0-alpha.13] - 2027-01-02

### Added

- `src/app/data_layer/alpaca_history.py` + `scripts/fetch_alpaca_history.py`: Import **echter** Options-Tagesschlusskurse von Alpaca (Historie ab Februar 2024, kostenloser Basic-Plan) in das bestehende Snapshot-Format. Je Symbol `<SYMBOL>.json` plus `<SYMBOL>.manifest.json` mit Abdeckung und allen Annahmen.
- IV wird per Bisection (80 Iterationen) aus dem Schlusskurs gegen Black-Scholes invertiert; Preise außerhalb des arbitragefreien Bands bleiben `None`, statt einen Wert zu erfinden. Delta stammt aus derselben Rechnung.
- Geld-Brief-Spanne wird modelliert (`min(cap, base + slope·|ln(K/S)|)`, Defaults 0,02/0,30/0,25), weil Alpaca keine historischen Quotes liefert. `vix_level` ist ein ATM-IV-Proxy, `tail_risk_score` ein Operator-Wert — alle drei im Manifest als Annahme markiert.
- Open Interest wahlweise `none` (Standard) oder `current` (aktueller Stand, ausdrücklich **nicht** point-in-time).
- 45 Kalendertage Basiswert-Vorlauf, damit die 20-Tage-Volatilität schon am ersten Snapshot existiert und der Tag nicht `INCOMPLETE` ist.
- `--risk-profile production|no-open-interest` in `scripts/backtest_2y.py`: lockert **ausschließlich** `min_open_interest`, damit Importe ohne historisches Open Interest nicht komplett vom Gate geblockt werden. Das gewählte Profil steht im Bericht.
- Berichte unterscheiden jetzt Herkunft: `data.data_source` (`synthetic`/`imported`), `data.data_dir`, `data.data_assumptions` aus den Manifesten; Kopfhinweis und Abschnitt „Grenzen“ passen sich an. Importierte Berichte sagen klar, dass Spanne und Open Interest nicht echt sind.
- `BacktestSuite.run_split(..., allow_empty=True)`: kurze Datenfenster weisen die fehlende Partition als leer aus (`split.complete = false`), statt den ganzen Lauf abzubrechen.
- 23 Fixture-Tests (`tests/test_alpaca_history.py`, `tests/fixtures/alpaca/`) ohne Netz: Paginierung inkl. symbolweiser Options-Bars, 401/429, fehlende Credentials, maskiertes `repr`, IV-Roundtrip, Spread-Modell, `min-quotes`-Skip, Manifest, Loader-Roundtrip, Gate-Verhalten und ein kompletter Benchmark auf importierten Daten.
- `docs/ALPACA_IMPORT.md`: was Alpaca liefert, was modelliert ist und wo die Grenzen liegen.

### Changed

- `docs/BACKTEST_2Y.md` beschreibt den zweiten Datenweg (Import) neben den synthetischen Ketten.

## [0.1.0-alpha.12] - 2027-01-02

### Added

- Tägliche Snapshots als Standard (520 statt 104): Profit-Ziele und Stops werden jetzt werktäglich geprüft, nicht nur freitags. Verfälle sind auf echte Freitage verankert (kurzfristig Weeklies, danach Monthlies), damit Kontrakte über Snapshots hinweg existieren.
- Monte-Carlo über mehrere unabhängige Marktwelten (`--seeds`, Standard 3) je Markt: Median, 5–95 %-Band, Anteil positiver Welten und schlechtester Fall je Strategie.
- Walk-Forward über aufeinanderfolgende 3-Monats-Fenster nach 6 Monaten Vorlauf: Fenster mit Trades, positive Fenster, Median und schlechtestes Fenster.
- Benchmarks: Buy & Hold (als Verteilung über alle Marktwelten), Cash zum Zins und ein `RandomEntryStrategy`-Zufallseinstieg mit identischer Engine, identischen Kosten und identischer Exit-Regel.
- `src/app/backtest/stats.py`: Sharpe Ratio, Perzentile, Bootstrap-Konfidenzintervall, Schiefe/Kurtosis, **Deflated Sharpe Ratio** (Bailey & López de Prado) und **PBO/CSCV** (Probability of Backtest Overfitting) — ohne Zusatzpakete.
- `AntiOverfittingGuard` wird im Benchmark aufgerufen und meldet Verstöße im Bericht.
- Berichtsabschnitte: Benchmarks, Monte-Carlo, Walk-Forward, Statistik/Multiple Testing inklusive PBO je Markt.
- Neue Skript-Optionen: `--seeds`, `--frequency daily|weekly`, `--no-walk-forward`, `--no-random-baseline`.

### Changed

- Datenprozess realistisch kalibriert: asymmetrische Regime-Wechsel (1,5 %/Woche ruhig → Stress, 15 % zurück) statt 50/50. Ergebnis: ~9 % Stresszeit, ~7,7 % Drift und ~16 % Volatilität p. a. Der bisherige Datensatz erzeugte einen strukturellen Bärenmarkt (Buy & Hold in allen Märkten −15 % bis −26 %) und damit verzerrte Strategievergleiche.
- Expirations-Ladder halbiert die Quotes je Snapshot (Smile, Skew und Liquidität unverändert), Laufzeit des Referenzlaufs ca. 70 Sekunden; Marktwelten werden nach Gebrauch freigegeben (Speicherbedarf ~1,5 GB statt >3 GB).
- `docs/BACKTEST_2Y.md` beschreibt Auflösung, Robustheits-Schichten, Statistik und die neuen Kennzahlen.

### Fixed

- Deflated Sharpe wurde während der Schleife berechnet, als noch nicht alle Varianten bekannt waren; die Statistik läuft jetzt in einem zweiten Durchlauf über alle Versuche.

## [0.1.0-alpha.11] - 2027-01-02

### Added

- Buch-Strategie-Regelwerk aus 5 PDFs: `docs/BOOK_STRATEGY_RULEBOOK.md` + `docs/strategy_rulebook.json` (Buchwerte mit Kapitelangabe, `[NICHT DEFINIERT]`-Markierungen, Pseudo-Code).
- 14 neue deterministische Strategien (`weekly14`, `weekly14friday`, `setforget100`, `monthlyetf`, `smallaccount`, `coveredcall`, `wheelput`, `kaching`, `kachingspread`, `amp122book`, `royalbullput`, `royalbearcall`, `royalbullcall`, `royalbearput`) + `book_rules.py`-Helfer; Tests in `tests/test_book_strategies.py`.
- 2-Jahres-Backtest: `scripts/backtest_2y.py` bzw. `make backtest-2y` rechnet 17 Strategien × 3 Märkte über 104 Wochen in sieben Varianten (Baseline, Exit-Vergleich, ohne Kosten, Train/Test, zwei Stresstests) und schreibt `summary.md`, `summary.json`, `trades.csv` sowie Equity-Kurven nach `var/backtests/backtest_2y/`.
- `src/app/backtest/benchmark.py`: deterministische, dokumentierte Benchmark-Daten (zwei Regime, Black-Scholes-Ketten mit Smile, Bid/Ask, Liquidität) im produktiven `MarketSnapshot`-Format; optional als JSON sicherbar und wieder einlesbar.
- Auswertung je Lauf: Regime-Analyse nach Entry-Regime, Monats-PnL, Zählung aller Skip- und Risk-Gate-Gründe, Exit-Gründe.
- `docs/BACKTEST_2Y.md`: Vorgehen, Marktwahl, Datenmodell, Varianten, Kennzahlen, Ergebnisse, Grenzen und Anleitung für echte historische Daten.

### Changed

- `BacktestEngine` kennt `exit_policy="hold_until_exit"`: hält die Campaign und schließt nach Profit-Ziel (`intent.profit_target_pct`), Stop-Loss (`intent.max_loss`), Verfall oder Halte-Cap; `exit_reason` wird je Trade ausgewiesen. Default bleibt `next_quote` (bisheriges Verhalten).
- `BacktestSuite` reicht `exit_policy`, `stop_loss_pct`, `close_at_expiry_dte` und `max_holding_bars` durch.
- `docs/BACKTESTING.md` um Abschnitt zur Exit-Policy erweitert, `docs/README.md` und README verlinken den 2-Jahres-Backtest.

### Fixed

- `royalbearput` und `royalbullcall` kauften das entfernte statt des nahen Legs und wurden dadurch zu Netto-Credits; die Debit-Spreads sind jetzt korrekt konstruiert (Regressionstest ergänzt). Gefunden durch den 2-Jahres-Backtest.

## [0.1.0-alpha.10] - 2027-01-01

### Added

- Trading-Journal: `make journal` / `python -m app journal` (HTML mit Grafiken, CSV, Notizen), `GET /journal` (optional selbstaktualisierend), `GET /journal.csv`, automatisches Schreiben durch `bot`/`radar` (`OPTINSHANDEL_JOURNAL_PATH`, `OPTINSHANDEL_JOURNAL_AUTO`).
- Terminal-Monitor für den laufenden Bot/Radar: `python -m app tui --live` (`make tui-live`).
- `make help`; Dashboard-Links zum Journal und zum Markt-Radar.
- Handelsbuch speichert Basiswert, Legs, Menge, maximalen Verlust und Ausstiegsgrund.
- Dokumentation: Glossar, Befehlsübersicht, Dashboard/TUI, Journal, Dokumentationsindex.

### Changed

- Anleitung und README neu geschrieben; alle übrigen Dokumente auf den aktuellen Stand gebracht.

### Fixed

- Die API übernimmt einen Kill-Switch, der außerhalb des Dashboards aufgehoben wurde.
- Doku-Verweise auf entfernte Funktionen (Fractional Kelly) entfernt.

## [0.1.0-alpha.9] - 2027-01-01

### Added

- `radar` (`make radar`, `radar-fresh`, `radar-watch`): beobachtet Forex, Krypto, Aktien, Indizes und Rohstoffe, meldet Signale und durchsucht ETFs nach Put-Spreads. Höchstens eine Paper-Position.
- Dashboard-Abschnitt „Markt-Radar“ und `GET /api/v1/radar`.

### Changed

- `bot` folgt dem Symbol einer offenen Position, auch wenn sie vom Radar stammt.

### Fixed

- Tests lasen und beschädigten die echte Session in `var/` (Fehlschlag nach `make bot`).

## [0.1.0-alpha.8] - 2027-01-01

### Added

- `bot` (`make bot`, `make bot-fresh`): fortlaufender Paper-Handel mit Live-Daten.
- Strategie `putspread` (begrenzter Verlust, für kleine Konten).
- Einstellungen `OPTINSHANDEL_PAPER_*` für Startkapital, Symbol, Intervall u. a.
- Delta und IV/HV werden für den Bot berechnet; Tail-Risk gibt der Betreiber vor.
- Dashboard: Bot-Status, USD, Hinweis bei abweichendem Startkapital. Kill-Switch stoppt den Bot.
- `doctor` zeigt die im Massive-Plan offenen Märkte (Crypto, Currencies, Stocks, Indices).

### Changed

- Paper-Standard: 10000 USD Startkapital, Strategie `putspread` (`paper`, `tui`, Make-Targets). Alte Sessions mit anderem Kapital: `--fresh`.
- Beispieldaten und Demo enthalten einen zweiten Put für den Spread.

### Fixed

- Dashboard: Drawdown wurde um Faktor 100 zu klein angezeigt; Akzentfarben der P&L-Karten.
- Paper: verfallene Positionen werden abgerechnet; Spread-Exits scheitern nicht am Kapitaleinsatz.

## [0.1.0-alpha.7] - 2027-01-01

### Fixed

- **Sugra:** Kurs, Verfallstage und Optionskette liefen auf geratenen Pfaden (HTTP 404). Jetzt die dokumentierten `/api/v2/quotes/...`-Endpunkte. VIX über `^VIX`-Kurs mit Fallback auf die Cboe-Übersicht.
- **Doppelte Orders:** Angenommene, noch nicht ausgeführte Entry-Orders wurden vergessen; jeder weitere Snapshot sendete eine neue Order.
- **Exit-Orders:** Abgelehntes Reprice, `replaced`, Teil-Fill und Resume führen nicht mehr zu zweiten Close-Orders oder Buchungen zu Modellpreisen.
- **Alpaca:** weitere Status (`pending_cancel`, `done_for_day` u. a.) gelten als aktiv statt als Fehler.
- **Risk-Gate:** `STALE_QUOTE` prüft nur die gehandelten Legs; ein alter Quote irgendwo in der Kette blockierte jeden Trade.
- **Massive:** Während des Abrufs gestempelte Daten werden bei Live-Anfragen nicht mehr verworfen; Transportfehler beim VIX brechen den Snapshot nicht ab; ungültiges OCC-Datum überspringt nur den Kontrakt.
- **Rotation:** Ungültige Vendor-Werte rotieren zur nächsten Quelle.
- **Yahoo:** Kurszeit aus Minutenkerzen statt Tagesbeginn; `doctor` prüft Kette und VIX; Deprecation-Warnungen aus `yfinance` ausgeblendet; Fehlermeldung nennt den Python-Interpreter.
- **Config:** leere Umgebungswerte (`NAME=`) führen nicht mehr zum Absturz.
- `paper`: `campaign_step` wird an Strategien übergeben. `make install` installiert auch `yfinance`.

### Changed

- `make` nutzt zuerst das **aktive** virtualenv, dann `.venv` im Repo (vorher umgekehrt: `make doctor` und `python -m app doctor` konnten verschiedene Pakete sehen).
- `doctor` zählt eine nicht nutzbare einzelne Quelle (z. B. Massive-Plan ohne Rechte) nicht mehr als Problem, solange eine andere Quelle funktioniert.

### Known limits

- Sugra war zum Zeitpunkt des Releases nicht gegen die Live-API verifiziert.
- `amp122` (5 Legs) ist mit Alpaca (max. 4 Legs) nicht handelbar.

## [0.1.0-alpha.6] - 2026-12-30

### Added

- **Datenquellen-Rotation `--feed auto`.** Quellen werden pro Anfrage in der Reihenfolge `OPTINSHANDEL_DATA_PROVIDER_ORDER` (Standard `massive,sugra,yahoo`) probiert; die erste erfolgreiche Quelle liefert den Snapshot. Rotiert wird bei Entitlement- (403), Auth- (401), Rate-Limit- (429), Server-, Transport- und Schemafehlern sowie bei leeren Ketten. Nicht rotiert wird bei `ValueError` (Eingabefehler) und bei `None` (Anfrage bleibt auf einer Quelle, damit Point-in-time nicht gemischt wird). Ein Snapshot stammt immer aus **einer** Quelle.
- **Cooldown** (`OPTINSHANDEL_PROVIDER_COOLDOWN_SECONDS`, Standard 300): eine gescheiterte Quelle wird für diese Zeit übersprungen. Das schont Kontingente, z. B. Sugra Free mit 50 Anfragen pro Tag.
- **Sugra-Adapter** (`app.data_layer.sugra`, Schlüssel `SUGRA_API_KEY`, `x-api-key`-Header). Die Endpunkte für Kurs, Verfallstage und Optionskette sind **nicht gegen eine echte Antwort verifiziert**; sie stehen in konstanten `PATH_*`-Werten. Jede Abweichung im Antwortschema endet mit `sugra_schema_*` und rotiert weiter, statt einen Wert zu schätzen. Dokumentiert belegt sind der `data`/`meta`-Umschlag, `meta.data_time` und `/api/v1/cboe/volatility` für den VIX.
- **Yahoo-Finance-Adapter** (`app.data_layer.yahoo`, ohne Key, optional über `pip install -e .[yahoo]`). Nur live, meist 15–20 Min. verzögert, ohne Greeks. Historische `as_of`-Anfragen werden abgelehnt (`yahoo_live_only`), nicht zurückdatiert.
- **Gemeinsamer Snapshot-Aufbau** (`app.data_layer.snapshot_builder`) für Sugra und Yahoo: gleiche Regime-Semantik wie Massive, `INCOMPLETE` bei fehlenden IV/HV- und Tail-Risk-Feldern.
- **`doctor` prüft jede Quelle** in Rotationsreihenfolge. Quellen ohne Key werden als `übersprungen` gezeigt, nicht als Fehler. Am Ende steht, welche Quelle für das Symbol vollständig nutzbar ist.
- **Herkunftszeile** bei `paper --feed auto`: `data source: <quelle> [massive failed (MASSIVE_HTTP_403_NOT_AUTHORIZED); ...]` auf stderr.
- Tests: `tests/test_failover_sources.py` (Rotation, Cooldown, Eingabefehler nicht rotiert, Sugra-Header-Key und Schemafehler, Yahoo-Mapping und Live-Grenze, Factory, CLI).

### Changed

- Die Test-Umgebung setzt standardmäßig `OPTINSHANDEL_DATA_PROVIDER_ORDER=massive`, damit kein Test ungewollt Yahoo oder Sugra erreicht.
- `OPTINSHANDEL_DATA_ADAPTER=auto` ist als Option dokumentiert.

### Known limits

- Sugra-Endpunkte und -Felder sind nicht gegen die Live-API verifiziert. Der Free-Key (50 Anfragen/Tag) reicht für einen ersten Test von `python -m app doctor`.
- Yahoo ist inoffiziell, ohne SLA, und liefert verzögerte Daten. Es ist die letzte Stufe, kein Ersatz für eine lizenzierte Echtzeitquelle.
- Die Standardreihenfolge enthält Massive. Ohne Massive-Key und Sugra-Key fällt die Rotation auf Yahoo (falls `yfinance` installiert ist) und sonst auf eine klare Fehlermeldung zurück.
- Live-Verifikation gegen alle drei Quellen steht aus (keine Netzwerkverbindung zu den Anbietern in der Entwicklungsumgebung).

### Tests

- `pytest`: 233 passed, 2 skipped (Live-Smoke ohne Keys). Ruff: sauber.

## [0.1.0-alpha.5] - 2026-12-30

### Changed

- **Polygon.io heißt jetzt Massive** (`https://api.massive.com`). Code, Doku und Konfiguration verwenden `massive`: Modul `app.data_layer.massive` (`MassiveMarketDataAdapter`, `MassiveDataError`), CLI `--feed massive`, `OPTINSHANDEL_DATA_ADAPTER=massive`, Key `MASSIVE_API_KEY`, Make-Ziel `smoke-massive`. Die alten Namen funktionieren weiter: `POLYGON_API_KEY`, `OPTINSHANDEL_POLYGON_BASE_URL`, `--feed polygon`, `app.data_layer.polygon` (Alias-Modul). Der Host `api.polygon.io` bleibt zulässig.
- `.env.example`: `OPTINSHANDEL_MASSIVE_BASE_URL=https://api.massive.com` statt des alten Polygon-Hosts; Secret-Namen dokumentiert, keine Werte.
- Die Paper-Ausgabe schreibt am Ende eine Entscheidungszeile auf stderr (`paper decisions: <action>/<grund>=<anzahl>`). Ein Lauf ohne Order wegen unvollständigem Regime bekommt zusätzlich einen Hinweis, dass dies das fail-closed-Verhalten ist.
- Tests sind hermetisch: `tests/conftest.py` schaltet die `.env` des Entwicklers ab und entfernt Vendor-Keys aus der Shell. Tests, die die `.env` lesen, übergeben den Pfad explizit.

### Added

- **`python -m app doctor [--symbol SPY]`** (`make doctor`): read-only Preflight. Prüft je Massive-Endpunkt (Stocks-Snapshot, `I:VIX` über Indices, Options-Chain) und den Alpaca-Paper-Account; meldet pro Zeile `OK` oder den Fehlergrund; Exit 1 bei Problemen. Keys werden nie ausgegeben.
- `MassiveMarketDataAdapter.probe(symbol)` liefert die Ergebnisse der Endpunkt-Prüfung als `EndpointProbe`.
- Dokumentation: [docs/ANLEITUNG.md](docs/ANLEITUNG.md) mit Dashboard-Start, erstem Live-Paper-Lauf mit echten Daten, Backtests mit historischen Snapshot-Dateien, ehrlicher Grenzliste und Fehlerbehebung.
- `.env` wird auch gelesen, wenn ein Befehl aus einem Unterordner startet (Repo-Root-`.env` zusätzlich zum aktuellen Verzeichnis).

### Fixed

- **Massive-Adapter gegen die dokumentierten Antwortformate korrigiert.** Vorher erwartete der Underlying-Abruf ein `results.last`-Objekt; Massive liefert `ticker.lastTrade.p` (Preis) und `ticker.lastTrade.t` (Nanosekunden). Der Abruf brach deshalb nach jedem HTTP 200 ab.
- **VIX-Endpunkt**: `/v2/snapshot/locale/us/markets/indices/tickers/VIX` ist nicht der Index-Endpunkt. Verwendet wird jetzt `GET /v3/snapshot/indices?ticker=I:VIX` (`value`, `last_updated` in Nanosekunden). Ein fehlender Index-Plan ist best-effort: das Regime wird `UNKNOWN`, der Grund steht in `regime.metadata.vix_unavailable_reason`, der Lauf bricht nicht ab.
- **Fehlermeldungen wurden unbrauchbar**: `Vendor rejected the request` nannte weder Endpunkt noch Grund. Jetzt: `Massive <endpunkt> rejected the request: HTTP <status> <STATUS-TOKEN>` mit Hinweis je Status (401 Key, 403 Plan, 429 Limit). Reason-Code `MASSIVE_HTTP_<status>[_<TOKEN>]`. Der Transport übernimmt zusätzlich das maschinelle `status`-Token der Antwort (`HttpError.vendor_status`), nie Freitext.
- **Leere Options-Chain** nennt jetzt die häufigsten Überspring-Gründe.
- **403 NOT_AUTHORIZED ist jetzt produktgenau erklärt.** Massive vergibt Rechte pro Produkt (Stocks, Options, Indices). Die Meldung nennt das Produkt des Endpunkts und den Mindest-Tarif. Ein gültiger Key mit Basic-Tarif bekommt auf Snapshots und VIX genau diese Antwort; das ist keine Codestörung.
- **VIX-404 bricht den Snapshot nicht mehr still ab.** Bisher ließ `_vix()` ein 404 nach oben durch, und `get_snapshot()` gab dann `None` zurück (sah aus wie „Ticker unbekannt“). Jetzt ist das Regime `UNKNOWN` mit Grund `vix_not_found`.
- **Fehlende Felder werden ehrlich gemeldet.** Ein Plan ohne `lastTrade` (Stocks unter Developer) und ohne `last_quote` (Options unter Advanced) war bisher als „Markt geschlossen“ bzw. als allgemeiner Quote-Fehler beschrieben. `doctor` markiert den Options-Endpunkt jetzt als Fehler, wenn alle Kontrakte ohne Quotes kommen.
- **Makefile** findet die `.venv` über den absoluten Pfad des Repos (vorher `make smoke-*` relativ zum Arbeitsverzeichnis, Fehler 127). Ohne `.venv` wird die aktive Umgebung oder `python3` genutzt.
- **Fixtures** `tests/fixtures/massive_*.json` (vorher `polygon_*.json`) entsprechen den dokumentierten Formaten. Die alten Fixtures verwendeten erfundene Felder, die Tests bestätigten also nur das falsche Format.
- Die `.env` mit `MASSIVE_API_KEY` (oder dem alten Namen) wird gelesen; `repr` des Settings-Objekts bleibt maskiert.

### Known limits (not fixed in this release)

- Massive liefert kein `iv_20d_hv_ratio` und keinen `tail_risk_score`. Die eingebauten Strategien handeln deshalb im Live-Paper-Lauf **nicht** (`MISSING_OR_INCOMPLETE_REGIME`). Die Entscheidung über die Regime-Quelle steht aus, siehe [docs/ANLEITUNG.md](docs/ANLEITUNG.md).
- Der Kill-Switch im Dashboard wirkt nur auf den API-Prozess und stoppt keinen `paper`-Lauf. Offen, siehe Anleitung Abschnitt 5.
- Kein Downloader für historische Massive-Daten; Backtests laufen auf Snapshot-Dateien.
- Live-Verifikation gegen Massive und Alpaca Paper steht aus (keine Netzwerkverbindung und keine Keys in der Entwicklungsumgebung). `make doctor` und `make smoke-massive` sind dafür vorgesehen.

### Tests

- `pytest`: 206 passed, 2 skipped (Live-Smoke ohne Keys). Ruff: `All checks passed`.
- Neu: `tests/test_massive_adapter.py` (Mapping gegen Fixtures, Fehlercodes 401/403, VIX best-effort, Host-Allowlist, Legacy-Env, `.env`-Pfad, `probe()`), `tests/test_massive_cli.py` (Key-Fehler einzeilig, Legacy-Feed, `doctor` mit und ohne Key, Entscheidungszeile).

## [0.1.0-alpha.4] - 2026-12-30

GUI-/Dashboard-Release: überarbeitetes, responsives Layout und erweitertes Session-Read-Modell. Suite nach dem Release: **178 passed, 2 skipped** (Live-Smoke ohne Keys), `ruff check src tests` sauber.

### Added

- **Neues Dashboard-Layout** (`src/app/api/dashboard.html`): Sidebar mit Bereichsnavigation und permanentem Kill-Switch-Panel, sticky Topbar mit Verbindungsstatus, Auto-Refresh (5/15/30 s, abschaltbar) und manuellem Reload, sechs KPI-Karten, Tabellen für offene Positionen (Mark-to-Market) und geschlossene Trades, filterbarer Decision-Event-Feed (Volltextsuche + Status-Select), Audit-/Health-Panel mit Kettenstatus und Hash-Präfix, Toast-Meldungen sowie modale Kill-Switch-Dialoge (Aktivierung mit Grund, Reset nur mit exakt `MANUAL_RESET`). Lade-/Fehlerzustände werden als Banner angezeigt; responsives Layout für schmale Viewports, Skip-Link und ARIA-Attribute.
- **Interaktive Equity-Kurve**: SVG-Flächen-/Liniendiagramm mit Gitternetz, Endpunkt-Markierung und Hover-Tooltip (Equity, Zeitstempel, Drawdown) sowie Start/Aktuell/Veränderung/Minimum/Maximum in der Fußzeile.
- **Erweitertes Read-Modell** (`GET /api/v1/paper/session`): zusätzliche Felder `risk_budget`, `peak_equity`, `max_drawdown_pct` (Maximum aus der Equity-Kurve), `total_fees`, `total_slippage` und `trade_count`; ungültige Zusatzwerte degradieren definiert auf `0`.

### Changed

- Doku synchronisiert: README (Abschnitt 3 und Version), `docs/API.md` (neuer Abschnitt „Dashboard" und erweiterte Session-Felder), `docs/RUNBOOK.md` (Dashboard-Beobachtung und Kill-Switch), `docs/ADAPTERS.md` (Stand).
- Versionierung auf `0.1.0-alpha.4` in `VERSION`, `pyproject.toml`, `src/app/__init__.py`, README und `docs/ADAPTERS.md`.

### Fixed

- **Versionsdrift**: `app.__version__` und damit `/health` sowie `/metrics` meldeten noch `0.1.0-alpha.2`, obwohl `VERSION`/README `0.1.0-alpha.3` nannten. Ein neuer Test sichert die Konsistenz aller Release-Artefakte.
- **GUI-Robustheit**: Die doppelte DOM-ID `events` (Section und Event-Liste) löschte beim Rendern die eigenen Filter-Controls; die Liste trägt jetzt `id="events-list"`. `svgEl` hat einen Default für `attrs`, nicht-numerische Equity-Punkte werden herausgefiltert, und das Fehlerbanner für unlesbare Session-States wird nicht mehr direkt überschrieben.

### Tests

- Drei neue Tests für eindeutige DOM-IDs, gültige Inline-JS-Syntax (`node --check`, falls Node verfügbar), XSS-sicheres Rendern ohne `innerHTML`, erweitertes Session-Read-Modell und Versionskonsistenz. Gesamt: 178 passed, 2 skipped; `ruff check src tests` sauber.

## [0.1.0-alpha.3] - 2026-12-30

Fehlerbehebungs-/Härtungs-Release auf Basis eines Code-Audits: Jeder Fix ist durch einen eigenen, isoliert lauffähigen Test abgesichert. Suite nach dem Release: **175 passed, 2 skipped** (Live-Smoke ohne Keys), Coverage **89 %**.

### Fixed

- **Single-Leg-`position_intent`** (`alpaca_paper.py`): Ein-Bein-Orders (auch BUY-to-close) senden jetzt korrekt `position_intent=open_to_close` (bzw. `sell_to_open`/`buy_to_close`); Multi-Leg-Spreads bleiben `mleg`.
- **Order-Timeout** (`alpaca_paper.py`): `submit_order` akzeptiert `timeout_seconds` und nutzt konfigurierte Timeouts statt eines festen 5-s-Werts (`BrokerTimeout` trägt weiterhin die stabile Client-Order-ID).
- **Risk-Gate-Frische gegen Entscheidungszeitpunkt**: `TradeIntent.evaluated_at` (optional) ist Referenz für Frische- und Expiry-Prüfung (`STALE_*`, `INTENT_EXPIRED`); ohne das Feld gilt `max(created_at, Snapshot-Zeit)`. Ein mit alten Daten gebauter Intent wird beim späteren Gate-Lauf fail-closed abgelehnt, nicht mehr ALLOW.
- **State-Restore-Härtung** (`paper_session.py`, `kill_switch.py`): `restore_state` lehnt abweichende Mandatswerte (`account_id`, `initial_equity`, `risk_budget`, `base_quantity`) und nicht-finite Dezimalwerte ab; ein persistierter aktiver Kill-Switch wird reaktiviert (`KillSwitch.restore`), inkl. Legacy-Fallback über `metadata.kill_switch_active`.
- **Teilfills nicht mehr als Schluss gebucht** (`paper_session.py`): Ein Exit mit `PARTIALLY_FILLED` (oder „FILLED" ohne vollständige Fills) hält die Position und Working-Order offen — kein Modell-Preis-Buchung, keine Doppel-Order; der vollständige Fill schließt die Position genau einmal.
- **Polygon-Zeitstempel exakt** (`polygon.py`): ns/ms-Konvertierung jetzt über reine Integer-/Decimal-Arithmetik ohne Float-Roundtrip; Sub-Mikrosekunden werden getrunken, nie aufgerundet.
- **`max_trade_risk_amount` konfigurierbar** (`config.py`): das dokumentierte absolute Trade-Limit war über `Settings`/`risk_config()` nicht erreichbar; jetzt über `OPTINSHANDEL_RISK_MAX_TRADE_RISK_AMOUNT` (validiert `gt 0`).
- **Dashboard-Endpoint robust** (`api/main.py`): nicht-numerische `fee_per_leg`/`slippage_bps` in einem State-File führen zu einem definierten Fallback (0) statt HTTP 500.
- **Bounded Intent-Registry** (`execution_engine/engine.py`, `alpaca_paper.py`): `_intents`-Speicher evictet älteste Einträge (Cap 512) — kein ungebundenes Wachstum mehr in Langläufen; Fehlende Intents nach Restart melden weiter `FILL_MAPPING_REQUIRES_INTENT`.
- **404-Erkennung über `status_code`** (`alpaca_paper.py`): Not-Found-Behandlung nutzt den strukturierten HTTP-Status statt String-Matching auf `"HTTP 404"` in der Meldung.
- **Audit-Append O(1)** (`jsonl.py`, `sqlite.py`): Appends prüfen nur noch Chain-Tip-Linkage + Event-Hash; das komplette Re-Verifizieren aller Events (JSONL) bzw. Re-Laden und Re-Verifizieren aller Zeilen (SQLite) pro Append war O(n²). `verify()` bleibt als explizite Vollprüfung.
- **Backtest-Kampagnen-Semantik** (`backtest/engine.py`): `campaign_step` wird jetzt je geöffnetem Ticket weitergezählt (Stage-Limits wie `CAMPAIGN_STAGE_LIMIT` greifen), und Daily P&L wird pro Kalendertag statt pro Event zurückgesetzt, so dass `DAILY_LOSS_LIMIT` im Backtest wirksam ist.
- **TUI-Reset doppelt bestätigt und auditiert** (`tui.py`): Reset (`r`) erfordert eine zweite Bestätigung, wird als `session.manual_reset` auditiert; Kill-Switch-Aktivierung/-Reset aus der TUI werden als `kill_switch.activated`/`kill_switch.reset` auditiert (wie die API).
- **CLI-Validierung** (`cli.py`): `backtest`, `shadow`, `worker`, `paper` und `tui` validieren alle numerischen Argumente (`--initial-equity`, `--risk-budget`, `--base-quantity`, `--slippage-bps`, `--fee-per-leg`, `--stress-shock-pct`, `--interval`) auf endlich/gewünschte Minima und melden Verletzungen als einzeilige `error:`-Meldung ohne Traceback.

### Removed

- Toter Code ohne Produktionsaufrufer entfernt (jeweils mit Tests/Doku): `AlertDispatcher`/`AlertSink`/`WebhookAlertSink`/`LoggingAlertSink` (entfernt auch die SSRF-Prüflast unbevalidierter Webhook-URLs), `ShadowWorker` (`app/worker.py`), `ProfitTargetPlanner` (`execution_engine/gtc.py`), `fractional_kelly_sizer`/`size_position` (`risk_gate/sizing.py`), `reload_settings` (`config.py`). Alerting läuft in Alpha über Dashboard, `/health*`, `/metrics` und Audit-Events; GTC-Exit-Intents erzeugt die PaperSession selbst.

### Changed

- Doku bereinigt und synchron gehalten: README (Architektur-Diagramm/Modul-Tabelle, Risk-Gate-Frische via `evaluated_at`, TUI-Reset-Semantik, Partfill-/Resume-Verhalten), `docs/ARCHITECTURE.md`, `docs/ADAPTERS.md` (Alerts), `docs/STRATEGIES.md` (65-%-GTC-Exit), `docs/BACKTESTING.md` (Daily P&L pro Kalendertag, `campaign_step`), `docs/RISK_GATE.md`, `docs/RUNBOOK.md` (Promotion-Kriterien stehen im README Abschnitt 9), `docs/ASSUMPTIONS_AND_RISKS.md`, `docs/INCIDENT_RESPONSE.md`, `.env.example` (neues optionales Risk-Limit).
- Versionierung auf `0.1.0-alpha.3` (README, `docs/ADAPTERS.md`, `pyproject.toml`, `VERSION`); Changelog-Korrektur: die alpha.2-Suite hatte 148 passed (nicht 150).

### Tests

- 27 neue bzw. angepasste Tests je Fix (Timeout, `position_intent`, Frische/Expiry, Restore/Kill-Switch, Teilfills, ns-Timestamps, Risk-Limit-Wiring, Dashboard-500, Intent-Registry-Eviction, 404-Statuscode, Audit-O(1) + Tamper-Checks, Campaign-Step/Daily-PnL, TUI-Bestätigung/Audit, CLI-Validierung). Gesamt: 175 passed, 2 skipped; `ruff check src tests` sauber.

## [0.1.0-alpha.2] - 2026-12-30

### Added

- **Polygon-Datenadapter** (`PolygonMarketDataAdapter`, `OPTINSHANDEL_DATA_ADAPTER=polygon`, `paper --feed polygon`): Options-Snapshot-Chain (`/v3/snapshot/options`, Pagination über `next_url` nur auf dem konfigurierten Host), Underlying-Quote, VIX-Regime. Mapping Vendor → `OptionQuote`/`MarketRegime` mit Decimal aus Strings; fehlende Felder bleiben `None`; fehlerhafte Kontrakte werden gezählt (`last_diagnostics.skipped_quote_reasons`), nie erfunden.
- **Point-in-time-Schutz**: Quotes/Underlying/VIX mit Zeitstempel nach `as_of` werden verworfen; ein Snapshot mit neuerem Live-Stand für ein historisches `as_of` liefert `None` (fail-closed). Zusätzlich läuft jeder Snapshot durch `PointInTimeCache`.
- **Vendor-Transport** (`app.vendor_transport`): injizierbarer HTTP-Transport (Stdlib `urllib`), Timeouts, Retries mit exponentiellem Backoff auf 429/5xx/Transportfehler, keine Secrets in Fehlermeldungen, Cross-Host-Redirects werden verweigert.
- **Broker-Paper-Adapter `AlpacaPaperBrokerAdapter`** (`OPTINSHANDEL_BROKER_ADAPTER=alpaca`, `paper --broker alpaca`): `submit_order`, `get_order`, `cancel_order`, `reprice_order` über die Alpaca-Paper-REST-API; einfache Limit-Orders und `mleg`-Spreads (Netto-Limit pro Aktie, GCD-`ratio_qty`); stabile `client_order_id` aus dem Idempotency-Key (`opt1-` + SHA-256); Reconcile über `get_order` und `client_order_id`.
- **Harte Paper-Riegel**: nur `https://paper-api.alpaca.markets`, nur `PK`-Keys, Prüfung vor jedem HTTP-Aufruf; `paper_mode=True` ist fest.
- **Factories**: `create_market_data_adapter` (`mock`, `polygon`; übrige Namen → `UnconfiguredMarketDataAdapter` mit actionable Fehler) und `create_broker_adapter` (`sandbox`/`mock` Default, `alpaca`/`alpaca_paper`; ohne Keys `BrokerNotConfigured`).
- **PaperSession-Kostenmodell**: `fee_per_leg` (Entry und Exit) und `slippage_bps` (Defaults `0`); CLI `--fee-per-leg`, `--slippage-bps`; Report-Metadaten `fees_modeled`, `slippage_modeled`, `total_fees_modeled`, `total_slippage_modeled` sind dynamisch.
- **Margin-Näherung**: `margin_used` = Summe `max_loss` offener Positionen (`margin_basis=ALPHA_MAX_LOSS_APPROXIMATION`), im Report mit expliziter Alpha-Grenze.
- **GTC-Exit über Reprice**: Wenn der Broker `supports_reprice` meldet, wird ein offener GTC-Exit über `ExecutionEngine.reprice` (RiskGate + Audit, PAPER-only) angepasst; sonst fresh Limit-Intent (nie Market). Fallback ist im Report dokumentiert (`gtc_exit_fallback`).
- **Read-only Endpunkt** `GET /api/v1/paper/session` aus dem persistierten State.
- **Dashboard** `GET /`: Session-Status, offene Positionen mit Mark-to-Market, Events/Audit, Equity-Sparkline (SVG ohne Libraries), Kill-Switch-Buttons mit `MANUAL_RESET`-Bestätigung. Nur relative URLs.
- **CLI**: `paper --broker sandbox|alpaca`, `--feed mock|polygon`, `--symbol`, `--as-of`, `--fee-per-leg`, `--slippage-bps`.
- **Make-Targets**: `paper-costs`, `smoke-live`, `smoke-polygon`, `smoke-alpaca-paper` (env-gated, read-only).
- **Tests**: 45 neue Tests (Polygon-Mapping gegen JSON-Fixtures, Alpaca-Guards/Idempotency/Timeout/Reprice gegen Fake-Transport, Fee-/Slippage-/Margin-Handrechnung, Kill-Switch blockiert Exits, Dashboard/API/CLI-Fehlerpfade, `.env.example` ohne Werte).

### Changed

- `SandboxBrokerAdapter.supports_reprice = False` (explizit); der Sandbox-Broker ist unverändert paper-only.
- Im Sandbox-Modus wird modellierte Slippage auf die Limit-Preise angewendet; externe Broker-Fills werden 1:1 übernommen (realisierte Slippage = Limit − Fill).
- `.env.example`: Adapter-Schalter, Vendor-Timeouts und Secret-**Namen** (ohne Werte) ergänzt; `OPTINSHANDEL_BROKER_ADAPTER` nennt `sandbox` als Default.
- `PaperSession` Zustandsformat `version=1` mit Kosten-, Margin- und Reprice-Feldern; Resume mit abweichender Strategie/Konfiguration wird abgelehnt.

### Fixed

- **Alpaca-Diagnose (kein Handel trotz Key)**: Ursachen waren (1) synthetische Demo-Symbole (`ABC_20260821_P100`) wurden an Alpaca gesendet, (2) HTTP-Status und numerischer Alpaca-Code (z. B. `40310000`) gingen verloren, (3) fehlgeschlagene Snapshots (`ERROR`) wurden als verarbeitet markiert und beim Resume übersprungen, (4) Netzwerkfehler erzeugten Tracebacks.
- Lokale Symbolprüfung vor jedem HTTP-Call (`INVALID_OPTION_SYMBOL`): nur OCC-Format `^[A-Z]{1,6}\d{6}[CP]\d{8}$`, ganzzahlige Kontrakte. Demo-Snapshots werden für `--broker alpaca` abgelehnt, bevor ein Netzwerkzugriff stattfindet.
- Fehlercodes sichtbar: `AlpacaOrderError` trägt `error_code` (`ALPACA_HTTP_<status>[_<vendor_code>]`, `ALPACA_OPTIONS_DISABLED`, `ALPACA_ACCOUNT_BLOCKED`), HTTP-Status und numerischen Vendor-Code (`HttpError.vendor_code`, nur numerisch, nie Freitext). Event-Details enden mit `Reason: <code>`.
- Fehlerhafte Snapshots (`ERROR`, `REJECTED`) werden nicht mehr in `_processed_keys` aufgenommen; ein erneuter Lauf verarbeitet sie erneut. Die Equity-Kurve wird nur bei Erfolg fortgeschrieben.
- Preflight vor der Session (`check_account()`: `GET /v2/account`, Blocks, `options_trading_level == 0` → klare Meldung).
- `load_state_file` verweigert State eines anderen `broker_kind` (kein Vermischen von Sandbox- und Alpaca-State).
- `--broker alpaca` ohne `--data` bzw. `--feed polygon` endet mit Exit 1 vor jedem Netzwerkzugriff.
- Ein Testfall nutzt `get_settings()`-Cache-Reset (`tests/conftest.py`), damit env-abhängige Tests isoliert laufen.
- Neue Tests: `tests/test_alpaca_diagnostics.py` (12 Tests: Demo-Refusal, Fehlercode-Sichtbarkeit, Retry ohne Duplikat, State-Resume, Preflight, CLI). Suite: 148 passed, 2 skipped (Live-Smoke ohne Keys).

- CLI meldet fehlende Keys, Live-Endpunkte, Vendor-Fehler und ungültige Kostenwerte als einzeilige `error:`-Meldung mit Exit 1 statt Traceback.

### Security

- Keine Live-Order-Funktion: der Alpaca-Adapter kann nur Paper-Endpunkte erreichen; Live-Endpunkte und Live-Keys werden abgelehnt.
- Live-Gates (`live_approved`, `live_approval_reference`, deterministischer Validator, Notional-Cap, Non-Paper-Broker) unverändert; `SHADOW_PAPER` bleibt Default.
- Vendor-Keys nur über Umgebung/Secret-Manager; `SecretStr` maskiert sie in `repr`; sie erscheinen nicht in Logs, Audit oder Fehlermeldungen.
- Die Alpha-API hat weiterhin keine eingebaute Authentifizierung (siehe `docs/API.md`).

### Known Alpha Limitations

- **Keine Live-Smoke-Ausführung in dieser Umgebung**: Die Live-Smoke-Tests sind implementiert, aber ohne Keys übersprungen; die Verifikation gegen echte Vendor-Endpunkte steht aus.
- **IBKR Paper (DU, ib_async) ist nicht implementiert**; der Paper-Broker ist Alpaca Paper (Fallback laut Auftrag). Die Auswahl ist als Erweiterungspunkt in `create_broker_adapter` vorbereitet.
- Polygon liefert keinen IV/HV-Ratio, kein Tail-Risk-Score und keinen Vorwärts-Earnings-Kalender: Regime bleibt `INCOMPLETE`, Strategien und Risk-Gate fail-closed.
- `margin_used` ist eine Näherung (`max_loss`), kein SPAN-/Portfolio-Margin.
- Kein Partial-Fill-Modell im Sandbox-Broker; Fills dort sind idealisiert zum Limit (Kosten nur über die Parameter).
- Die API bleibt ohne Authentifizierung; Betrieb hinter einem Gateway ist Pflicht.

## [0.1.0-alpha.1] - 2026-12-30

### Added

- Initial modular Python 3.11+ Alpha mit `pyproject.toml`, FastAPI, Shadow-Worker und CLI.
- Pydantic-Verträge für MarketRegime, TradeIntent, RiskDecision, ExecutionReport, AuditEvent und unterstützende Market-/Account-/Fill-Modelle.
- Deterministisches, fail-closed Risk-Gate mit Trade-Risk-, Working-Capital-, Cash-/Margin-, Spread-, Liquiditäts-, Earnings-, Freshness-, Daily-Loss- und Drawdown-Regeln.
- Fractional-Kelly-Sizer mit Clamping, Whole-Contract-Rundung und Fail-Closed-Verhalten bei ungültigen Statistiken.
- Globaler, thread-sicherer Kill-Switch mit auditiertem manuellen Reset und API-/Health-Integration.
- `Amp122CampaignStrategy` als Single-Ticket-1-2-2-Referenz mit Campaign-Stages und Vol-/Tail-Check.
- `Playbook3535Strategy` mit IV/HV-Filter, Red-Day-Skalierung, Earnings-Skip, Cash-Cap, 35-Delta-Short-Put und 65-%-GTC-Ziel.
- Point-in-Time-Cache, Mock-Marktdatenadapter, deterministischer Regime-Classifer und explizite Vendor-Extension-Points.
- ResearchAgent-/MCP-/Tool-Grenzen und Anti-Overfitting-Guardrails ohne Order-Router-Funktion.
- Event-getriebener Backtester mit Bid/Ask, Slippage, Fees, Net Expectancy, Max Drawdown, Recovery Time, Tail Loss und Equity-Curve.
- Chronologische Out-of-Sample-Splits und Crash-/Spike-Trade-Outcome-Stresstests.
- Shadow-Runner und Shadow-Worker ohne Broker-Calls.
- ExecutionEngine mit Shadow/Paper/Tiny-Live/Live-Modi, Idempotency, Timeout-/Reprice-Grenzen, Reconciliation und Live-Validierungs-Receipt.
- Paper-only SandboxBrokerAdapter und ProfitTargetPlanner für explizite Referenzpreise.
- Hash-kettige JSONL-/SQLite-/Memory-AuditLogs, Slippage-Tracking sowie Logging-/Webhook-Alert-Sinks.
- FastAPI-Health-, Readiness-, Metrics-, Risk-, Shadow-, Audit-, Regime- und Kill-Switch-Endpunkte.
- Minimales Dashboard ohne externe Assets und ohne localhost-Browser-Calls.
- Docker-/Compose-Setup, `.env.example`, ausführliches Runbook und Technikdokumentation.
- Unit-/Integrationstests für Schemas, Risk-Gate, Sizing, Adapter, Strategien, Execution, Audit, Backtest/Shadow, Research, API, CLI und Kill-Switch.

### Security

- Default ist `SHADOW_PAPER`; Live benötigt Config-Freigabe, deterministische Validierung, Non-Paper-Broker und Notional-Cap.
- Mode-Overrides können die Config nicht zu Paper/Live umgehen; Tiny-Live und Live sind getrennt.
- Audit-Fehler blockieren die Autorisierung vor einem Broker-Call.
- Naive Datetimes, gebrochene Alpha-Order-Legs und fehlende/verdächtige Daten werden abgelehnt.

### Changed

- Erstausgabe; keine früheren Release-Änderungen.

### Known Alpha Limitations

- Keine Live-Zertifizierung der Referenzstrategien (Stand alpha.1; siehe alpha.2 Known Limitations).
- Kein vollständiges Portfolio-/Margin-Accounting im Backtester.
- JSONL/SQLite Hash-Chain ist nicht WORM; Host- und Secret-Sicherheit bleiben Betriebspflichten.
- API-Authentifizierung muss extern bereitgestellt werden; Postgres-Audit und ZeroMQ/WebSocket-Alerts sind Extension Points.

## [Unreleased]

- IBKR-Paper-Adapter (ib_async, DU-Konto) hinter demselben BrokerAdapter-Protocol.
- ThetaData/FlashAlpha/ORATS/CBOE-Datenadapter hinter demselben MarketDataAdapter-Protocol.
- Geplante Postgres-Audit- und weitere Alert-Adapter.
- Geplante Live-Zertifizierung erst nach dokumentiertem Paper-/Shadow-/Tiny-Live-Gate.
