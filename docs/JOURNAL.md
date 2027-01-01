# Trading-Journal

Ein Bericht über dein Paper-Konto: Kennzahlen, Grafiken, jeder Trade, jede Entscheidungsart und deine Notizen. Er ist eine einzelne HTML-Datei ohne externe Inhalte, funktioniert offline und lässt sich drucken.

## Erstellen

| Weg | So geht's |
|---|---|
| **Auf Befehl** | `make journal` oder `python -m app journal --csv` |
| **Automatisch** | `bot` und `radar` schreiben die Datei nach jedem Kontoschritt neu |
| **Live im Browser** | `make serve`, dann http://localhost:8000/journal?refresh=60 |
| **Aus dem Monitor** | Taste `j` in `make tui-live` |

Ergebnis: `var/reports/journal.html`, beim Befehl mit `--csv` zusätzlich `journal.csv`.

- `?refresh=N` lädt die Seite alle N Sekunden neu (mindestens 5). Ohne den Zusatz steht die Seite still.
- Die gespeicherte Datei lädt sich nicht selbst neu; neu öffnen oder im Browser aktualisieren.
- **PDF:** Bericht öffnen, drucken, „Als PDF speichern“.
- **Excel:** `journal.csv` öffnen (Semikolon als Trennzeichen; Dezimalpunkt, in deutschem Excel ggf. beim Import einstellen).

## Notizen

```bash
make journal NOTE="SPY-Einstieg trotz Fed-Termin, beobachten"
python -m app journal --note "Regel eingehalten"
```

Notizen werden mit Uhrzeit in `var/paper_state.notes.jsonl` angehängt. Keine Passwörter oder Schlüssel eintragen. Im Text an `make` keine Anführungszeichen verwenden.

Sinnvolle Einträge: Warum habe ich den Tail-Risk-Score geändert? Was war ungewöhnlich? Habe ich eingegriffen?

## Aufbau des Berichts

| Abschnitt | Beantwortet |
|---|---|
| Hinweis zur Stichprobe | Reichen die Daten für ein Urteil? (unter 30 Trades: nein) |
| Kennzahlen | Wie steht das Konto? |
| Equity-Kurve | Wie hat sich der Kontowert entwickelt? |
| Drawdown | Wie tief waren die Rückgänge? |
| Ergebnis je Trade | Wie groß sind Gewinne im Vergleich zu Verlusten? |
| Kumuliertes Ergebnis | Wie summieren sich die Trades? |
| Monatsergebnis | Welche Monate waren gut? |
| Gewinner und Verlierer | Wie hoch ist die Trefferquote? |
| Ergebnis je Wert | Welche Basiswerte tragen bei? |
| Offene Position | Legs und **Payoff-Diagramm**: Ergebnis am Verfall je nach Kurs, mit Break-even |
| Handelsbuch | Alle abgeschlossenen Trades mit Ausstiegsgrund |
| Entscheidungen | Häufigste Gründe und die letzten 25 |
| Markt-Radar | Stärkste und schwächste Märkte, Signale (nur nach einem Radar-Lauf) |
| Notizen | Deine Einträge |
| System | Strategie, Bot-Status, Kill-Switch, Audit-Kette, Version |

Alle Begriffe und Formeln: [GLOSSAR.md](GLOSSAR.md#kennzahlen-im-trading-journal). Zeiten sind UTC (deutsche Winterzeit = UTC+1, Sommerzeit = UTC+2).

## Richtig lesen

1. **Stichprobe zuerst.** Mit höchstens einer Position und etwa 35 Tagen Laufzeit dauern 30 Trades viele Monate.
2. **Verlust vor Gewinn.** Vergleiche Ø Gewinn, Ø Verlust und Drawdown, nicht nur die Trefferquote.
3. **Optimistische Fills.** Der Sandbox-Broker füllt zum Limit. Echte Ergebnisse wären meist schlechter.
4. **Ausstiegsgrund.** `Gewinnziel` oder `Verfall`. Einen Stop-Loss gibt es nicht.
5. **Nichts gehandelt?** Das Entscheidungsdiagramm zeigt den häufigsten Grund.

## Abschalten und Pfad ändern

```bash
OPTINSHANDEL_JOURNAL_AUTO=false
OPTINSHANDEL_JOURNAL_PATH=var/reports/journal.html
```

Ein Fehler beim Schreiben des Journals wird gemeldet und stoppt den Bot nicht.

## Grenzen

- Nur das aktuelle Konto. `--fresh` beginnt neu; vorher die Datei kopieren, wenn du den alten Bericht behalten willst.
- Trades aus Sessions vor Version 0.1.0-alpha.10 haben keinen Wert und keine Legs („unbekannt“ bzw. „—“).
- Keine Steuerberechnung.
