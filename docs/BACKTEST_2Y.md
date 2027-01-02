# 2-Jahres-Backtest: Vorgehen, Märkte und Berichte

Dieses Dokument beschreibt den reproduzierbaren 2-Jahres-Backtest über alle
registrierten Strategien: **welche Daten**, **wie gerechnet wird** und **wie man
die Berichte liest**.

> **Ehrlich vorweg:** Der mitgelieferte Datensatz ist **synthetisch**. Er ist kein
> historischer Markt und der Bericht ist **keine Rendite-Aussage**. Der Backtest
> prüft, ob die Pipeline konsistent rechnet, wie robust eine Strategie über viele
> Marktwelten ist und wie stark das Ergebnis von Exit-Logik, Kosten und Zufall
> abhängt. Für echte Renditeaussagen braucht es lizenzierte historische
> Optionsdaten (siehe [Echte Daten einsetzen](#echte-daten-einsetzen)).

## Inhalt

1. [Schnellstart](#schnellstart)
2. [Ziel und Fragestellungen](#ziel-und-fragestellungen)
3. [Daten: Warum synthetisch?](#daten-warum-synthetisch)
4. [Märkte und Zeitraum](#märkte-und-zeitraum)
5. [Datenmodell: Snapshots und Optionsscheine](#datenmodell-snapshots-und-optionsscheine)
6. [Backtest-Verfahren](#backtest-verfahren)
7. [Varianten](#varianten)
8. [Robustheit: die vier Vertrauens-Schichten](#robustheit-die-vier-vertrauens-schichten)
9. [Berichte und Kennzahlen](#berichte-und-kennzahlen)
10. [Ergebnisse im Überblick](#ergebnisse-im-überblick)
11. [Grenzen](#grenzen)
12. [Echte Daten einsetzen](#echte-daten-einsetzen)
13. [Reproduzierbarkeit](#reproduzierbarkeit)

## Schnellstart

```bash
python scripts/backtest_2y.py          # oder: make backtest-2y
```

Erzeugt Daten, rechnet alle Varianten und Robustheits-Schichten und schreibt die
Berichte nach `var/backtests/backtest_2y/`. Laufzeit: **ca. 70 Sekunden** auf
einem Kern, ca. 1,5 GB RAM (3 Märkte × 3 Marktwelten, tägliche Auflösung).

Schneller Blick (ohne Monte-Carlo und Walk-Forward, wöchentliche Auflösung):

```bash
python scripts/backtest_2y.py --frequency weekly --seeds 1 --no-walk-forward
```

Weitere Optionen:

```bash
python scripts/backtest_2y.py --markets SPY QQQ --strategies weekly14 setforget100
python scripts/backtest_2y.py --seeds 5                  # mehr Marktwelten
python scripts/backtest_2y.py --seed 7 --output-dir var/backtests/lauf2
python scripts/backtest_2y.py --save-data                # Snapshots sichern
python scripts/backtest_2y.py --data-dir var/backtests/data   # gespeicherte Daten nutzen
```

## Ziel und Fragestellungen

1. **Funktioniert die Pipeline?** Risk-Gate, Strategien, Engine und Berichte
   müssen über zwei Jahre, hunderte Trades und mehrere Marktwelten konsistent
   durchlaufen.
2. **Wie unterscheiden sich die Strategien** unter identischen Bedingungen?
3. **Wie viel davon ist Zufall?** Eine einzelne Zahl ist ein Pfad durch einen
   Datensatz — erst die Verteilung über mehrere Welten und die Korrektur für
   die Anzahl der Versuche macht sie belastbar.
4. **Wie stark hängt das Ergebnis** von Exit-Logik, Kosten und Zeitraum ab?

## Daten: Warum synthetisch?

Der Sandbox- und CI-Betrieb hat keinen Zugriff auf kostenpflichtige historische
Optionsdaten. `yfinance` liefert nur Live-Kurse, keine Punkt-in-Zeit-Ketten über
zwei Jahre; die vorhandenen Provider (`massive`, `sugra`, `yahoo`) brauchen
API-Keys, und der Massive-Adapter kann historische Ketten grundsätzlich nicht
bedienen (`/v3/snapshot/options` ist live-only). Ein Backtest auf echten Daten
wäre im Repository nicht reproduzierbar — und genau das ist die wichtigste
Eigenschaft eines Backtests.

Deshalb wird ein **deterministischer, dokumentierter** Datensatz erzeugt:

| Baustein | Umsetzung |
|---|---|
| Kursprozess | Geometrische Brownsche Bewegung mit zwei Regimen (Markov-Wechsel) |
| Ruhiges Regime | +12 % Drift, 14 % Volatilität p. a. |
| Stress-Regime | −35 % Drift, 32 % Volatilität p. a. |
| Wechsel | 1,5 %/Woche ruhig → Stress, 15 %/Woche Stress → ruhig |
| Stationäre Verteilung | ~9 % der Zeit Stress, ~7 Wochen je Episode |
| Erwartete Kennzahlen | ~7,7 % Drift p. a., ~16 % Volatilität p. a. |
| Optionspreise | Black-Scholes, dividendenfrei, Zins 4 % |
| Volatilitätsstruktur | Smile (IV wächst mit Abstand vom Geld), Put-Skew +5 % |
| Geld-Brief-Spanne | 2 % am Geld, bis 8 % am Rand der Kette |
| Liquidität | Open Interest und Volumen nehmen mit dem Abstand vom Geld ab |
| Volatilitätsniveau | folgt der realisierten Volatilität der letzten 20 Beobachtungen |

Die Regime sind bewusst **asymmetrisch**: eine 50/50-Verteilung würde einen
permanenten Bärenmarkt erzeugen und jede Put-Verkaufsstrategie strukturell
schlecht aussehen lassen. Mit 9 % Stresszeit clustern Krisen so, wie sie real
clustern, und der Erwartungswert liegt bei langfristigen US-Aktien-Indizes.

### Alternative: echte Kurse importieren

Seit `0.1.0-alpha.13` gibt es einen zweiten Datenweg: `scripts/fetch_alpaca_history.py`
lädt **echte** Options-Tagesschlusskurse ab Februar 2024 (kostenloser
Alpaca-Basic-Plan) und schreibt sie in dasselbe Snapshot-Format. Der Backtest
bleibt unverändert:

```bash
python scripts/fetch_alpaca_history.py --symbols SPY QQQ IWM \
    --start 2024-02-01 --end 2026-01-01 --out var/backtests/data
python scripts/backtest_2y.py --data-dir var/backtests/data \
    --risk-profile no-open-interest
```

Was dabei echt ist und was nicht (Spanne modelliert, Open Interest nicht
verfügbar, IV zurückgerechnet, VIX als Proxy), steht ausführlich in
[ALPACA_IMPORT.md](ALPACA_IMPORT.md). Der Bericht kennzeichnet importierte Daten
selbst und nennt die Annahmen in `summary.json` unter `data.data_assumptions`.

`--risk-profile no-open-interest` lockert **nur** die Open-Interest-Schwelle;
Spread-Grenze, Stale-Check, Kapital- und Sperrprüfungen bleiben aktiv.

## Märkte und Zeitraum

Voreingestellt sind drei US-ETF-Optionen — die liquidesten Optionsmärkte mit
wöchentlichen Verfällen, passend zu den Buch-Laufzeiten (7–150 Tage):

| Markt | Startkurs | Begründung |
|---|---:|---|
| `SPY` | 500 | S&P 500, engste Spannen, alle Buchstrategien passen |
| `QQQ` | 550 | Nasdaq 100, höhere Volatilität, testet Filter und Sizing |
| `IWM` | 220 | Russell 2000, niedriger Kurs → mehr Kontrakte im Risk-Budget |

Zeitraum: **3. Januar 2025 bis 31. Dezember 2026**, **täglich** (jeder Werktag,
16:00 UTC) — 520 Snapshots. Wöchentlich sind es 104 Snapshots (jeder Freitag).

Täglich ist der Standard, weil eine Strategie mit 35 %-Profit-Ziel oder Stop
sonst nur einmal pro Woche geprüft würde: Intraweek-Ausstiege wären unsichtbar
und die Haltezeit künstlich auf Vielfache einer Woche gestreckt.

Jeder Snapshot enthält ~8 Expirations × ~32 Strikes × 2 Rechte ≈ 500 Quotes.
Die Verfälle sind auf **echte Freitage** verankert (kurzfristig alle Weeklies,
danach die Monats-Verfälle), damit ein Kontrakt aus einem Snapshot im nächsten
noch existiert — sonst könnte die Engine nicht schließen.

## Datenmodell: Snapshots und Optionsscheine

Jeder Snapshot ist ein vollständiger, punktgenauer `MarketSnapshot`:

- alle Zeitstempel identisch (`as_of`, Quote-Zeitstempel),
- `data_quality = COMPLETE`,
- Regime mit `vix_level`, `iv_20d_hv_ratio`, `red_day`, `tail_risk_score`,
- Metadaten mit dem wahren synthetischen Regime (nur für die Auswertung).

Damit prüft das **Risk-Gate wie in Produktion**: Frische (900 s), Spread- und
Liquiditätsgrenzen, Kapital- und Drawdown-Limits, Fail-Closed bei fehlenden
Daten.

## Backtest-Verfahren

1. **Eine offene Campaign zur Zeit.** Die Engine eröffnet, überwacht und
   schließt ein Geschäft; Kapital ist nie parallel investiert.
2. **Entscheidung nur aus dem aktuellen Snapshot** (kein Look-ahead).
3. **Kosten:** 0,65 je Leg, 2 bps ungünstige Slippage auf Entry *und* Exit.
   Ausstieg immer zur ungünstigen Seite: Verkauf zum Bid, Kauf zum Ask.
4. **Exit-Policy `hold_until_exit`:** Profit-Ziel und maximaler Verlust stammen
   aus dem Strategie-Intent (also aus dem Buchregelwerk), dazu Verfall und ein
   Halte-Cap. Details in [BACKTESTING.md](BACKTESTING.md#exit-policy).
5. **Risk-Gate aktiv** mit Produktions-Defaults; jeder Block wird protokolliert
   und im Bericht als Grund ausgewiesen.

## Varianten

Jede Kombination aus Markt und Strategie durchläuft sieben Läufe:

| Variante | Zweck |
|---|---|
| `baseline` | Zwei Jahre, mit Kosten, Exit nach Buchregel — die Hauptzahl |
| `next_quote` | Altes Engine-Verhalten: Schließen beim nächsten Snapshot |
| `no_costs` | Ohne Gebühren und Slippage (Kosten-Sensitivität) |
| `train` | Nur 2025 |
| `test` | Nur 2026 (Out-of-Sample, Strategie unverändert) |
| `stress_crash` | Je Trade 1 % des Startkapitals zusätzlich verloren |
| `stress_spike` | Je Trade 1 % des Startkapitals zusätzliche Ausführungskosten |

## Robustheit: die vier Vertrauens-Schichten

Eine Zahl aus einem Lauf ist keine Evidenz. Deshalb kommen vier Schichten dazu:

**1. Benchmarks — was muss geschlagen werden?**
Buy & Hold (als Verteilung über alle Marktwelten), Cash zum Zins und ein
**Zufallseinstieg** mit identischer Engine, identischen Kosten und identischer
Exit-Regel. Ein Ergebnis, das den Zufallseinstieg nicht schlägt, ist kein Können.

**2. Monte-Carlo über Marktwelten**
Jede Strategie läuft in mehreren unabhängigen synthetischen Welten (`--seeds`,
Standard 3) je Markt. Der Bericht zeigt Median, 5–95 %-Band, **Anteil positiver
Welten** und den schlechtesten Fall. „9/9 positiv mit P05 über null" ist eine
andere Aussage als „+26.429 in einem Lauf".

**3. Walk-Forward über aufeinanderfolgende Quartale**
Nach 6 Monaten Vorlauf laufen die Strategien in allen folgenden 3-Monats-Fenstern
(ca. 6 Fenster × 3 Märkte). Ausgewiesen werden Fenster mit Trades, davon
positive, Median und schlechtestes Fenster. Eine Edge, die nur in einem Quartal
existiert, ist keine Edge. (Die Strategien haben keine gefitteten Parameter,
daher wird der Vorlauf nicht zum Training genutzt — gemessen wird Stabilität
über Zeit.)

**4. Statistik und Multiple Testing**
- **Sharpe Ratio** aus der Equity-Kurve (annualisiert).
- **Bootstrap-Konfidenzintervall** der Expectancy (2.000 Resamples, Seed-fest).
- **Deflated Sharpe Ratio** (Bailey & López de Prado): Wahrscheinlichkeit, dass
  der Sharpe *nach* Korrektur um die Anzahl aller getesteten Varianten noch über
  null liegt. 95 %+ ist belastbar, unter 90 % ist es Rauschen.
- **PBO (Probability of Backtest Overfitting)** per CSCV über 8 Blöcke: Wie oft
  landet der In-Sample-Sieger out-of-sample unter dem Median? 0 % = robust,
  50 % = Münzwurf.
- **AntiOverfittingGuard** validiert die Spezifikation (chronologischer Split,
  Out-of-Sample-Flag, Grid-Größe) und meldet Verstöße im Bericht.

## Archiv: jeder Lauf bleibt erhalten

Jeder Backtest bekommt ein eigenes Verzeichnis unter `var/backtests/runs/`; nichts
wird überschrieben. Der Verzeichnisname sagt selbst, worum es geht:

```
var/backtests/
  index.md                                  # Übersicht aller Läufe
  index.json                                # dieselbe Übersicht, maschinenlesbar
  runs/
    20270102T020355Z_daily_SPY-QQQ-IWM_weekly14-setforget100_seeds2_alpaca/
      summary.md      # vollständiger Bericht, beginnt mit der Kurzfassung
      summary.pdf     # druckbarer Bericht mit Inhaltsverzeichnis (extra "pdf")
      summary.json    # Rohdaten
      trades.csv      # jeder Trade einzeln
      equity_*.svg    # Equity-Kurven
```

Aufbau des Namens: `Zeitstempel (UTC)_Auflösung_Märkte_Strategien_Seeds[_Bezeichnung]`.
`--label alpaca` hängt eine eigene Bezeichnung an, damit zwei ähnliche Läufe
unterscheidbar bleiben.

```bash
# eigener Name für den Lauf, PDF überspringen
python scripts/backtest_2y.py --label "alpaca-import" --no-pdf

# Übersicht neu aufbauen (passiert sonst automatisch nach jedem Lauf)
python -c "from app.backtest import archive; print(archive.write_index('var/backtests'))"
```

`index.md` listet je Lauf Datum, Kennung, Datenherkunft, Märkte, Trades, Netto-PnL,
PBO und die Links auf Bericht/PDF — neueste Läufe zuerst. Damit ist die Frage
„welcher Lauf war der mit den importierten Kursen?" ohne Blättern beantwortet.

### Kurzfassung und PDF

Jeder Bericht beginnt mit einer **Kurzfassung** in Prosa: was getestet wurde
(Strategien, Märkte, Zeitraum, Marktwelten), was herauskam (Trades, Netto-PnL,
beste/schwächste Strategie), wie belastbar das Ranking ist (PBO, Deflated Sharpe)
und woher die Daten stammen. Sie ist bewusst als Text formuliert — eine Tabelle
beantwortet diese Fragen nicht.

Das **PDF** (optional, `pip install -e '.[pdf]'`, Paket `reportlab`) enthält
Deckblatt, klickbares Inhaltsverzeichnis, Kennzahlen-Tabellen, Balkendiagramm
Netto-PnL je Strategie, Equity-Kurve des besten Laufs und Links auf alle
Dateien des Laufs (`file://` auf `summary.md`, `summary.json`, `trades.csv`, dazu
die Dokumentation). Ohne `reportlab` läuft alles weiter, nur das PDF fehlt und
das Skript sagt, wie man es nachinstalliert.

## Berichte und Kennzahlen

`var/backtests/backtest_2y/` enthält:

| Datei | Inhalt |
|---|---|
| `summary.md` | Lesbarer Bericht: Überblick, Benchmarks, Gesamtsicht, Monte-Carlo, Walk-Forward, Statistik/PBO, Ranking, Exit-Vergleich, Train/Test, Kosten, Stress, Regime, Skip-Gründe |
| `summary.json` | Dieselben Zahlen maschinenlesbar (alle Varianten, Trades, Equity-Kurven, MC-Details) |
| `trades.csv` | Jeder Baseline-Trade mit Zeiten, PnL, Kosten, Maximalverlust und Exit-Grund |
| `equity_<strategie>_<markt>.svg` | Equity-Kurve je Lauf (HTML mit SVG, ohne Abhängigkeiten) |

## Ergebnisse im Überblick

Referenzlauf (Seed 42, 3 Marktwelten, täglich, 1.513 Baseline-Trades, PBO 16,7 %).
**Nur relativ lesbar, keine Rendite-Aussage:**

- **`setforget100`** ist der robusteste Lauf: 225 Trades, 91,6 % Win-Rate,
  **9/9 Welten positiv**, 5 %-Quantil +16.428, Deflated Sharpe 0,71–0,84.
  Deckt sich mit der Buchaussage (30 Delta, 100 Tage, 20 % Profit-Ziel).
- **`weekly14` / `weekly14friday`**: 140–147 Trades, ~80 % Win-Rate, 16 von 18
  Walk-Forward-Fenstern positiv. Die Freitags-Variante verdient mehr pro Trade.
- **`playbook3535`**: 9/9 Welten positiv, aber kleiner Median (+3.923).
- **`kaching` / `kachingspread`**: höchste Aktivität (292 / 58 Trades) und das
  größte Risiko. `kaching` ist mit 5/9 positiven Welten und einem 5 %-Quantil
  von −338.455 nicht robust; `kachingspread` ist mit 1/9 klar überfit. Genau die
  Buchwarnung „hohes Risiko, kleine Positionsgröße".
- **Vertikale Spreads** (`royalbullput`, `royalbearcall`, `royalbearput`) sind in
  **0/9** Welten positiv und in Walk-Forward schwach — die Struktur trägt die
  Kosten bei 90 Tagen Laufzeit nicht.
- **PBO**: SPY 40 %, QQQ 2,9 %, IWM 7,1 % (Mittel 16,7 %). Der SPY-Wert zeigt,
  wie stark ein einzelner Markt das Gesamtbild verzerren kann.
- **Sechs Läufe ohne Trades** sind Fail-Closed: `coveredcall` braucht eine
  Aktienposition (die Engine führt kein Aktienbuch), `smallaccount` ein kleines
  Konto.

Der Vorher-Nachher-Vergleich dieser Ausbaustufe ist selbst ein Befund: mit
wöchentlicher Auflösung und 50/50-Regimen lag PBO bei **40 %** und Buy & Hold in
allen Märkten tief negativ — ein Artefakt der Datenkonstruktion, kein
Strategieergebnis.

## Grenzen

- **Synthetische Daten**: keine echten Kurse, keine Earnings-Events, keine
  Dividenden, keine Ausübungszuweisungen, keine Zinsänderungen.
- **Eine Campaign zur Zeit**: parallele Positionen (Kern der Buchstrategien wie
  AMP 1-2-2 mit vier Layern) werden nicht abgebildet; die Rendite wird
  systematisch unterschätzt.
- **Tägliche Auflösung**: Intraday-Stops und -Ausstiege bleiben unsichtbar.
- **Kein Aktienbuch**: `coveredcall` und die Wheel-Call-Seite können nicht handeln.
- **Volatilitätsniveau** folgt der realisierten Volatilität; die absolute Höhe der
  Optionspreise ist modelliert, nicht gemessen.
- **Stresstests** sind Trade-Outcome-Schocks, keine Pfad-Simulation.
- **Ein Kapital für alle Strategien**: `smallaccount` und `amp122book` (SPX-Margin
  ab 100 k) sind damit nicht artgerecht kalibriert.
- **Drei Marktwelten** sind ein Kompromiss aus Laufzeit und Aussage; der Bericht
  nennt die Anzahl überall, weil sie die Breite der Intervalle bestimmt.

## Echte Daten einsetzen

Der Benchmark liest dieselbe Struktur wie die Produktion:

```bash
# Erwartetes Format: {"snapshots": [ ...MarketSnapshot... ]} je <SYMBOL>.json
python scripts/backtest_2y.py --data-dir pfad/zu/snapshots/
```

**Mindestanforderungen an echte Daten**, sonst sind die Ergebnisse nicht
belastbar:

1. Punkt-in-Zeit-Ketten (keine nachträglich korrigierten Kurse),
2. Bid/Ask statt nur Mid-Preise,
3. Open Interest und Volumen je Kontrakt,
4. durchgehende Historie (Lücken verzerren die Leg-Auswahl),
5. Verfallsregeln und Settlement passend zum Modell,
6. survivorship-freies Universum (delistete Symbole einschließen).

Bezugsquellen und Kosten stehen in der Antwort auf die Frage „wie macht man das
aussagekräftiger"; kurz: Alpaca (kostenlos, Optionshistorie ab Februar 2024),
Massive/Polygon Options Basic (kostenlos, 2 Jahre EOD), ThetaData (EOD frei ab
Mitte 2023, 40 $/Monat mit Griechen), für echte NBBO-Quotes Massive Advanced
(199 $) oder ThetaData Standard (80 $).

## Reproduzierbarkeit

- Gleicher Seed ⇒ identische Snapshots und identische Berichte (bis auf
  `generated_at`).
- Alle Parameter stehen im Kopf von `summary.md` und in `summary.json`.
- Keine Netzverbindung nötig, keine Zusatzpakete.
- Tests: `tests/test_benchmark_2y.py` sichert Determinismus, Datenqualität,
  Freitags-Verfälle, Walk-Forward-Fenster, Monte-Carlo-Struktur, Benchmarks,
  Guard und die Statistik (Quantile, Bootstrap, Deflated Sharpe, PBO).

## Verwandte Dokumente

- [Backtesting](BACKTESTING.md) — Engine, Kostenmodell, Exit-Policy, CLI
- [Strategien](STRATEGIES.md) — alle 17 Strategien
- [Buch-Strategie-Regelwerk](BOOK_STRATEGY_RULEBOOK.md) — Buchwerte mit Kapitelangabe
- [Annahmen und Risiken](ASSUMPTIONS_AND_RISKS.md)
