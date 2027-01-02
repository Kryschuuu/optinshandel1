# Dashboard und Terminal-Oberfläche (TUI)

Drei Fenster auf dieselben Daten:

| Oberfläche | Start | Zeigt |
|---|---|---|
| Dashboard (Browser) | `make serve` | Den laufenden Bot oder Radar |
| Monitor (Terminal) | `make tui-live` | Den laufenden Bot oder Radar |
| Replay (Terminal) | `make tui` | Eine **eigene Übung** auf Beispieldaten, nicht den Bot |

Keine davon holt selbst Marktdaten oder handelt. Das tun nur `bot` und `radar`. Läuft keiner, bleiben die Werte stehen.

## Dashboard

### Starten

1. Terminal 1: `make bot` oder `make radar`.
2. Terminal 2: `make serve`.
3. Browser: http://localhost:8000. Beenden mit `Ctrl+C`.

**Sicherheit:** Die API lauscht standardmäßig nur auf `127.0.0.1`. Wer die Adresse erreicht, sieht alles und kann den Kill-Switch betätigen — nie ins Internet stellen. Für Netzwerkzugriff `OPTINSHANDEL_API_TOKEN` setzen: alle geschützten Endpunkte verlangen dann den Header `X-API-Token`, das Dashboard fragt das Token einmal pro Browser-Session über einen Dialog ab (es bleibt nur in `sessionStorage`) und `python -m app serve` startet sonst gar nicht erst bei nicht-lokalem Host. Zusätzlich immer ein authentifizierendes Gateway vorschalten.

### Kopfzeile

- **Verbindungspunkt:** ob der Server antwortet.
- **Auto** und Intervall (5, 15, 30 s): automatisches Neuladen.
- **Journal:** öffnet den Bericht in einem neuen Tab, lädt sich jede Minute neu.
- **Aktualisieren:** sofort neu laden.

### Bereiche (linke Leiste)

| Bereich | Was du siehst | Worauf achten |
|---|---|---|
| **Übersicht** | Statuszeile des Bots und Kennzahlen (Equity, Ergebnis, Cash, Margin, Drawdown) | Ist die Statuszeile aktuell? Bei abweichendem Startkapital erscheint ein Hinweis. |
| **Markt-Radar** | Options-Scan je ETF und alle beobachteten Märkte mit Signalen | Spalte „Status“: `Kandidat` oder der Ablehnungsgrund |
| **Equity-Verlauf** | Kurve; Maus darüber zeigt Zeit und Drawdown | Starke Einbrüche |
| **Offene Positionen** | Legs, Einstiegs-Cashflow, Bewertung, Status | Unrealisiertes Ergebnis, vollständige Bewertung |
| **Geschlossene Trades** | Ein- und Ausstiegs-Cashflow, Ergebnis, Kosten | |
| **Decisions & Events** | Jede Entscheidung; Suche und Statusfilter | Der Risk-Code erklärt, warum nichts passiert ([Gründe](ANLEITUNG.md#warum-handelt-er-nicht)) |
| **Audit & System** | Zustand der Audit-Kette, Health, Rohdaten | „Kette“ muss geprüft und in Ordnung sein |
| **Trading-Journal ↗** | Der Bericht, siehe [JOURNAL.md](JOURNAL.md) | |

Der Bereich „Audit & System“ zeigt das Log des **Servers**. Das Log von `bot`/`radar` (`var/audit/paper.sqlite3`) prüft das Journal unter „System“.

*Cashflow-Vorzeichen:* positiv = Geld erhalten, negativ = Geld bezahlt.

### Kill-Switch

Unten in der linken Leiste.

- **Aktivieren:** Grund eingeben. Der Bot übernimmt das vor seinem nächsten Durchlauf.
- **Zurücksetzen:** genau `MANUAL_RESET` eingeben.

Der Kill-Switch stoppt **neue Orders**. Er schließt keine offene Position.

## Terminal-Monitor (`tui --live`)

Für Server ohne Browser oder wenn alles im Terminal bleiben soll.

```bash
pip install -e '.[tui]'     # einmalig
make tui-live               # oder: python -m app tui --live
```

Oben stehen Equity, Ergebnis, Anzahl Trades, Kill-Switch, die letzte Bot-Meldung und die Radar-Entscheidung. Darunter fünf Reiter (anklicken, oder Reiterleiste fokussieren und Pfeiltasten nutzen):

| Reiter | Inhalt |
|---|---|
| Position | Legs der offenen Position |
| Entscheidungen | Die letzten 100, neueste zuerst |
| Trades | Abgeschlossene Trades |
| Märkte | Radar-Märkte mit Signalen |
| Options-Scan | ETF-Kandidaten |

Neuladen alle 5 Sekunden.

| Taste | Wirkung |
|---|---|
| `r` | sofort neu laden |
| `j` | Journal schreiben, Pfad wird angezeigt |
| `k`, `k` | Kill-Switch ein/aus (innerhalb von 5 Sekunden bestätigen) |
| `q` | beenden |

Schließt du den Monitor, läuft der Bot weiter.

## Replay-TUI (`tui`)

Zum Lernen: Du siehst Schritt für Schritt, wie Strategie und Risk-Gate entscheiden.

```bash
make tui
# oder
python -m app tui --strategy putspread --data examples/my_snapshots.json
```

Optionen: `--strategy`, `--data` (ohne Angabe: eingebaute Testdaten), `--interval 0.8` (Sekunden beim Abspielen), `--initial-equity`, `--risk-budget`, `--base-quantity`.

| Taste/Knopf | Wirkung |
|---|---|
| `s` Step | nächsten Snapshot verarbeiten |
| `p` Play/Pause | automatisch abspielen |
| `r`, `r` Reset | von vorn |
| `k` Kill-Switch | gilt **nur in dieser Übung** |
| `q` | beenden |

Die Übung speichert nichts, modelliert keine Gebühren oder Slippage und beeinflusst den Bot nicht.

## Probleme

| Anzeige | Lösung |
|---|---|
| `TUI requires 'textual'` | `pip install -e '.[tui]'` |
| Dashboard leer | Erst `make bot-fresh` oder `make radar-fresh` |
| Werte ändern sich nicht | Läuft `bot`/`radar` noch? Ist der US-Markt offen? |
| Port 8000 belegt | `OPTINSHANDEL_API_PORT=8001` in `.env` |
| Terminal zu klein | Fenster vergrößern (empfohlen ab 120 × 35 Zeichen) |
