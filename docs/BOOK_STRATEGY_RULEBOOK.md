# Buch-Strategie-Regelwerk (deterministisch)

**Stand:** 2027-01-02 · **Quellen:** 5 PDFs (siehe §0) · **Maschinenlesbar:** [strategy_rulebook.json](strategy_rulebook.json) · **Code:** `src/app/strategies/book_*.py`, `book_rules.py`

> Keine Anlageberatung, keine Renditeversprechen. Alle Prozent-/Delta-/DTE-Werte sind **Buchwerte** (mit Kapitelangabe). Wo ein Buch keinen Wert definiert, steht `[NICHT DEFINIERT - Standardwert vorschlagen: …]` mit begründetem Vorschlag — das ist **keine** Buchaussage. Illustrative Beispiele (Royal, Lawrence Ch. 13) sind als solche gekennzeichnet und **keine** Regeln.

## 0. Quellen und Methode

| # | Datei | Autor | Umfang | Detailgrad |
|---|-------|-------|--------|------------|
| B1 | *Options Trading Income Backed by 5 Years of Data* | Rolf Strasse | 176 S., 2.435 Backtests (Nov 2021–Okt 2026, 52 Namen) | **Vollständig backgetestet** — alle Regeln exakt übernehmbar |
| B2 | *How to Turn Every Friday into Payday Using Weekly Options* | T.R. Lawrence | 159 S. | **Regelwerk mit Zahlen** (Delta, DTE, %, Stops) — übernehmbar |
| B3 | *All Market Trading Profits* | Karl Domm / Nick Ahrens | 187 S. | **Struktur exakt**, Management-Tabelle im PDF leer — teilweise [NICHT DEFINIERT] |
| B4 | *Options Trading 101* | James Royal | 260 S. | **Lehrbuch** — nur Auszahlungsstrukturen mit Beispielzahlen, keine Entry/Exit-Regeln |
| B5 | *Options Trading A to Z* (Book 2) | Rolf Strasse | **4 Seiten: nur Cover + 2 QR-Codes, kein Text** | **Keine extrahierbaren Regeln** (s. §5) |

**Legende:** `Buchwert` = wörtlich aus dem Buch. `[NICHT DEFINIERT - Standardwert vorschlagen: …]` = Buch schweigt; Vorschlag ist begründet, aber **nicht** vom Buch gedeckt. `Illustrativ` = Beispielzahl aus dem Buch, keine Regel.

**Implementierungsstatus (Repo):** `weekly14`, `weekly14friday`, `setforget100`, `monthlyetf`, `smallaccount`, `coveredcall`, `wheelput`, `kaching`, `kachingspread`, `amp122book`, `royalbullput`, `royalbearcall`, `royalbullcall`, `royalbearput` sind als deterministische Intent-Builder registriert (`create_strategy`). Bestehende Strategien `playbook3535` (Ch. 15 mit konservativer Anpassung, s. §6), `putspread`, `amp122` (älteres Template, nicht Buch-konstruktion) bleiben unverändert.

---

## 1. Strasse — *Income Backed by 5 Years of Data* (B1)

### Gemeinsamer Filter (Ch. 7) — gilt für S1–S4, S7

- **IV/RV-Filter:** Verkaufen nur wenn `IV(30d, ATM-nah) >= RV(20d)`, beide zum **Vortages-Schluss** (kein Look-ahead). Buch: Filter sagt an ~51 % der Tage „ja" (2022: 35 %). Effekt 35-35-35: Rendite gleich (8,8 % → 8,7 %), Worst Drop 21,9 % → 5,1 %; Trades 7.152 → 3.663.
- **Red Day:** Schluss < Vortages-Schluss → **3 Units** statt 1 (nur mit Filter; ohne Filter nicht getestet, Buch warnt ausdrücklich).
- **Earnings:** Backtests konnten Earnings nicht modellieren; Live-Regel (Ch. 19): **kein Trade, wenn Earnings in (heute, Verfall] liegen.**
- **Fills/Kosten (Backtest, Ch. 19/App. A):** Verkauf 2 % unter Last Trade; Take-Profit nur gezählt, wenn Option mind. 5 % unter Target handelte; $0,65/Kontrakt/Weg. GTC-Limit = Last Trade × (1 − Take-Profit). Beispiel: $6,47 → $4,21.
- **Sechs Kernnamen (Backtest):** NVDA, AVGO, MU, SMH, AMAT, SOXL. **Unit:** 1 % des Kontos als Cash-Collateral (3 % nach Red Day); bei vollem Cash: Skip. Kontrakte sind ganzzahlig — bei kleinen Konten wird geskippt (Ch. 18).

### S1 — Weekly Puts Held to Expiration (Ch. 14) · `weekly14`

- **Markterwartung:** Bullish/Neutral (Short Put), Niedrige Volatilität (Theta).
- **Setup:** 1× Short Put, **35-Delta, ~14 DTE**, Cash-Secured. Kein TP, **Hold to Expiry**; ITM am Verfall → Buyback vor Close, **kein Assignment**.
- **Entry:** IV/RV-Filter ja; Red Day → 3 Units; Earnings-Check; Cash frei.
- **Sizing:** 1 % Unit (3 % Red Day). Ø ~55 % Cash gebunden.
- **Exit:** Nur Verfall. Backtest: **21,6 %/Jahr, Worst Drop 8,6 %, 84,2 % Gewinner, 3.316 Trades** (2022: +13,1 %).
- **Pseudo-Code:**
```text
IF iv_20d_hv_ratio >= 1.0 AND NOT earnings_in_trade AND cash_free:
    units = 3 IF red_day ELSE 1
    qty = floor(equity * 0.01 * units / (strike*100)); IF qty < 1: SKIP
    SELL put(35Δ, ~14 DTE, qty)   # kein TP-Order
ON expiry: IF ITM: BUY back before close ELSE expire worthless
```

### S1-F — Friday-only Variante (Ch. 14) · `weekly14friday`

Wie S1, aber **nur letzter Handelstag der Woche**, Units **5 % (15 % Red Day)**. Backtest: **20,5 %/Jahr, DD 8,0 %, 694 Trades**. Variante 2 %-Units: 10,3 %/3,3 %.

### S2 — Red Day Put Playbook 35-35-35 (Ch. 15) · `playbook3535` (Repo, angepasst)

- **Setup:** 1× Short Put, **35-Delta, ~35 DTE**, Cash-Secured.
- **Entry:** IV/RV-Filter; Red Day → 3 Units; 1 %-Unit; Earnings-Skip.
- **Exit:** **GTC Buyback bei 35 % Profit** (65 % des Last Trade); sonst Hold to Expiry; ITM am letzten Tag → Buyback vor Close.
- **Backtest (Buch): 16,3 %/Jahr, DD 7,2 %, 96,5 % Gewinner, 3.485 Trades** (2022: +8,6 %). Ø ~38 % Cash gebunden. Füll-sensitivste Strategie (18,8 % beste / 11,3 % schlechteste Fills).
- **Repo-Abweichung:** `playbook3535` nutzt `red_day_multiplier=0.5` und 25 %-Cash-Cap statt Buch-3×/1 %-Unit (konservativ, s. §6). Buch-treue 3×-Sizing ist in `weekly14`/`setforget100` implementiert.

### S3 — Set and Forget, 100 Days (Ch. 16) · `setforget100`

- **Setup:** 1× Short Put, **30-Delta, ~100 DTE**, Cash-Secured.
- **Entry:** IV/RV-Filter; Red Day → 3 Units; 1 %-Unit.
- **Exit:** **GTC Buyback bei 20 % Profit** (80 % des Last Trade); sonst Hold.
- **Backtest: 11,3 %/Jahr, DD 11,6 %, 98,7 % Gewinner, 3.001 Trades** (2022: +4,0 %). Ø Win $262, Ø Loss $2.442 (Faktor ~9).
- **Variante monatlich:** nur 1. Handelstag/Monat, **10 % → 4,0 %/4,1 %; 20 % → 7,3 %/5,2 %**, kein Red-Day-Tripling. Buch-Empfehlung für Monats-Checker: Ch. 11 statt Ch. 16.

### S4 — Monthly ETF Put (Ch. 11) · `monthlyetf`

- **Setup:** 1× Short Put auf ETF, **30-Delta, ~30 DTE**, **ganzes Konto als Cash** (kein Margin), 1 Kontrakt/Monat.
- **Entry:** IV/RV-Filter; nächster Handelstag bei „nein"; Limit nahe Mid.
- **Exit:** Hold to Expiry; ITM am Verfall → Buyback vor Close **oder** Assignment → Wheel (S6).
- **Backtest SMH: 13,7 %/Jahr, DD 15,1 %, 90,7 %, 43 Trades** (2022: −3,8 % vs. SMH −34,3 %). **Variante 20-Delta: 9,7 %/12,0 %.** Quiet ETFs (XLP/XLRE/XLY): Prämien zu dünn.
- **Pseudo-Code:** `ON expiry: IF iv>=rv: SELL 1× put(30Δ, ~30 DTE) ELSE wait next day`.

### S5 — Covered Calls (Ch. 12) · `coveredcall`

- **Setup:** 1× Short Call pro 100 Shares, **20-Delta, ~45 DTE** (konservativ **15-Delta**). **Strike ≥ Cost Basis** (nie unter Basis verkaufen). Vor Verkauf: Earnings/Ex-Dividend prüfen (Early Assignment!).
- **Exit:** Hold to Expiry; ITM → Called Away (Gewinn) oder Buyback. Kein Rollen in Panik.
- **Backtest:** 45d/20Δ schlägt Halten auf **6/19** Namen, kleinerer DD auf allen 19. Fast-Wachstum (NVDA/MU/AVGO): Calls kosten 10–20 Punkte/Jahr. **Variante 30Δ/30d** (getestet, schlechter). Buch: „Lower delta, longer time" gewinnt fast überall.

### S6 — The Full Wheel (Ch. 13) · `wheelput`

- **Setup:** 30Δ Put **~30 DTE** (ganzes Konto Cash) → Assignment → 30d Call bei **max(30Δ, Cost Basis)** → Called Away → zurück zu Puts. Basis = Strike − Prämie.
- **Varianten (getestet):** Calls über Basis schlagen 30Δ-egal auf **45/52**; Shares halten schlägt Verlust buchen auf **45/52**; 50 %-TP schadet (NVDA 27,6 % vs. 29,7 % Hold). Wheel schlägt Halten auf 22/52, kleinerer DD auf allen 52.
- **Sizing:** 3–5 Namen, max ⅕–⅓ Konto pro Name. **Exit:** Hold to Expiry (kein TP). **Abbruch:** Geschäfts-Glaube verloren → Shares verkaufen (PYPL-Fall: 5 Jahre festgefahren).
- **Pseudo-Code:**
```text
IF no shares: SELL put(30Δ, ~30 DTE); ON expiry: IF ITM: take shares, basis = strike - premium
ELSE: SELL call(30d, strike = max(30Δ, basis)); ON expiry: IF ITM: called away, repeat
```

### S7 — Small-Account Single Put (Ch. 18) · `smallaccount`

- **Setup:** 1× Short Put, **30-Delta, 30 DTE**, **Take Profit 50 %**, IV-Filter, **ganze Kontrakte, 1× gleichzeitig**.
- **Getestet:** $5k/$10k/$25k/$50k. $10k auf billigem Sektor-ETF < T-Bills; $25k: NVDA 15,4 %/14,1 %, MU 16,6 %/15,5 %. Verlierer verlieren auf jeder Größe (INTC, PYPL).

### S8 — Rolling-Overlay (Ch. 9) — Default: KEIN Rolling

- **Trigger (optional):** Put **ITM bei T-2** ohne TP-Hit → Buyback + neuer Put **gleicher Strike, +35 DTE, für Credit**, max **3 Rolls** (1 Roll = schlechteste Variante: 2022 nur 4,3–5,5 % vs. 8,6 % ohne). Nur ~100/3.500 Trades betroffen. Return/DD: nie 16,3 %/7,2 %; 3× Hold 18,7 %/9,3 %; 3× Break-even 18,0 %/8,0 %. **Buch-Regel: nicht rollen; wenn doch, nur Namen, die man nach −30 % gern besitzt.**
- **Pseudo-Code:** `IF dte<=2 AND ITM AND NOT tp_hit AND rolls<3 AND would_own_after_30pct_drop: ROLL same strike +35 DTE for credit ELSE take loss`.

### S9 — Margin-Varianten (Ch. 18) — nur Vergleich, kein Start

35-35-35 auf Margin: **42,9 %/13,7 %** (2022: +23,7 %); Weekly auf Margin: **71,9 %/18,5 %** (2022: +37,6 %). Buch: erst ≥1 Jahr Cash + einen echten Drop überleben, dann langsam hochstufen. Nicht in IRA.

### S10 — Parameter-Leitern (Ch. 3/4/5/18) — für Backtests

| Parameter | Buchwerte (Buch) |
|-----------|------------------|
| Delta (35 DTE, TP 35 %) | 20Δ 10,0 %/7,7 %/98,6 % · 25Δ 12,3 % · 30Δ 14,4 % · **35Δ 16,3 %/7,2 %** · 40Δ 17,0 %/9,6 % · 45Δ 18,5 %/10,4 % · 50Δ 18,7 %/12,3 %/92,6 %. Ohne Filter: 50Δ → DD 39,6 % |
| DTE (35Δ, TP 35 %) | 7d 3,8 % · 14d 9,6 % · 21d 13,2 % · 30d 16,2 % · **35d 16,3 %/7,2 %** · 45d 15,0 % · 60d 16,7 % · 100d 18,0 %/17,3 %. 100d skippt 29 % Signale (Cash), 35d nur 5 % |
| Exit 14d | 25 %→6,0 % · 35 %→9,6 % · 50 %→14,4 % · 65 %→18,3 % · **Hold→21,6 %** (DD 3,8 %→8,6 %) |
| Exit 35d | 25 %→12,1 % · **35 %→16,3 %/7,2 %** · 50 %→19,2 % · 65 %→20,9 % · Hold→19,3 %/24,1 % |
| Unit-Größe | 10 %→19,0 %/29,6 % · 5 %→20,3 %/28,4 % · 2 %→18,4 %/15,9 % · **1 %→16,3 %/7,2 %** · 0,5 %→8,7 %/3,6 %. Praxis: ≤2 % pro Put, <50 % offen |
| Win-Rate-Falle (Ch. 6) | 30Δ/100d/TP 20 %/nie Verlust schließen: **97,5 % Win, DD 22,5 %**, Ø Win $272 / Ø Loss $2.560, Worst $8.552 |

**Buch-Fazit B1:** Vollständig deterministisch abbildbar — Delta/DTE/TP/Sizing/Filter/Exit sind exakt quantifiziert und backgetestet; Umsetzungsaufwand gering (nur Earnings-Daten + Fills realistisch modellieren).

---

## 2. Lawrence — *Turn Every Friday into Payday* (B2)

### L1 — Weekly Cash KaChing Formula (Ch. 7) · `kaching`

- **Markterwartung:** Bullish/Neutral (Short Put + Long Put Hedge), Niedrige Volatilität (Theta).
- **Setup (2 Legs, 1 Ticket):**
  - **Long Put (Insurance): ~120 DTE (90–120), nach nächstem Earnings, 25-Delta** (risk-on 35–40Δ; **Roll wenn Delta < 25 %**). Beispiel SCHW $74: $70 Put $4,20.
  - **Short Put (Income): 8 DTE (Do→Fr), ATM 50-Delta** ($1,28). Konservativ: **27Δ $0,58** (73 % Erfolg) / **38Δ $0,90** (62 %).
- **Entry:** Aktie mit Edge (aufwärts/seitwärts, 3-Monats-Bild, MA 20/50/100, Keltner/Bollinger); **nie durch Earnings** (Re-Entry 2–3 Tage danach); Long Put muss Earnings überleben.
- **Sizing:** **≤5 % Risiko pro Trade, meist 3 %** (Beispiel: $50k Konto, $1.500 max; $10k deployed, 6–7 Positionen). Max Loss/Kontrakt = (Short-Strike − Long-Strike − Weekly-Credit) × 100 = ($74−$70−$1,28)×100 = **$272**.
- **Exit:** **80 % der Prämie gebucht** (z. B. $0,60 → $0,12 Rest: „Würde ich das jetzt für $0,12 neu aufsetzen? Nein → raus"); **40–50 % in volatilen Märkten**. **Long Put 30 Tage vor Verfall schließen** (Theta beschleunigt). Ziel: 0,5 %/Woche/Trade ≈ 26 %/Jahr Cash.
- **Management:** Verlust in nächste Woche **rollen** (unbegrenzt, solange Edge intakt); bei neuem Low mit Volumen → raus. Assignment: Shares verkaufen + Long Put schließen.
- **Pseudo-Code:**
```text
IF edge_intact AND NOT earnings_in_short_leg AND long_put_expiry > next_earnings:
    qty = floor(equity*0.03 / ((shortK-longK-credit)*100)); IF qty<1: SKIP
    BUY put(25Δ, ~120 DTE) + SELL put(50Δ, 8 DTE)
IF short_value <= 0.20*credit: BUY back short (80% banked)
IF long_dte <= 30: CLOSE long put
IF short ITM near expiry AND edge_intact: ROLL to next week (same/1-2 strikes down)
```

### L2 — KaChing Double Dip (Ch. 9)

Wenn **80 % gebucht** oder **Short-Δ < Long-Δ**: früh schließen und **gleichwöchig höheren Strike** (Di) oder **nächste Woche** (Mi) neu verkaufen. YETI-Beispiel: +$1.785 extra (+68 %/Woche). Kein eigener Intent-Builder (Management-Regel auf L1).

### L3 — Supersize Long Call (Ch. 13)

Long Call, **gleiche Expiry wie Long Put**: **50Δ ATM** ($50/$3,97) · **70Δ 50/50 Intrinsic/Zeitwert** ($45/$6,80; IV $3,92/Zeit $2,94; 99 % der Trades) · **Deep ITM 94Δ** ($27,50/$19,68; Zeitwert = 1 % des Aktienkurses). **2–3 Kontrakte, unhedged** (nie 10 wie beim Put). [NICHT DEFINIERT - Standardwert vorschlagen: Stop −35 % wie L4, da Buch nur für Spreads einen Stop nennt.]

### L4 — Supersize Bull Call Vertical Spread (Ch. 13) · `kachingspread`

Buy $50 Call $3,97 / Sell $55 Call $1,87 → **Debit $2,10, Max Profit $290, BE $52,10, Max Loss $2,10**. **Stop −35 %** (10 Kontrakte: −$735). Monats-Variante: schnellerer Profit, weniger Zeit. 5W/5L → +$400; 4W/6L → −$100 (Buch-Math).

### L5 — Small-Account KaChing (Ch. 15)

Wie L1 mit **1 Kontrakt, max 3 KaChings/Woche** (Pattern-Day-Trader-Regel: 4+ Round Trips/5 Tage), **$1-Strike-Inkremente** bevorzugt (statt $5), 10–15 %/Monat via Verticals. $10k Konto: $1.500 Risiko = 15 % → auf 1 Kontrakt ($500/5 %) skalieren.

### L6 — Advanced-Definitionen (Ch. 13) — nur Strukturen, illustrative Zahlen

Long Call Diagonal ($40 Long 5M $3 / $45 Short 1M $1, Debit $2) · Bull Call Spread · Calendar (gleich Strike, Zeit-Arbitrage) · Iron Butterfly ($50, ±$5, Credit $2,00) · Long Put Diagonal · Bear Put Spread · Iron Condor ($100: $105/$110 + $95/$90, Credit $2,00, Max Loss $3,00) · Protective Collar · Married Put. **Keine Entry/Exit/Sizing-Regeln im Buch** → [NICHT DEFINIERT - Standardwert vorschlagen: wie L4 (Debit-Spread, Stop −35 %) bzw. wie L1 (Credit-Spread, TP 80 %)].

**Aktienfilter (Ch. 10):** ≥ $20, ≤ $400 (persönlich), kein AAPL, keine China-Aktien, aufwärts/seitwärts über 3 Monate, Sektor-Führer (IBD).

**Buch-Fazit B2:** Gut deterministisch abbildbar — Delta/DTE/Risiko-%/TP-%/Stop sind exakt; Umsetzungsaufwand mittel (Earnings-Kalender + Edge-/Chart-Filter sind die einzigen nicht-numerischen Teile).

---

## 3. Domm/Ahrens — *All Market Trading Profits* (B3)

### D1 — AMP 1-2-2 (Ch. 7.1) · `amp122book`

- **Markterwartung:** Neutral (nicht-direktional), alle 4 Regime (Bull/Sideways/Grind-Down/Crash).
- **Setup (1 Tranche, 5 Kontrakte, Single Ticket):** Underlying **SPX** (oder /ES; SPY = 1/10 Größe, 10× Commissions). **BUY 1× 30Δ Put, SELL 2× 18Δ Puts, BUY 2× 3Δ Puts („Teenies" Crash-Hedge)**, **~150 DTE**, **100–250 SPX-Punkte OTM**, Breiten **delta-basiert (dynamisch)**, Ziel **Δ-neutral** (30 − 36 + 6 = 0; Upper Long nachjustieren).
- **Entry:** [NICHT DEFINIERT - Standardwert vorschlagen: IV/RV-Filter wie B1 (IV ≥ RV), da Buch nur „Volatilitäts-abhängige Platzierung" nennt]. Single Ticket (kein Legging), GTC TP-Order sofort.
- **Sizing:** s. D4. **Exit:** [NICHT DEFINIERT - Standardwert vorschlagen: 50 % des Max Profit als GTC, analog zum Beispiel-Plan in D6].
- **Pseudo-Code:**
```text
upper = put(30Δ, ~150 DTE); middle = put(18Δ); lower = put(3Δ)
IF abs(+1*Δu -2*Δm +2*Δl) > 0.05: REPOSITION upper ELSE SKIP
SELL ticket(BUY 1 upper, SELL 2 middle, BUY 2 lower) + GTC TP
```

### D2 — Traditional Long Put BWB (Ch. 4)

Wie D1 ohne extra Teenies: **+1 / −2 / +1** (alle OTM Puts). Foundation-Struktur; allein short Vol → Crash-anfällig (deshalb D1).

### D3 — Campaign/Laddering (Ch. 7.4)

**4 Layer à ¼ des Max-Allocations**, gestaffelt über Wochen, älteste ersetzen. Diversifikation über Zeit/Volatilität; reife Layer (negatives Charm) schützen junge.

### D4 — Position Sizing (Ch. 7.3)

5-Schritte-Prozess: 1) 1 Tranche **≥8 Jahre** backtesten → 2) **Max Margin Requirement** (schlimmster Tag) → 3) Puffer **80 %** → 4) **Planned Capital = Max Margin / 0,80** (Beispiel: $6.000/0,80 = $7.500) → 5) Stresstest (Crash/Grind/Sideways/Bull). Größere Konten → kleinerer %-Einsatz.

### D5 — Margin (Ch. 7.2)

Reg-T 2:1 (volle Expiry-Risiko) vs. **Portfolio Margin (min $100k)** / **SPAN (min $2k)** (risiko-basiert). Beispiel Iron Condor: Reg-T $12.000 vs. PM/SPAN $5.000 → $1.000 Profit = 8,33 % vs. 20 %. **Profit Stacking:** Bonds + Optionen (doppelte Buying Power); mit Aktien **≤50 % konservativ** (Schwab max 85 %).

### D6 — Management (Ch. 7.5) — Tabelle im PDF leer!

Buch nennt nur Trigger-Arten: **Delta-Threshold** [NICHT DEFINIERT - Standardwert vorschlagen: ±0,10 Δ pro Tranche], **Opportunistic Add on Dips** [NICHT DEFINIERT - Standardwert vorschlagen: +1 Layer bei −3 % bis −7 % unter Entry], **VIX-Threshold** [NICHT DEFINIERT - Standardwert vorschlagen: VIX > 25 → keine neuen Layer]. **Beispiel-Plan (explizit „keine Empfehlung"):** Iron Condor, SPY, 2 %/Trade, 45 DTE, Shorts 1 SD, Longs $10 weiter, Adjust bei Touch/21 DTE, Exit 50 % Profit / 200 % Credit-Loss, max 3 Condors, 1 % Max Loss/Trade.

**Buch-Fazit B3:** Struktur/Sizing/Margin exakt abbildbar, Management nur als Trigger-Arten ohne Schwellen — Umsetzungsaufwand mittel-hoch (Schwellen selbst festlegen + backtesten).

---

## 4. Royal — *Options Trading 101* (B4)

**Gesamt:** Lehrbuch ohne Entry-Filter, Sizing oder Exits. Alle Zahlen unten sind **illustrative Beispiele** (ABC $40/6 Monate; XYZ $50 etc.) — **keine Regeln**. Nur die 4 Verticals sind als Struktur-Builder implementiert (mit [NICHT DEFINIERT]-Parametern).

| Strategie (Kap.) | Struktur (Buch-Beispiel, illustrativ) | Payoff |
|---|---|---|
| Long Call (4) | ABC $40: $42,50 Call 6M $2,50 (Basis); ITM $37,50 $4,50; OTM $47,50 $0,75 | BE $45,00; Max Loss Prämie; Upside unbegrenzt |
| Short Call (4) | Umgekehrt; Basis $42,50 $2,50 | Max $2,50; Verlust unbegrenzt |
| Long Put (4) | ABC $40: $37,50 Put 6M $2,50; ITM $42,50 $4,50; OTM $32,50 $0,75 | BE $35,00; Max = Strike − Prämie |
| Short Put (4) | Umgekehrt; Basis $37,50 $2,50 | Max $2,50; Verlust = Strike − Prämie |
| Covered Call (5) | XYZ $50: Sell $52,50 Call 4M $2,50 | Max $5,00/Aktie; Downside voll |
| Protective Put (5) | XYZ $50: Buy $50 Put 2M $1,25 (Variante $45 $0,50; 7–10 % unter Kurs) | Downside ≤ $1,25; Upside unbegrenzt |
| Synthetic Long (5) | XYZ $50: Buy/Sell $47,50 6M, Debit $2,50 | Wie Aktie; BE $50,00 |
| Synthetic Short (5) | XYZ $50: Sell/Buy $50 6M, $2,50/$2,50 | Wie Short; BE $50,00 |
| Long Straddle (5) | XYZ $50: $50 Call+Put 3M, $5+$5 | BE $40/$60; Max Loss $10 |
| Short Straddle (5) | XYZ $50: $50 2M, $3+$3 | BE $44/$56; Max $6; Verlust unbegrenzt |
| Long Strangle (5) | XYZ $50: $45/$55 3M, $2,50+$2,50 | BE $40/$60; Max Loss $5 |
| Short Strangle (5) | XYZ $50: $45/$55 3M, $3+$3 | BE $39/$61; Max $6 |
| Collar (5) | XYZ $50: $45/$55 2M, Call $1,50/Put $1,00 (Credit $0,50); Strikes 7–10 % | Capped beidseitig |
| Bull Call Spread (6) · `royalbullcall` | XYZ $45,50: $45/$47,50 3M, Debit $1,00 | Max $2,50 (150 %); BE $46,00 |
| Bear Put Spread (6) · `royalbearput` | XYZ $50: $50/$45 3M, Debit $1,80 | Max $3,20 (177,8 %); BE $48,20 |
| Bear Call Spread (6) · `royalbearcall` | XYZ $29,50: $30/$35 3M, Credit $1,50; Breiten $5–10 | Max $1,50; Max Loss $3,50; BE $31,50 |
| Bull Put Spread (6) · `royalbullput` | XYZ $30: $30/$25 3M, Credit $1,75; Breiten $5–10 | Max $1,75; Max Loss $3,25; BE $28,25 |
| Long Calendar Calls (6) | XYZ $85,50: $85, 1M Short/2M Long, Debit $0,90 | Max bei $85 (1. Verfall) |
| Long Diagonal Calls (6) | XYZ $83,50: $85 Long 2J / $90 Short 4M, Debit $9,80 („Poor Man's Covered Call") | Capped bis 1. Verfall, dann unbegrenzt |
| Long Butterfly Calls (7) | XYZ $50: $45/$50/$55 1M, Debit $2,05 | Max $2,95 bei $50; BE $47,05/$52,95 |
| Short Butterfly Calls (7) | XYZ $70: $65/$70/$75 1M, Credit $2,30 | Max $2,30; Max Loss $2,70; BE $67,30/$72,70 |
| Long Iron Butterfly (7) | XYZ $50: $45/$50/$55 2M, Debit $2,60 | Max $2,40; BE $47,40/$52,60 |
| Long Condor Calls (7) | XYZ $52,50: $45/$50/$55/$60 1M, Debit $3,20 | Max $1,80 ($50–$55); BE $48,20/$56,80 |
| Short Condor Calls (7) | XYZ $52,50: gleich, Credit $3,20 | Max $3,20; Max Loss $1,80 |

**Buch-Fazit B4:** Nicht deterministisch abbildbar — nur Payoff-Strukturen mit Beispielzahlen; für Backtests müssen alle Entry/Exit/Sizing-Parameter selbst definiert werden (Aufwand hoch, Wert als Struktur-Katalog).

---

## 5. A to Z (B5) — keine extrahierbaren Regeln

Die PDF-Datei enthält **4 Seiten ohne Text-Layer**: Seite 1 = Cover („Options Trading A to Z — Greeks, LEAPS & Spreads", Rolf Strasse), Seiten 2–3 = je ein QR-Code, Seite 4 = leerer Streifen. Es gibt **keine lesbaren Strategieregeln**; aus dem Cover-Text (LEAPS, Credit Spreads, Poor Man's Covered Calls, Multi-Strategy-Portfolios) lassen sich keine deterministischen Parameter ableiten. Keine Regeln erfunden.

**Buch-Fazit B5:** Nicht abbildbar — Datei enthält nur Cover/QR-Codes; vollständiges Buch erforderlich.

---

## 6. Repo-Abweichungen und Backtest-Hinweise

- `playbook3535` ≠ Buch-3×: Repo nutzt 0,5× Red-Day und 25 %-Cap (konservativ). Buch-treue Varianten: `weekly14` (3×, 1 %), `setforget100` (3×, 1 %).
- `amp122` (Repo-Template: 1×35Δ + 4 Shorts) ≠ `amp122book` (Buch: 1×30Δ/2×18Δ/2×3Δ). Nur letzteres ist Buch-konstruktion.
- Alle Short-Put-`max_loss`-Werte = Worst Case bei Underlying 0 minus Credit (ohne Fees/Assignment/Pin-Risk). AMP-`max_loss` = Risk-Budget-Cap (Sandbox) — Live-Adapter muss Broker-Margin validieren.
- Backtest-Reihenfolge: erst `weekly14` vs. `playbook3535` (Exit-Vergleich Ch. 5), dann `setforget100`, dann `kaching` (braucht 8-DTE- + 120-DTE-Quotes), dann `amp122book` (braucht 150-DTE-Quotes).
