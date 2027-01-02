# 2-Jahres-Backtest: Vorgehen, Märkte und Berichte

Dieses Dokument beschreibt den reproduzierbaren 2-Jahres-Backtest über alle
registrierten Strategien. Es beantwortet drei Fragen: **welche Daten**, **wie
wird gerechnet** und **wie liest man die Berichte**.

> **Ehrlich vorweg:** Der mitgelieferte Datensatz ist **synthetisch**. Er ist
> kein historischer Markt und der Bericht ist **keine Rendite-Aussage**. Der
> Backtest prüft, ob die Pipeline konsistent rechnet, ob die Strategien unter
> identischen Bedingungen plausibel reagieren und wie stark das Ergebnis von
> Exit-Logik und Kosten abhängt. Für echte Renditeaussagen braucht es lizenzierte
> historische Optionsdaten (siehe [Echte Daten einsetzen](#echte-daten-einsetzen)).

## Inhalt

1. [Schnellstart](#schnellstart)
2. [Ziel und Fragestellungen](#ziel-und-fragestellungen)
3. [Daten: Warum synthetisch?](#daten-warum-synthetisch)
4. [Märkte und Zeitraum](#märkte-und-zeitraum)
5. [Datenmodell: Snapshots und Optionsscheine](#datenmodell-snapshots-und-optionsscheine)
6. [Backtest-Verfahren](#backtest-verfahren)
7. [Varianten](#varianten)
8. [Berichte und Kennzahlen](#berichte-und-kennzahlen)
9. [Ergebnisse im Überblick](#ergebnisse-im-überblick)
10. [Grenzen](#grenzen)
11. [Echte Daten einsetzen](#echte-daten-einsetzen)
12. [Reproduzierbarkeit](#reproduzierbarkeit)

## Schnellstart

```bash
python scripts/backtest_2y.py
```

Das Skript generiert die Daten, rechnet alle Varianten und schreibt die Berichte
nach `var/backtests/backtest_2y/`. Laufzeit: ca. 20 Sekunden. Alternativ:

```bash
make backtest-2y
```

Weitere Optionen:

```bash
# Nur ausgewählte Märkte und Strategien
python scripts/backtest_2y.py --markets SPY QQQ --strategies weekly14 setforget100

# Anderer Seed (andere synthetische Welt), anderes Zielverzeichnis
python scripts/backtest_2y.py --seed 7 --output-dir var/backtests/lauf2

# Daten einmal sichern und später wiederverwenden
python scripts/backtest_2y.py --save-data
python scripts/backtest_2y.py --data-dir var/backtests/data
```

## Ziel und Fragestellungen

Der Backtest soll vier Fragen beantworten:

1. **Funktioniert die Pipeline?** Risk-Gate, Strategien, Engine, Berichte
   müssen über zwei Jahre und hunderte Trades konsistent durchlaufen.
2. **Wie unterscheiden sich die Strategien** unter identischen Bedingungen
   (gleiche Daten, gleiche Kosten, gleiches Kapital)?
3. **Wie stark hängt das Ergebnis von der Exit-Logik ab?** Halten bis
   Profit-Ziel/Verfall vs. Schließen nach einem Snapshot.
4. **Wie empfindlich ist das Ergebnis** gegenüber Kosten, Ausreißern
   (Stresstests) und dem Zeitraum (Out-of-Sample)?

## Daten: Warum synthetisch?

Der Sandbox- und CI-Betrieb hat keinen Zugriff auf kostenpflichtige historische
Optionsdaten. `yfinance` liefert nur Live-Kurse, keine Punkt-in-Zeit-Ketten über
zwei Jahre; die vorhandenen Provider (`polygon`, `massive`, `sugra`) brauchen
API-Keys. Ein Backtest auf echten Daten wäre also im Repository nicht
reproduzierbar — und genau das ist die wichtigste Eigenschaft eines Backtests.

Deshalb wird ein **deterministischer, dokumentierter** Datensatz erzeugt:

| Baustein | Umsetzung |
|---|---|
| Kursprozess | Geometrische Brownsche Bewegung mit zwei Regimen (Markov-Wechsel) |
| Ruhiges Regime | 8 % Drift, 13 % Volatilität p. a. |
| Stress-Regime | −18 % Drift, 30 % Volatilität p. a. |
| Wechselwahrscheinlichkeit | 2 % pro Woche |
| Optionspreise | Black-Scholes, dividendenfrei, Zins 4 % |
| Volatilitätsstruktur | Smile (IV wächst mit Abstand vom Geld), Put-Skew +5 % |
| Geld-Brief-Spanne | 2 % am Geld, bis 8 % am Rand der Kette |
| Liquidität | Open Interest und Volumen nehmen mit dem Abstand vom Geld ab |
| Volatilitätsniveau | folgt der realisierten Volatilität der letzten 20 Wochen mit Rauschen |

Der Datensatz ist **reproduzierbar**: gleicher Seed ⇒ gleiche Zahlen. Er ist
bewusst so gebaut, dass er die Filter der Strategien auch wirklich auslöst
(IV/HV-Verhältnis, Red Days, Liquiditäts- und Spread-Grenzen).

## Märkte und Zeitraum

Empfohlen und voreingestellt sind drei US-ETF-Optionen, weil sie die liquidesten
Optionsmärkte mit wöchentlichen Verfällen sind und die Buchstrategien
(SPY/QQQ/IWM, 30–50 Delta, 7–150 Tage) exakt darauf passen:

| Markt | Startkurs | Begründung |
|---|---:|---|
| `SPY` | 500 | S&P 500, engste Spannen, alle Buchstrategien passen |
| `QQQ` | 550 | Nasdaq 100, höhere Volatilität, testet Filter und Sizing |
| `IWM` | 220 | Russell 2000, niedriger Kurs → mehr Kontrakte im Risk-Budget |

Zeitraum: **3. Januar 2025 bis 25. Dezember 2026** — 104 wöchentliche Snapshots
(jeder Freitag, 16:00 UTC). Die Aufteilung ist chronologisch und disjunkt:
Training 2025, Test 2026.

Ein einzelner Snapshot enthält 16 Verfälle (0–105 Tage, wöchentliches Raster) mit
je ~43 festen Strikes (5-Punkte-Raster) und beiden Rechten — rund 1.400 Quotes.
Das wöchentliche Expirationsraster ist nötig, damit ein Kontrakt aus Woche *N*
in Woche *N+1* noch existiert; sonst könnte die Engine nicht schließen.

## Datenmodell: Snapshots und Optionsscheine

Jeder Snapshot ist ein vollständiger, punktgenauer `MarketSnapshot`:

- alle Zeitstempel identisch (`as_of`, Quote-Zeitstempel),
- `data_quality = COMPLETE`,
- Regime mit `vix_level`, `iv_20d_hv_ratio`, `red_day`, `tail_risk_score`,
- Metadaten mit dem wahren synthetischen Regime (nur für die Auswertung,
  nicht für die Strategie).

Damit prüft das **Risk-Gate wie in Produktion**: Frische (900 s), Spread- und
Liquiditätsgrenzen, Kapital- und Drawdown-Limits, Fail-Closed bei fehlenden
Daten. Die Strategien sehen exakt das, was sie auch live sehen würden.

## Backtest-Verfahren

1. **Eine offene Campaign zur Zeit.** Die Engine eröffnet, überwacht und
   schließt ein Geschäft; Kapital ist nie parallel investiert.
2. **Entscheidung nur aus dem aktuellen Snapshot** (kein Look-ahead).
3. **Kosten:** 0,65 je Leg, 2 bps ungünstige Slippage auf Entry *und* Exit.
   Ausstieg immer zur ungünstigen Seite: Verkauf zum Bid, Kauf zum Ask.
4. **Exit-Policy:** Standard im Benchmark ist `hold_until_exit`. Die Engine
   folgt dann der Strategie: Profit-Ziel und maximaler Verlust stammen aus dem
   Intent (also aus dem Buchregelwerk), dazu Verfall und ein Halte-Cap von
   25 Bars. Details in [BACKTESTING.md](BACKTESTING.md#exit-policy).
5. **Risk-Gate aktiv** mit Produktions-Defaults; jeder Block wird protokolliert
   und im Bericht als Grund ausgewiesen.

## Varianten

Jede Kombination aus Markt und Strategie durchläuft sieben Läufe:

| Variante | Zweck |
|---|---|
| `baseline` | Zwei Jahre, mit Kosten, Exit nach Buchregel — die Hauptzahl |
| `next_quote` | Altes Engine-Verhalten: Schließen nach einem Snapshot (Exit-Sensitivität) |
| `no_costs` | Ohne Gebühren und Slippage (Kosten-Sensitivität) |
| `train` | Nur 2025 |
| `test` | Nur 2026 (Out-of-Sample, Strategie unverändert) |
| `stress_crash` | Je Trade 1 % des Startkapitals zusätzlich verloren |
| `stress_spike` | Je Trade 1 % des Startkapitals zusätzliche Ausführungskosten |

Die Stresstests sind **Szenarioanalyse auf dem beobachteten Trade-Set**, keine
Regime-Prognose. Zusätzlich wird die Baseline nach **Entry-Regime**
(ruhig/Stress) und nach **Monat** ausgewertet, und alle Skip-/Block-Gründe werden
gezählt.

## Berichte und Kennzahlen

`var/backtests/backtest_2y/` enthält:

| Datei | Inhalt |
|---|---|
| `summary.md` | Lesbarer Bericht: Überblick, Gesamtsicht, Ranking, Exit-Vergleich, Train/Test, Kosten, Stress, Regime, Skip-Gründe |
| `summary.json` | Dieselben Zahlen maschinenlesbar (alle Varianten, Trades, Equity-Kurven) |
| `trades.csv` | Jeder Baseline-Trade mit Zeiten, PnL, Kosten, Maximalverlust und Exit-Grund |
| `equity_<strategie>_<markt>.svg` | Equity-Kurve je Lauf (HTML mit SVG, ohne Abhängigkeiten) |

Kennzahlen je Lauf: Netto-PnL, Expectancy (absolut und in % des Startkapitals),
Win-Rate, maximaler Drawdown, Erholungszeit in Bars, 5 %-Tail-Loss, Gebühren,
Slippage, Anzahl Gewinner/Verlierer.

## Ergebnisse im Überblick

Aus dem Referenzlauf (Seed 42, 51 Läufe, 774 Baseline-Trades). **Nur relativ
lesbar, keine Rendite-Aussage:**

- **`setforget100`** ist der stärkste Lauf: 55 Trades, 92,7 % Win-Rate,
  +99.973 Netto, praktisch ohne Drawdown — deckt sich mit der Buchaussage
  (30 Delta, 100 Tage, 20 % Profit-Ziel).
- **`weekly14` / `weekly14friday`** sind robust und häufig: 126 bzw. 88 Trades,
  ~70 % Win-Rate, positiv. Freitags-Variante verdient mehr pro Trade.
- **`kaching` / `kachingspread`** handeln am häufigsten (184 / 58 Trades) und
  tragen das größte Risiko: Drawdown 10–11 % und deutlich negative Summe. Das
  ist genau die Buchaussage „hohes Risiko, kleine Positionsgröße" — die
  Strategie ist ohne strikte Größenbegrenzung ruinös.
- **Vertikale Spreads** (`royalbullput`, `royalbearcall`, `royalbullcall`,
  `royalbearput`) handeln wegen 90-Tage-Laufzeit nur 10–21 Mal; die Kennzahlen
  sind entsprechend schwach belastbar.
- **Elf Läufe ohne Trades** sind Fail-Closed, kein Fehler: `coveredcall` braucht
  eine Aktienposition (die Engine führt kein Aktienbuch), `smallaccount` setzt
  ein kleines Konto voraus.
- **Exit-Logik dominiert:** Im `next_quote`-Vergleich (Schließen nach einer
  Woche) kippen mehrere Strategien ins Negative, weil kein Theta verdient wird.
  Der Bericht stellt beide Zahlen je Lauf gegenüber — das ist der wichtigste
  Grund, die Exit-Policy explizit zu machen.

## Grenzen

- **Synthetische Daten**: keine echten Kurse, keine Earnings-Events, keine
  Dividenden, keine Ausübungszuweisungen, keine Zinsänderungen.
- **Eine Campaign zur Zeit**: parallele Positionen (Kern der Buchstrategien wie
  AMP 1-2-2 mit vier Layern) werden nicht abgebildet; die Rendite wird
  systematisch unterschätzt.
- **Wöchentliche Auflösung**: Intraweek-Bewegungen und Stop-Auslösungen
  innerhalb der Woche bleiben unsichtbar; die Haltezeit ist ein Vielfaches einer
  Woche.
- **Kein Aktienbuch**: `coveredcall` und die Wheel-Call-Seite können nicht
  handeln.
- **Volatilitätsniveau** folgt der realisierten Volatilität; die absolute Höhe
  der Optionspreise ist daher modelliert, nicht gemessen.
- **Stresstests** sind Trade-Outcome-Schocks, keine Pfad-Simulation.
- **Ein Kapital für alle Strategien**: `smallaccount` (kleines Konto) und
  `amp122book` (SPX-Margin ab 100 k) sind damit nicht artgerecht kalibriert.

## Echte Daten einsetzen

Der Benchmark liest dieselbe Struktur wie die Produktion. Wer lizenzierte
Historie hat, legt sie als JSON ab und überspringt die Generierung:

```bash
# Erwartetes Format: {"snapshots": [ ...MarketSnapshot... ]}
python scripts/backtest_2y.py --data-dir pfad/zu/snapshots/
```

Erwartet wird je Markt eine Datei `<SYMBOL>.json`. Ein Snapshot pro Handelstag
(oder pro Woche) mit vollständiger Kette, `COMPLETE`-Qualität und konsistenten
Zeitstempeln. Vorhandene Provider: `src/app/data_layer/` (`polygon`, `massive`,
`sugra`, `yahoo`), Details in [ADAPTERS.md](ADAPTERS.md).

**Mindestanforderungen an echte Daten**, sonst sind die Ergebnisse nicht
belastbar:

1. Punkt-in-Zeit-Ketten (keine nachträglich korrigierten Kurse),
2. Bid/Ask, nicht nur Mid-Preise,
3. Open Interest und Volumen je Kontrakt,
4. durchgehende Historie über den gesamten Zeitraum (Lücken verzerren die
   Auswahl der Legs),
5. Verfallsregeln (American/European, Settlement) passend zum Modell.

## Reproduzierbarkeit

- Gleicher Seed ⇒ identische Snapshots und identische Berichte (bis auf den
  Zeitstempel `generated_at`).
- Alle Parameter stehen im Kopf von `summary.md` und in `summary.json` unter
  `parameters`.
- Der Lauf braucht nur die Standardbibliothek und die Projektabhängigkeiten —
  keine Netzverbindung.
- Tests: `tests/test_benchmark_2y.py` sichert Determinismus, Datenqualität,
  Loader-Roundtrip, alle sieben Varianten und die Fehlerfälle der Exit-Parameter.

## Verwandte Dokumente

- [Backtesting](BACKTESTING.md) — Engine, Kostenmodell, Exit-Policy, CLI
- [Strategien](STRATEGIES.md) — alle 17 Strategien
- [Buch-Strategie-Regelwerk](BOOK_STRATEGY_RULEBOOK.md) — Buchwerte mit Kapitelangabe
- [Annahmen und Risiken](ASSUMPTIONS_AND_RISKS.md)
