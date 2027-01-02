# Alpaca-Import: echte Optionshistorie für den Backtest

Der Backtest läuft standardmäßig auf **synthetischen** Ketten. Dieses Modul holt
stattdessen echte Tagesschlusskurse von Alpaca und schreibt sie in das Format, das
`scripts/backtest_2y.py --data-dir` ohne Strategieänderung liest.

**Kurzfassung:** Die Optionspreise sind echt, die **Spanne ist modelliert**, das
**Open Interest fehlt** und die **IV ist zurückgerechnet**. Der Bericht sagt das
selbst im Kopf und in den Grenzen — er bleibt eine Näherung, keine
Performance-Aussage.

---

## 1. Was Alpaca liefert (und was nicht)

| Feld | Quelle | Ehrlichkeit |
| --- | --- | --- |
| Tagesschluss des Kontrakts | `/v1beta1/options/bars`, `timeframe=1Day` | echt (ab Februar 2024) |
| Basiswert-Schluss | `/v1beta1/stocks/{symbol}/bars` | echt |
| Kontraktstammdaten (Strike, Verfall, Typ) | `paper-api.alpaca.markets/v2/options/contracts` — **Trading-API**, nicht Datenhost | echt (aktiv **und** abgelaufen) |
| **Bid/Ask** | — | **nicht verfügbar** → modelliert |
| **Implizite Volatilität** | aus dem Schlusskurs invertiert (Bisection) | abgeleitet, kein Vendor-IV |
| **Open Interest** | `/v2/options/contracts` | nur **aktueller** Stand, nie historisch |
| **VIX** | ATM-IV der Kette | **Proxy**, nicht der amtliche VIX |
| Earnings-Termine | — | nicht enthalten (leer) |

Zwei Hosts, zwei Zuständigkeiten — das ist die häufigste Fehlerquelle: Bars und
Snapshots kommen von `data.alpaca.markets`, Kontraktstammdaten und Open Interest
von `paper-api.alpaca.markets`. Wer die Kontrakte beim Datenhost abfragt, erhält
einen 404, auch mit perfektem Key.

Zweite Falle am selben Endpunkt: Alpaca liefert dort standardmäßig **nur
`status=active`-Kontrakte**. Bereits verfallene Kontrakte sind `inactive` — ein
historisches Zeitfenster (z. B. `--start 2024-02-01 --end 2026-01-01`) enthält
also ausschließlich inactive Kontrakte, und eine reine active-Abfrage antwortet
leer (`no_contracts`). Der Import fragt deshalb beide Statuswerte ab und führt
die Ergebnisse dedupliziert zusammen.

Zum Tarif: Der kostenlose Basic-Plan enthält Optionshistorie, aber nur
15 Minuten verzögert und über den `indicative`-Feed, der laut Alpaca leicht
randomisiert ist („not for live trading"). `feed=opra` ist an ein Abo
(Algo Trader Plus) gebunden. Für einen Tages-Backtest ist `indicative` bewusst
die Voreinstellung; wer das Abo hat, setzt `--feed opra`.

**Bewusste Entscheidung:** Ohne historisches Open Interest wäre jede Strategie am
Risk-Gate gescheitert (`LIQUIDITY_LIMIT`), und der Import hätte leer ausgesehen.
Deshalb gibt es zwei Wege — beide sind im Bericht markiert:

* `--open-interest none` (Standard): Open Interest = 0, dafür das Risk-Profil
  `no-open-interest` beim Backtest (lockert **nur** diese eine Schwelle).
* `--open-interest current`: der heutige Stand als Proxy. **Nicht
  point-in-time** — er verrät implizit, welche Kontrakte heute noch leben, und
  darf nicht als historische Liquiditätsmessung gelesen werden.

## 2. Import starten

Voraussetzungen: Alpaca-Konto mit Market-Data-Zugang und ein Schlüsselpaar.
Akzeptiert werden — in dieser Reihenfolge — 

1. `--api-key` / `--api-secret`,
2. `APCA_API_KEY_ID` / `APCA_API_SECRET_KEY` (die Namen des Alpaca-SDK),
3. `ALPACA_PAPER_API_KEY` / `ALPACA_PAPER_API_SECRET` (die Namen, die dieses
   Repository in `.env` nutzt),
4. die `OPTINSHANDEL_`-Varianten davon.

Gelesen wird sowohl die **`.env`** in der Repo-Wurzel (bzw. im aktuellen
Verzeichnis, das gewinnt) als auch die Shell-Umgebung — die Shell hat Vorrang vor
der Datei. Ein `export` ist also nicht nötig, die Keys aus der `.env` genügen.
Das Skript nennt beim Start, welche Variable benutzt wurde (nie den Wert):

```
Authentifizierung: ALPACA_PAPER_API_KEY (.env / Shell)
```

Schlüssel werden nie geloggt, nie in Fehlermeldungen und nie in die Ausgabedateien
geschrieben — `repr()` maskiert sie.

```bash
export APCA_API_KEY_ID=...
export APCA_API_SECRET_KEY=...

# Erst zählen, nichts herunterladen (schnell, zeigt den Aufwand)
python scripts/fetch_alpaca_history.py --symbols SPY QQQ IWM \
    --start 2024-02-01 --end 2026-01-01 --estimate

# Dann der echte Lauf
python scripts/fetch_alpaca_history.py --symbols SPY QQQ IWM \
    --start 2024-02-01 --end 2026-01-01 \
    --out var/backtests/data --open-interest none
```

Ergebnis je Symbol:

```
var/backtests/data/SPY.json            # {"snapshots": [...]} — Backtest-Input
var/backtests/data/SPY.manifest.json   # Abdeckung + alle Annahmen
```

### Optionen

| Option | Standard | Bedeutung |
| --- | --- | --- |
| `--symbols` | `SPY QQQ IWM` | Basiswerte |
| `--start` / `--end` | `2025-01-01` / `2026-12-31` | Zeitfenster (ISO-Datum) |
| `--out` | `var/backtests/data` | Zielverzeichnis |
| `--feed` | `indicative` | `indicative` (kostenlos) oder `opra` (Abo) |
| `--open-interest` | `none` | `none` oder `current` (Proxy, siehe oben) |
| `--max-dte` | `105` | längste betrachtete Restlaufzeit |
| `--strike-window` | `0.15` | Strikes nur innerhalb ±15 % um den Basiswert |
| `--min-quotes` | `20` | Tage mit weniger Quotes werden übersprungen |
| `--spread-base` / `--spread-slope` / `--spread-cap` | `0.02` / `0.30` / `0.25` | Spread-Modell |
| `--min-volume` | `0` | Kontrakte unter diesem Tagesvolumen ignorieren |
| `--tail-risk-score` | `0.25` | Operator-Wert fürs Risk-Gate (0..1) |
| `--rate` | `0.04` | Zins für Black-Scholes |
| `--calls-per-minute` | `180` | Drosselung (Basic-Plan: 200/Minute) |
| `--estimate` | aus | nur zählen, keine Options-Bars laden |

Fällt ein Symbol aus (kein Zugang, keine Daten), endet das Skript mit Code 1 und
nennt den Grund — die übrigen Symbole werden trotzdem geschrieben.

## 3. Backtest auf den importierten Daten

```bash
python scripts/backtest_2y.py --data-dir var/backtests/data \
    --risk-profile no-open-interest --frequency daily
```

* `--risk-profile production` (Standard) = unveränderte Defaults.
* `--risk-profile no-open-interest` = nur `min_open_interest` wird auf 0 gesetzt.
  Alles andere (Spread-Grenze, Stale-Check, Kapital, Sperrzeiten) bleibt aktiv.

Der Bericht erkennt importierte Daten am Verzeichnis und schreibt statt des
Synthetik-Hinweises:

> Die Kurse stammen aus einem Alpaca-Import, die Optionspreise sind also echte
> Tagesschlusskurse. **Nicht** echt sind Spanne und Open Interest …

Zusätzlich steht in `summary.json` unter `data`:

```json
{"data_source": "imported", "data_dir": "var/backtests/data",
 "data_assumptions": {"bid_ask": "...modelled...", "open_interest": "...not available..."}}
```

Reicht das Fenster nicht für Train **und** Test (Walk-Forward), läuft der Bericht
weiter und weist die fehlende Partition als leer aus
(`split.complete = false`), statt abzubrechen.

## 4. Modellierung im Detail

**Spanne (Modell):** `spread = min(cap, base + slope · |ln(K/S)|)`, jeweils als
Anteil des Mittelpreises; Bid/Ask legen sich symmetrisch um den Schlusskurs.
Begründung: am Geld eng, außerhalb des Geldes breit — dieselbe Form, die auch die
synthetischen Ketten nutzen, damit ein Strategievergleich zwischen beiden
Datenquellen nicht an der Spanne scheitert. Die Werte sind **Annahmen**, keine
Messung; sie stehen im Manifest.

**IV (Bisection):** Der Schlusskurs wird über 80 Iterationen gegen
Black-Scholes (Zins 4 %, keine Dividende) invertiert. Liegt der Preis außerhalb
des arbitragefreien Bands, bleibt die IV `None` — der Kontrakt fällt aus der
Kette, statt einen erfundenen Wert zu liefern.

**Delta:** Black-Scholes-Delta aus derselben Rechnung, damit Delta und IV
konsistent sind.

**Regime:** `iv_20d_hv_ratio` = ATM-IV / realisierte 20-Tage-Volatilität,
`vix_level` = ATM-IV · 100 (Proxy), `tail_risk_score` = Operator-Wert,
`data_quality` = `COMPLETE` nur, wenn beide Volatilitätsgrößen vorliegen.

**Warm-up:** Für die 20-Tage-Volatilität werden 45 Kalendertage Basiswert-Bars
**vor** `--start` mitgeladen (nur zur Berechnung, nicht als Snapshot). Ohne diesen
Vorlauf wäre der erste Handelstag `INCOMPLETE` und vom Risk-Gate blockiert.

**Kein Look-ahead:** Alle Quotes eines Snapshots tragen exakt dessen `as_of`
(21:00 UTC des Handelstags), das Regime ebenfalls. Der erste Snapshot entsteht am
`--start`-Tag, nie davor.

## 5. Grenzen — bitte vor dem Interpretieren lesen

* **Spreads sind erfunden.** Ein Trade, der nur wegen einer zu engen modellierten
  Spanne profitabel ist, wäre real nicht profitabel.
* **Kein Open Interest.** Liquiditätsfilter des Gates greift nur über das Volumen.
* **`indicative`-Feed ist randomisiert** und 15 Minuten verzögert.
* **IV aus Schlusskursen** ist gröber als Vendor-IV (Close ≠ Mittelkurs).
* **Keine Dividenden, kein Terminkurs, keine Zuweisungen** (Assignment) —
  amerikanische Optionsausübung wird nicht simuliert, nur der Verfall.
* **Ein Snapshot pro Tag:** Intraday-Bewegungen und Ausführung innerhalb des Tages
  sind nicht abgebildet; Stops greifen auf Tagesbasis.
* Kurze Fenster ergeben wenige Trades — die Kennzahlen (PBO, DSR) sind dann
  Rauschen, nicht Evidenz.

## 6. Tests

Der Importer ist ohne Netz testbar: der HTTP-Transport ist injizierbar.

```bash
pytest tests/test_alpaca_history.py -q
```

Abgedeckt: Paginierung über `next_page_token` (auch die symbolweise Struktur der
Options-Bars), 401/429-Verhalten ohne Secret-Leak, fehlende Credentials,
IV-Roundtrip gegen Black-Scholes, Spread-Grenzen, `min-quotes`-Skip, Manifest-
Annahmen, Warm-up-Verhalten, Schreiben/Lesen über den Produktions-Loader und ein
kompletter Benchmark-Lauf auf importierten Daten. Die Fixtures in
`tests/fixtures/alpaca/` sind selbstkonsistent (Preise aus einer
Black-Scholes-Fläche), damit die IV-Inversion im Test wirklich prüft, was sie
verspricht.
