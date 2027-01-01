# Glossar

Alle Begriffe, die in Terminal, Dashboard, Journal und Dokumentation vorkommen. Beispiele sind erfunden und dienen nur der Erklärung.

## Börse und Optionen

| Begriff | Bedeutung |
|---|---|
| **Basiswert (Underlying)** | Das Wertpapier, auf das sich eine Option bezieht, z. B. SPY. |
| **Aktie** | Anteil an einem Unternehmen. |
| **ETF** | Börsengehandelter Fonds. SPY bildet den S&P 500 ab, QQQ den Nasdaq-100, GLD Gold, TLT lang laufende US-Staatsanleihen. |
| **Index** | Rechengröße über viele Werte (S&P 500, DAX). Selbst nicht kaufbar. |
| **Forex** | Devisenhandel. EURUSD ist der Preis von 1 Euro in US-Dollar. |
| **Option** | Vertrag mit dem Recht, den Basiswert zu einem festen Preis zu kaufen (Call) oder zu verkaufen (Put). |
| **Put** | Verkaufsrecht. Wer einen Put **verkauft**, erhält Geld und muss im Ernstfall zum festen Preis kaufen. |
| **Call** | Kaufrecht. |
| **Strike (Basispreis)** | Der im Vertrag festgelegte Preis. |
| **Verfall (Expiration)** | Letzter Tag der Option. |
| **DTE** | Days to Expiry: Resttage bis zum Verfall. |
| **Kontrakt** | Handelseinheit. Eine US-Aktienoption umfasst 100 Anteile; ein Preis von 1,50 sind also 150 USD. |
| **Prämie** | Preis der Option. Der Verkäufer erhält sie. |
| **Innerer Wert** | Betrag, den die Option bei sofortiger Ausübung wert wäre. Beim Put: Strike minus Kurs, mindestens 0. |
| **Bid / Ask** | Höchster Kaufpreis / niedrigster Verkaufspreis im Markt. Man verkauft zum Bid und kauft zum Ask. |
| **Spread (Geld-Brief-Spanne)** | Abstand zwischen Bid und Ask. Je breiter, desto teurer der Handel. |
| **Vertical Spread** | Zwei Optionen gleichen Typs und Verfalls mit verschiedenen Strikes. |
| **Bull-Put-Spread (`putspread`)** | Put verkaufen und tieferen Put kaufen. Gewinnt, wenn der Kurs nicht deutlich fällt. Gewinn und Verlust sind begrenzt. |
| **Credit / Net Credit** | Beim Eröffnen erhaltene Netto-Prämie. |
| **Leg** | Eine einzelne Option innerhalb einer Kombination. |
| **Break-even** | Kurs am Verfall, bei dem weder Gewinn noch Verlust entsteht. Beim Bull-Put-Spread: Short-Strike minus Prämie je Anteil. |
| **Liquidität** | Wie leicht sich etwas handeln lässt. Gemessen an Volumen und Open Interest. |
| **Volume / Open Interest** | Heute gehandelte Kontrakte / offene Kontrakte insgesamt. |
| **Earnings** | Termin der Quartalszahlen. Kurse springen dann oft. |
| **Assignment** | Der Verkäufer einer Option wird zur Erfüllung herangezogen. |

### Beispiel Bull-Put-Spread

SPY steht bei 600. Verkauft wird der Put 580 für 6,00, gekauft der Put 575 für 4,80.

- Prämie: (6,00 − 4,80) × 100 = **120 USD** (höchster Gewinn)
- Breite: (580 − 575) × 100 = 500 USD
- Höchster Verlust: 500 − 120 = **380 USD**
- Break-even: 580 − 1,20 = **578,80**
- Gewinnziel 65 %: Rückkauf, sobald der Spread höchstens 0,42 kostet. Gewinn dann mindestens 78 USD.

## Kennzahlen der Optionsbewertung

| Begriff | Bedeutung |
|---|---|
| **Delta** | Änderung des Optionspreises, wenn der Basiswert um 1 steigt. Grob auch die Wahrscheinlichkeit, im Geld zu verfallen. „35 Delta“ = Betrag 0,35. |
| **Black-Scholes** | Standardformel für Optionspreise. Der Bot schätzt damit fehlende Deltas. |
| **IV (implizite Volatilität)** | Schwankung, die der Markt laut Optionspreisen erwartet. |
| **HV20 (historische Volatilität)** | Tatsächliche Schwankung der letzten 20 Handelstage, aufs Jahr gerechnet. |
| **IV/HV** | IV geteilt durch HV20. Ab 1,0 gilt die Prämie als ausreichend. |
| **ATM** | At the money: Strike nahe am aktuellen Kurs. |
| **VIX** | Erwartete Schwankung des S&P 500. Hoch = nervöser Markt. |
| **Tail-Risk-Score** | Deine eigene Einschätzung seltener, starker Verluste von 0 (ruhig) bis 1. Keine Datenquelle liefert ihn. |
| **Regime** | Zusammengefasste Marktlage (VIX, IV/HV, Tail-Risk). |

## Signale des Markt-Radars

| Begriff | Bedeutung |
|---|---|
| **SMA20 / SMA50** | Durchschnitt der letzten 20 bzw. 50 Schlusskurse. |
| **Kreuzung** | SMA20 wechselt über oder unter die SMA50. |
| **RSI** | Kennzahl von 0 bis 100 für das Tempo der Kursbewegung. Über 70 „überkauft“, unter 30 „überverkauft“. |
| **Ausbruch 20-Tage-Hoch/Tief** | Kurs über dem höchsten oder unter dem tiefsten Stand der letzten 20 Tage. |
| **Trend** | Einordnung aufwärts, abwärts oder seitwärts anhand der Durchschnitte. |

Signale beschreiben die Vergangenheit. Sie sind keine Kaufempfehlung.

## Kennzahlen im Trading-Journal

| Begriff | Bedeutung und Rechnung |
|---|---|
| **Equity** | Startkapital + realisiertes + unrealisiertes Ergebnis. |
| **Cash** | Verfügbares Geld laut Konto. |
| **Realisiert** | Ergebnis abgeschlossener Trades. |
| **Unrealisiert** | Ergebnis der offenen Position, wenn man sie jetzt schlösse. |
| **Mark-to-Market** | Bewertung zu aktuellen Kursen. |
| **Rendite** | (Equity − Startkapital) / Startkapital. |
| **Drawdown** | Abstand der Equity zum bisherigen Höchststand. **Max. Drawdown** = größter solche Abstand. |
| **Trefferquote** | Anteil der Trades mit Gewinn. |
| **Profit-Faktor** | Summe der Gewinne / Summe der Verluste. Über 1 = insgesamt Gewinn. „—“, solange es keinen Verlust gibt. |
| **Erwartungswert (Expectancy)** | Durchschnittliches Ergebnis je Trade. |
| **Rendite auf Risiko** | Ergebnis / maximaler Verlust des Trades, gemittelt. |
| **Haltedauer** | Zeit zwischen Einstieg und Ausstieg in Tagen. |
| **Gebühren (Fees)** | Modellierte Kosten je Leg. |
| **Slippage** | Nachteil zwischen erwartetem und erhaltenem Preis. |
| **Tail Loss** | Nur Backtest: Größe eines schlechten Ergebnisses (5. Perzentil). |

Eine hohe Trefferquote allein sagt wenig: Beim Put-Spread sind Gewinne oft klein und Verluste größer. Im Beispiel oben gleicht ein voller Verlust (380 USD) mehrere Gewinne aus.

## System und Sicherheit

| Begriff | Bedeutung |
|---|---|
| **Paper-Trading** | Handel mit Spielgeld. Es fließt kein echtes Geld. |
| **Shadow** | Entscheidungen werden berechnet, aber an keinen Broker geschickt. |
| **Live** | Echter Handel. In dieser Alpha nicht möglich. |
| **Sandbox-Broker** | Eingebauter Simulator, Fills sofort zum Limitpreis. |
| **Alpaca Paper** | Externes Übungskonto beim Broker Alpaca. |
| **Fill** | Ausführung einer Order. |
| **Limit-Order** | Order mit Höchst- bzw. Mindestpreis. |
| **GTC** | Good Till Cancelled: gültig bis zur Ausführung oder Löschung. |
| **Intent** | Vorschlag einer Order, noch vor der Prüfung. |
| **Risk-Gate** | Feste Regeln, die jeden Vorschlag zulassen oder blockieren. |
| **Fail-closed** | Bei fehlenden oder unklaren Daten wird nicht gehandelt. |
| **Kill-Switch** | Notschalter, der neue Orders stoppt. |
| **Snapshot** | Marktdaten zu einem Zeitpunkt. |
| **Point-in-Time** | Es werden nur Daten benutzt, die zum Entscheidungszeitpunkt bekannt waren. |
| **Audit-Log** | Protokoll aller Aktionen. Jeder Eintrag verweist per **Hash** auf den vorigen, Änderungen fallen auf. |
| **State-Datei** | Gespeicherter Kontostand (`var/paper_state.json`). |
| **Backtest** | Strategie auf vergangene Daten anwenden. |
| **Out-of-Sample** | Test auf Daten, die beim Festlegen der Regeln nicht benutzt wurden. |
| **Stresstest** | Rechnet zusätzliche Verluste ein. |
| **API / Endpunkt** | Schnittstelle bzw. einzelne Adresse des Servers. |
| **TUI / Dashboard** | Oberfläche im Terminal / im Browser. |
| **`.env`** | Lokale Datei mit Einstellungen und Schlüsseln. Nie weitergeben. |
