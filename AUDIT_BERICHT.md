# Code- und Sicherheitsaudit — optinshandel1

**Repository:** <https://github.com/Kryschuuu/optinshandel1> · Stand: Commit `cf710b9` (`main`, gemergt PR #19)
**Auditiert am:** 2. Januar 2027 · **Version:** 0.1.0-alpha.15 · **Umfang:** ~22.700 Zeilen Python in `src/`, `tests/`, `scripts/` (vollständig gelesen bzw. gezielt analysiert) plus Konfiguration, Build- und Deployment-Dateien, Tests und Git-Historie

> **Bearbeitungsstatus (0.1.0-alpha.16):** Die Befunde 4.1, 4.2, 4.3, 4.5, 4.6, 5.1, 5.2, 5.3, 5.4, 7.3 und der pytest-Teil von 6 sind behoben (Details im CHANGELOG unter 0.1.0-alpha.16); Abschnitt 8 (Fehlerbehebungen) ist vollständig umgesetzt. Verbleibende, bewusst dokumentierte Restrisiken: 4.4 (Vendor-Query-Key, Vendor-API-Design), 4.7 (DSGVO-Vorsorge nur bei Mehrpersonenbetrieb nötig — dokumentiert), 7.1 (JSONL-Speicherprofil — SQLite-Adapter empfohlen, bleibt verfügbar), Pillow-CVE ohne verfügbaren Fix (siehe „Known limitations" im CHANGELOG).

---

## 1. Management-Zusammenfassung

**Gesamtbewertung: gut, mit einer klaren Betriebsschwelle.**

Das Projekt ist ein Options-Research- und Paper-Trading-Alpha (kein Live-Handel) und liegt in puncto Codequalität und Sicherheitshygiene deutlich über dem, was man von einer Alpha üblicherweise erwartet: strikte Pydantic-Schemata, Decimal-Geldlogik, ein deterministisches, fail-closed Risk-Gate, Hash-verkettete Audit-Logs, harte Paper-only-Guards beim Broker (PK-Schlüsselpräfix, Host-Allowlist, OCC-Symbolvalidierung), HTTPS- und Redirect-Schutz im Vendor-Transport, konsequentes Geheimnis-Masking (SecretStr, maskierte `repr`, secrets-freie Fehlercodes), 352 offline laufende Tests und eine bemerkenswert ehrliche Dokumentation (Modellannahmen sind überall offengelegt).

**Die wichtigsten Risiken in Priorität:**

1. **Die FastAPI/Dashboard-API hat keine Authentifizierung und bindet standardmäßig an `0.0.0.0`** — inklusive ungeschützter POST-Endpunkte für Kill-Switch und Paper-Ausführung sowie lesbarer Handels- und Audit-Daten. Die Doku warnt davor, aber der Default (`config.py:146`, `.env.example:25`, Dockerfile, Compose) widerspricht der eigenen Anleitung („nur lokal betreiben"). → **Hoch**, Behebung: sichere Defaults + Token-Auth.
2. **Kostenlose Zusatzrisiken in der Abhängigkeitsumgebung** (Pillow via optionalem `reportlab`-Extra, Setuptools, pytest) und **kein Lockfile, keine CI** — Supply-Chain- und Reproduzierbarkeitslücke. → **Mittel**.
3. **API-Schlüssel als CLI-Argumente** (`--api-key/--api-secret`) können über Prozessliste und Shell-Historie leaken. → **Mittel**.
4. **Unbegrenzte/limitlose Endpunkte** (`/api/v1/audit/events` lädt alle Events, keine Rate Limits, keine Body-Begrenzung) — bei Gateway-Betrieb ein DoS- und Datenexpositionsvektor. → **Mittel**.

**Datenschutz (DSGVO):** Das Projekt verarbeitet **keine Endnutzer- oder Einwilligungsdaten (Opt-in)**. Es liegen ausschließlich lokale Betriebsdaten des Operators an (Paper-Session-State, Trading-Journal mit Notizen, Audit-Events mit Freitext-Gründen, Broker-Account-IDs). Solange das Werkzeug rein lokal/einpersonig betrieben wird, besteht keine relevante DSGVO-Pflicht. Wird es hinter einem Gateway mehrpersonig betrieben, werden Audit-/Journal-Daten personenbeziehbar — dann Aufbewahrungs- und Löschkonzept ergänzen (→ Niedrig).

**Kein Kritischer Befund.** Es wurden keine injizierbaren Schwachstellen (SQL/Command/XSS), keine fest codierten Secrets, keine Secrets in der Git-Historie und keine unsichere Kryptografie gefunden. Die im Rahmen des Auftrags gemeldeten **Fehler wurden behoben** (siehe Abschnitt 8): der `no_contracts`-Abbruch bei historischen Alpaca-Importen und der unhandliche Traceback beim Backtest ohne importierte Daten.

---

## 2. Tech-Stack

| Ebene | Technologie |
|---|---|
| Sprache | Python ≥ 3.11 (getestet mit 3.11/3.14-Umgebungen des Operators) |
| Kern-Frameworks | Pydantic v2 / pydantic-settings, FastAPI, uvicorn |
| Datenanbindung | Eigene, stdlib-basierte HTTP-Adapter (`urllib`) für Alpaca (Market Data + Paper Broker), Massive (früher Polygon), Sugra; Yahoo via optionalem `yfinance`; Rotations-/Failover-Schicht |
| Persistenz | JSON-Snapshot-/State-Dateien, SQLite (Audit), JSONL (Audit), optionales `reportlab` für PDF |
| CLI/TUI | argparse; `textual` optional |
| Tests | pytest (352 Tests, offline, fixture-basiert, `filterwarnings=error`) |
| Lint | ruff (`E, F, I, B, UP`) |
| Deployment | Dockerfile (python:3.11-slim, Non-Root), docker-compose, Makefile |
| CI | **vorhanden nicht** (kein `.github/`) |

Architektur: sauber geschichtete Pakete (`data_layer` → `strategies` → `risk_gate` → `execution_engine` → `paper_session/paper_bot` → `api/tui/journal`), Adapter-Factories mit expliziter, fail-closed Auswahl, injizierbare Transporte (testbar ohne Netz).

---

## 3. Methodik und Prüfgrenzen

- **Vollständig gelesen:** `api/main.py`, `dashboard.html` (gezielt), `config.py`, `cli.py`, `journal.py`, `charts.py`, `paper_session.py`, `paper_bot.py`, `execution_engine/*`, `audit_monitor/*`, `vendor_transport.py`, `kill_switch_file.py`, `risk_gate/*`, `research_agent/*`, `data_layer/alpaca_history.py` (voll), `massive.py`, `sugra.py`, `failover.py`, `factory.py`, `cache.py`, `enrich.py`, `regime.py`, `expirations.py` (Auszüge), `backtest/engine.py`, `benchmark.py` (Kernpfade), `loader.py`, `suite.py`, `archive.py` (Auszüge), `utils.py`, `schemas.py` (Auszüge), Strategie-Factory/Basis, Skripte, Makefile, Docker-/Compose-/Env-Dateien, README, zentrale Docs.
- **Git-Historie:** vollständig (40 Commits) nach Secrets gescannt (alle 461 Blobs < 200 KB gegen Schlüssel-/High-Entropy-Muster) — **keine Treffer** (siehe 4.9).
- **Abhängigkeiten:** `pip-audit` gegen die Projektabhängigkeiten und -Extras ausgeführt (Ergebnis in 6).
- **Ausgeführt:** komplette Testsuite (352 bestanden, 2 skipped), ruff (0 Befunde), Reproduktion des gemeldeten Fehlers.
- **Nicht geprüft (Grenzen):** Live-Verhalten gegen echte Alpaca-/Massive-/Sugra-Endpunkte (Sandbox hat keinen Zugang zu diesen Hosts); Broker-/Vendor-seitige Semantik jenseits der offiziellen Doku;Betrieb hinter Reverse-Proxies; Docker-Runtime-Verhalten (Image nicht gebaut). Solche Punkte sind unten als *Vermutung* gekennzeichnet.

**Kennzeichnung:** ✅ = bestätigt (Code/Datei belegt) · ⚠️ = Vermutung/plausibel, nicht abschließend prüfbar.

---

## 4. Sicherheit

### 4.1 API ohne Authentifizierung/Autorisierung an `0.0.0.0` als Default — ✅ **Hoch**

**Belege:**

- `src/app/config.py:146`: `api_host: str = "0.0.0.0"`
- `src/app/cli.py:544-550` (`_serve`): `uvicorn.run(create_app(settings), host=settings.api_host, ...)`
- `.env.example:25`: `OPTINSHANDEL_API_HOST=0.0.0.0`
- `Dockerfile:15`: `CMD ["uvicorn", "app.api.main:app", "--host", "0.0.0.0", "--port", "8000"]`
- `docker-compose.yml:4-5`: `"8000:8000"` (publiziert auf allen Host-Interfaces)
- `src/app/api/main.py:154-179`: `POST /api/v1/kill-switch/activate` und `/reset` — **kein** Auth-Check; `:181` `/api/v1/audit/events` (alle Audit-Events), `:185` `/journal`, `:191` `/journal.csv`, `:212` `/api/v1/paper/session` — alle lesbar ohne Login.

**Auswirkung:** Jeder, der den Port erreichen kann (LAN, Docker-Host, bei fehlkonfigurierter Firewall auch das Internet), kann (a) den **globalen Kill-Switch aktivieren/lösen** (Betriebsmanipulation, Audit-Trail-Verfälschung durch Freitext-Gründe), (b) mit `EXECUTION_MODE=PAPER` **Paper-Orders** auslösen, (c) **Handelsdaten, Equity-Verlauf, Notizen und den vollständigen Audit-Log lesen**. Die Doku kennt das Risiko (`docs/API.md` „Sicherheit", `README.md` „Die API hat keine Authentifizierung: nur lokal betreiben (`OPTINSHANDEL_API_HOST=127.0.0.1`)") — aber der Default und die mitgelieferten Dateien tun genau das Gegenteil. CSRF ist durch CORS-Default (kein `CORSMiddleware` → keine Cross-Origin-Header) und JSON-only-Bodies praktisch abgedeckt; das entschärft den Browser-Vektor, nicht den Netzwerkvektor.

**Lösung (minimal-invasiv):**

1. Sichere Defaults: `api_host: str = "127.0.0.1"` in `config.py:146` und `OPTINSHANDEL_API_HOST=127.0.0.1` in `.env.example:25`. Docker/Compose dürfen bewusst `0.0.0.0` setzen (Container-intern ok, da Host-Publishing die Schwelle ist — dort `127.0.0.1:8000:8000` als Compose-Default dokumentieren).
2. Token-Auth als Front-Door (Beispiel):

```python
# src/app/api/main.py (Skizze)
import secrets

from fastapi import Depends, HTTPException
from fastapi.security import APIKeyHeader

_token_header = APIKeyHeader(name="X-API-Token", auto_error=False)

def require_api_token(settings: Settings, x_api_token: str | None = Depends(_token_header)) -> None:
    expected = settings.api_token_value()  # neues Settings-Feld: SecretStr | None
    if (
        not expected
        or x_api_token is None
        or not secrets.compare_digest(x_api_token, expected)
    ):
        raise HTTPException(status_code=401, detail="UNAUTHORIZED")

# Router mit Pflicht-Dependence erzeugen:
# application.include_router(secured_router, dependencies=[Depends(require_api_token)])
```

   (`secrets.compare_digest` statt `==` — konstante Zeit; Token aus Umgebung/Secret-Manager, nie in `.env` einchecken.) Ohne konfigurierten Token sollte die App bei `api_host != 127.0.0.1` den Start verweigern (fail-closed), konsistent mit dem Rest des Projekts.

### 4.2 API-Schlüssel als CLI-Argumente — ✅ **Mittel**

**Beleg:** `scripts/fetch_alpaca_history.py:81-82,89` (`--api-key`/`--api-secret` → `AlpacaCredentials.resolve(..., key_id=args.api_key, ...)`, `source="explicit"`).

**Auswirkung:** Kommandozeilen-Argumente sind für jeden lokalen Prozess über `/proc/<pid>/cmdline` lesbar und landen in Shell-Historien (`~/.bash_history`). Das dokumentierte Versprechen „Schlüssel werden nie geloggt" (`alpaca_history.py`, Modul-Docstring) wird damit umgangen — nicht durch die Anwendung, sondern durch die Aufrufform.

**Lösung:** Die beiden Flags als *veraltet* kennzeichnen (Deprecation-Warnung auf stderr, Entfernung in der nächsten Minor-Version) und nur `.env`/Umgebung erlauben; falls explizite Übergabe nötig ist: Interaktive Eingabe via `getpass` oder Reading aus einer Datei mit `0o600`. Kein korrigierter Kerncode nötig — die Env-Auflösung (`AlpacaCredentials.resolve`) ist bereits korrekt undPriorität der Umgebung ist sauber implementiert.

### 4.3 Unbegrenzte Endpunkte: Audit-Dump, keine Rate Limits, keine Body-Begrenzung — ✅ **Mittel**

**Belege:**

- `src/app/audit_monitor/sqlite.py:85-87` / `jsonl.py:86-88`: `list_events()` lädt **alle** Events (SQLite: `SELECT ... ORDER BY sequence` ohne LIMIT; JSONL: komplette In-Memory-Liste).
- `src/app/api/main.py:181-183`: `GET /api/v1/audit/events` serialisiert jede Event vollständig.
- `src/app/api/main.py:60-63` (`health` ruft `audit.verify()` → `verify_events` über alle Events, O(n) je Request).
- Keine Rate-Limiting-/Body-Größen-Middleware in `create_app`; `uvicorn` default (unbegrenzte Request-Größe).

**Auswirkung:** Bei Langzeitbetrieb wächst der Audit-Log; der Endpunkt wird langsam und liefert Mega- bis Gigabyte-Antworten (Speicher/Netz, DoS — kombiniert mit 4.1 auch unauthentifiziert). `verify()` auf `/health` macht jeden Health-Check O(n).

**Lösung:**

```python
@application.get("/api/v1/audit/events")
def audit_events(limit: int = 200, before_sequence: int | None = None) -> JSONResponse:
    limit = max(1, min(limit, 1000))          # harter Cap
    events = audit.list_events()               # Adapter-Methode list_events(limit=..., before=...)
    ...
```

  Zuzüglich: Cursor-Paginierung im AuditLog-Protokoll (`WHERE sequence < ? LIMIT ?`), Rate-Limit (z. B. `slowapi` oder Gateway-seitig), und für `/health` nur den O(1)-Tip-Check statt der Full-Chain-Verification (die `verify()`-Methode bleibt für explizite Checks).

### 4.4 Vendor-API-Key im Query-String (Massive/Polygon) — ✅ **Niedrig**

**Beleg:** `src/app/data_layer/massive.py:289` und `:318` (`query["apiKey"] = self._api_key`; Pagination über `next_url` entsprechend).

**Auswirkung:** Keys in URLs können in Proxy-/Server-Access-Logs oder Browser-Historie landen. Vendor-bedingt (Polygon/Massive-API-Design), die Keys verlassen das System nur Richtung vendor Host (HTTPS, Host-Allowlist `api.massive.com`/`api.polygon.io`, `massive.py:49-50`), und Fehler/Logs der Anwendung enthalten die URL nie (geprüft: `HttpError` trägt nur Status + numerischen Vendor-Code, `vendor_transport.py:23-47`). Restrisiko: nur beim Einschleusen eigener Proxies.

**Lösung:** Falls Massive einen Header akzeptiert, umstellen; sonst dokumentieren, dass vor den Adapter keine Logging-Proxy geschaltet wird. Aktuell ist der Umgang bewusst und sicher umgesetzt — nur als Restrisiko vermerkt.

### 4.5 Dateirechte der Betriebsdaten — ✅ **Niedrig**

**Beleg:** `src/app/paper_session.py` (`save_state`, `tmp_path.write_text(...)`), `src/app/paper_bot.py:158-168` (`status_path(...).write_text(...)`), `src/app/kill_switch_file.py:9-21`.

**Auswirkung:** `var/paper_state.json` (Konto, Trades, Account-ID), `var/reports/journal.html` und `var/kill_switch.json` werden mit umask-Standardrechten (meist `0644`) geschrieben. Auf Mehrbenutzer-Systemen lesbar für andere lokale Nutzer. Enthält keine Secrets, aber personenbezogene Handels-/Notizdaten.

**Lösung:** `os.open(..., os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)` bzw. nach dem Schreiben `os.chmod(path, 0o600)` für State-, Bot-Status- und Kill-Switch-Datei; `var/`-Verzeichnis auf `0o700`.

### 4.6 Fehlende Security-Header (Dashboard/Journal) — ✅ **Niedrig**

**Beleg:** `src/app/api/main.py` — kein Header-Middleware (`X-Content-Type-Options`, `Content-Security-Policy`, `X-Frame-Options` etc.); `/journal` (`:185`) und `/` (`:347`) liefern HTML inline.

**Auswirkung:** Lokal gering; hinter einem Gateway wären Defense-in-Depth-Header üblich. Das Dashboard selbst ist sauber: nur relative URLs, keine externen Skripte, dynamische Werte via `textContent` (geprüft: keine `innerHTML`-/`eval`-Treffer in `dashboard.html`; `journal.py`/`charts.py` escapen konsequent über `html.escape` — z. B. `journal.py:181-206`, `charts.py:11-30`).

**Lösung:**

```python
@application.middleware("http")
async def security_headers(request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Content-Security-Policy"] = "default-src 'self'; img-src 'self' data:; style-src 'unsafe-inline'"
    return response
```

(Inline-CSS/JS im Dashboard erfordert `'unsafe-inline'` oder Nonce-Hashing; die Grafiken sind Inline-SVG, daher `img-src data:` bzw. weglassen.)

### 4.7 Datenschutz / DSGVO — ✅ **Niedrig** (bei rein lokalem Betrieb; ⚠️ mittel bei mehrpersonigem Betrieb)

**Beleg/Fundlage:** Keine Verarbeitung von Endnutzer- oder Einwilligungsdaten im Code (keine Opt-in-Speicherung, keine Cookies, keine Analytics, keine externe Übertragung von Nutzerdaten — Vendors erhalten nur Tickersymbole und API-Keys). Lokale Betriebsdaten: `var/paper_state.json`, `var/*.bot.json`, `var/audit/*` (Akteur + Freitext-Grund, z. B. `api/main.py:154-179` auditiert `command.reason`/`command.actor`), `var/reports/journal.html` inkl. Notizen (`journal.py:40-49`), `/journal.csv`-Export.

**Auswirkung:** Rein lokal/einpersonig: keine relevante DSGVO-Pflicht. Mehrpersonig (Gateway): Audit- und Journal-Daten sind personenbeziehbar (Handelsentscheidungen, Notizen) → Aufbewahrung, Löschung, Auskunftsprozess nötig; zusätzlich wird der Audit-Log dann zum Protokollierungsinstrument im DS-GVO-Sinne.

**Lösung:** Bei Multi-User-Betrieb: Aufbewahrungsfrist für `var/` definieren (z. B. Rotations-/Löschjob), Rollenkonzept, Lösch-Export-Befehle dokumentieren; Freitext-Gründe im Kill-Switch um Hinweis ergänzen („keine personenbezogenen Daten eintragen").

### 4.8 injizierbare Schwachstellen, unsichere Krypto, Debug-Modi — ✅ **keine Befunde (bestätigt)**

- **SQL:** Alle DB-Zugriffe parametrisiert (`audit_monitor/sqlite.py:49-52,84`; `journal.py:88-94` liest read-only via URI `?mode=ro`). Keine String-Interpolation in SQL.
- **Command Injection:** Kein `subprocess`/`os.system`/`eval`/`exec` im Produktionscode (Repo-weite Mustersuche: 0 Treffer).
- **XSS:** `journal.py` escapet alle dynamischen Zellen (`_table`/`_card`, `journal.py:181-206`), `charts.py` escapet alle Text-/Titel-Nodes (`charts.py:11-30`), Dashboard nutzt `textContent` (`docs/API.md` + Quelltext geprüft). Der `refresh`-Parameter (`api/main.py:185`) ist als `int` typisiert und auf ≥5 geclampt — keine Injection in `<meta http-equiv=refresh>` möglich (`journal.py:469`).
- **Pfad-Traversierung:** Nutzer-kontrollierte Pfade (`--data`, `--state`, `--output`, `--data-dir`) fließen in lokale Dateioperationen des Operators — nachgelagerte Writes sind `Path(...)`-basiert ohne `..`-Normalisierung, aber das ist ein lokales CLI-Kontext-Risiko (Operator schreibt in eigene Dateien), keine Remote-Schwachstelle. Der Archiv-Slug bereinigt unsichere Zeichen (`archive.py:33-36`).
- **Kryptografie:** SHA-256 für die Audit-Hash-Kette und Idempotenz-Keys (`utils.py:41-43`) — Integritätszweck, kein Passwort-Hashing im Spiel; keine schwachen Primitives.
- **Debug-Modi:** Keine Debug-Flags, kein `reload=True`, FastAPI ohne `/docs`-Exposure-Problematik (Docs-UI standardmäßig aktiv — bei Gateway-Betrieb via `docs_url=None` abschalten; ⚠️ Vermutung: lokal unkritisch, produktiv gering relevant).
- **Redirects:** Cross-Host-Redirects werden abgelehnt (`vendor_transport.py:79-86`) — sauber.
- **Schemata:** `AppModel`/`extra="forbid"`-Modelle, Decimal-Felder mit `gt/ge/le`-Bounds (`schemas.py:96-260`) — stabile Eingabevalidierung bis in die Vendor-Mapping-Schicht (`massive.py:76-95`).

### 4.9 Secrets im Code und in der Git-Historie — ✅ **keine Befunde (bestätigt)**

- Alle 461 Blobs der vollständigen Historie (40 Commits) gegen `*_KEY/SECRET/TOKEN`-Zuweisungen und High-Entropy-Muster gescannt: **nur Platzhalter** (z. B. `POLYGON_API_KEY=from-dotenv-file` in Doku-Kontext).
- `.gitignore:13-15` excludes `.env`/`.env.*` mit `!.env.example`; `.env.example:91-115` nennt nur Variablennamen, keine Werte.
- `SecretStr` für alle Vendor-Credentials (`config.py:59-104`), maskierte `repr` (`alpaca_history.py:187-189`, getestet in `tests/test_alpaca_history.py:111-120`), secrets-freie Fehlercodes über alle Adapter (`vendor_transport.py:23-47`, `alpaca_paper.py:70-93`, `massive.py:64-74`).

---

## 5. Codequalität

**Gesamteindruck:** konsistent hohe Qualität. Uniforme Sprache (deutscher Operator-Kontext, englischer Code), Type-Hints überall, `Decimal`-Geldarithmetik ohne Float-Abweichungen, klare Maschinen-Codes statt Freitext-Fehlern, faktisch kein toter Code (Legacy- aliase sind dokumentiert und getestet).

### 5.1 Duplizierte Black-Scholes-Implementierungen — ✅ **Niedrig**

**Belege:** `src/app/backtest/benchmark.py:112-130` (`black_scholes`), `src/app/data_layer/alpaca_history.py:556-571` (`_black_scholes_price`), `src/app/data_layer/enrich.py:33-38` (`black_scholes_delta`) — drei leicht unterschiedliche Implementierungen derselben Mathematik (jeweils mit eigener Norm-CDF).

**Auswirkung:** Wartungs- und Konsistenzrisiko (z. B. wenn künftig Dividenden/Early-Exercise ergänzt werden, wird eine Kopie vergessen). Aktuell numerisch konsistent.

**Lösung:** Eine Modulfunktion `app/research/black_scholes.py` mit `(price, delta)` und einheitlichen Guards; Adapter importieren sie.

### 5.2 Kleinere CLI-Ungereimtheiten — ✅ **Niedrig**

- `scripts/backtest_2y.py:131-136`: mit `--data-dir` werden unbekannte Symbol-Namen still akzeptiert und later als `FileNotFoundError` sichtbar (nach dem Fix in 8.2 mit klarer Meldung). Empfehlung: bei `--data-dir` existierende `<SYMBOL>.json` vorab prüfen und unbekannte Namen sofort melden; `SPY SPY` wird nicht dedupliziert (doppelter Lauf).
- `scripts/backtest_2y.py:159-166`: `Decimal(args.initial_equity)` etc. ohne Fehlerbehandlung — invalid input wirft `InvalidOperation`-Traceback. (Kleiner Fix analog zu `_decimal_arg` in `cli.py:61-70`.)

### 5.3 `.dockerignore`-Tippfehler — ✅ **Info**

**Beleg:** `.dockerignore:8` enthält `.var` (existiert nicht; gemeint ist vermutlich nichts — `.venv` ist bereits in Zeile 3 enthalten). Harmlos; Zeile kann entfernt werden.

### 5.4 Prozess: keine CI-Pipeline — ✅ **Mittel (Prozessrisiko, kein Codefehler)**

**Beleg:** kein `.github/`-Verzeichnis; `make test`/`make lint` existieren, werden aber von nichts erzwungen.

**Auswirkung:** Regressionen (wie der hier behobene `no_contracts`-Fall, der erst beim Live-Lauf auffiel) und CVEs in Extras bleiben unbemerkt.

**Lösung:** GitHub Actions (Beispiel unten, Abschnitt 9, Schritt 4).

---

## 6. Abhängigkeiten und CVEs (pip-audit, ausgeführt am 2027-01-02)

**Direkte Runtime-Abhängigkeiten** (`pyproject.toml:14-19`: pydantic, pydantic-settings, fastapi, uvicorn): **keine bekannten CVEs** im geprüften Stand. ✅

**Gefundene CVEs in der Umgebung/Extras** (bestätigt per `pip-audit` in einer installierten Umgebung mit allen Extras):

| Paket | Version | ID | Betrifft | Fix |
|---|---|---|---|---|
| pillow | 13.0.0 | CVE-2026-137940 | optional, wird durch `reportlab` (Extra `pdf`) benötigt (`pip show pillow` → Required-by: reportlab) | Pillow aktualisieren |
| pytest | 8.4.2 | PYSEC-2026-1845 | nur dev-Extra | pytest ≥ 9.0.3 |
| setuptools | 66.1.1 | PYSEC-2025-49, PYSEC-2026-1918, PYSEC-2026-3447, GHSA-xmj3-9gf7-h52w | System-/venv-Basis, keine direkte Projekt-Abhängigkeit | setuptools ≥ 84.1.0 (bzw. aktuelle Distribution) |

**Bewertung:** pillow/pytest betreffen Entwicklungsumgebung bzw. Nutzer, die `.[pdf]` installieren; die CVEs sind praktisch nur mit manipulierten Bilddateien/Plugins ausnutzbar — keine Runtime-Exposure über die App selbst (die App verarbeitet keine untrusted Bilder). Setuptools betrifft Build-Umgebungen. ⚠️ *Das Docker-Image wurde nicht gebaut; die dortige setuptools-Version ist abhängig vom Basis-Image.*

**Empfehlungen:**

1. Kein Lockfile: `pyproject.toml` nutzt Ranges (`>=X,<Y`) — Builds sind nicht bit-reproducibel. → `uv lock` / `pip-compile` einführen und `requirements.lock` committen; Dockerfile auf die Lock-Datei umstellen.
2. Dependabot/Renovate für `pyproject.toml` + Dockerfile-Basisimage aktivieren.
3. In `Dockerfile` vor `pip install`: `pip install --upgrade pip setuptools` (erledigt die setuptools-CVEs im Image-Kontext).

---

## 7. Leistung, Zuverlässigkeit, Race Conditions

### 7.1 Speicher/Latenz im Langzeitbetrieb — ✅ **Niedrig**

- `JsonlAuditLog` hält **alle** Events im RAM (`jsonl.py:17-33`) und verifiziert beim Start die komplette Kette. Bei langen Bot-Sessions (Events je Zyklus) wächst der Speicher linear. → Optional: rotierende JSONL-Dateien oder SQLite als Default für den Bot (SQLite-Variante ist bereits O(1) am Tip, `sqlite.py:32-39`).
- `verify()`/`list_events()`-O(n)-Punkte siehe 4.3.

### 7.2 2-Jahres-Backtest Speicherprofil — ✅ **dokumentiert und abgemildert**

- `benchmark.py:880-890` evictiert nicht-primäre Marktwelten aus dem Cache (Kommentar: „a daily 2-year world is ~400 MB"); `data_cache.clear()` nach der Second Pass (`benchmark.py:908`). Nachvollziehbar; für größere Läufe (`--seeds 5`) bleibt der Spitzenbedarf hoch — dokumentiert in `docs/BACKTEST_2Y.md`.

### 7.3 Threading — ✅ überwiegend korrekt; ⚠️ **eine theoretische Lücke (Niedrig)**

- Bestätigt korrekt gelockt: `KillSwitch` (RLock, `kill_switch.py` (RLock, 69 Zeilen gesamt)), beide AuditLogs (RLock), `PointInTimeCache` (RLock, `cache.py:12-52`), API-Counter (Lock, `api/main.py:62-63`).
- ⚠️ `ExecutionEngine._intents` (`IntentRegistry`, `engine.py:33-49`) ist ein plain dict ohne Lock. Die API-Endpunkte sind sync `def` und laufen im Threadpool — bei **gleichzeitigen** Requests ist ein Eviction-Race theoretisch möglich. Praktische Auswirkung ist minimal (CPython-GIL macht die Einzeloperationen atomar; Worst Case ist ein verlierender Cache-Eintrag, nicht Korruption; Idempotenz-Keys schützen die Broker-Seite). Behebung: `threading.Lock` in `IntentRegistry.remember/get`.

### 7.4 Resilienz — ✅ **positiv**

Exponential-Backoff nur für 429/5xx (`vendor_transport.py:157-197`), Rate-Throttle im Alpaca-Client (`alpaca_history.py:311-317`), Paginierungs-Budget (10.000 Seiten, `alpaca_history.py:390-396`), Failover-Rotation mit Cooldown (`failover.py`), Bot überlebt Vendor-/Broker-Fehler je Zyklus (`paper_bot.py:166-170`), State-Saves atomar via temp+replace (`paper_session.py:1249-1257`, `kill_switch_file.py:9-15`, `journal.py:487-496`).

---

## 8. Im Rahmen dieses Auftrags behobene Fehler

### 8.1 `no_contracts` bei historischen Alpaca-Importen (ursprünglich gemeldeter Fehler) — **behoben**

**Ursache (bestätigt, Alpaca-Doku + Code):** `AlpacaHistoryClient.option_contracts` (`src/app/data_layer/alpaca_history.py`) fragte `/v2/options/contracts` hardcoded mit `status=active` ab. Alpaca liefert dort standardmäßig **nur aktive** Kontrakte; bereits verfallene Kontrakte haben `status=inactive`. Ein komplett vergangenes Zeitfenster (`--start 2024-02-01 --end 2026-01-01`) enthält daher **nur** inactive Kontrakte → leere Antwort → `AlpacaHistoryError(no_contracts)` für SPY/QQQ/IWM. Das spätere Fenster (`--start 2026-02-01 --end 2026-12-01`) enthielt noch aktive Kontrakte und funktionierte — daher der asymmetrische Fehler im Log.

**Fix (Commit in diesem Branch):**
- `CONTRACT_STATUSES = ("active", "inactive")` neu (`alpaca_history.py:83-86`);
- `option_contracts(..., statuses=CONTRACT_STATUSES)` (`alpaca_history.py:421-457`) fragt beide Status ab, dedupliziert nach OCC-Symbol und wirft `no_contracts` erst, wenn **beide** Antworten leer sind;
- Validierung unbekannter Statuswerte vor dem ersten Request; `open_interest()` bleibt bewusst active-only (aktueller OI-Proxy);
- `docs/ALPACA_IMPORT.md` dokumentiert die Falle; CHANGELOG-Eintrag.
- Neue Tests: historisches Fenster (inactive-only), Deduplizierung, unbekannter Status, aktualisierte Request-Counts (`tests/test_alpaca_history.py`).

**Erwartetes Verhalten danach:** `python scripts/fetch_alpaca_history.py --start 2024-02-01 --end 2026-01-01 --estimate` zählt Kontrakte aus beiden Statusklassen und der anschließende Import läuft durch. ⚠️ *Gegen die Live-API konnte ich das in dieser Sandbox nicht verifizieren (kein Netz-Zugang zu `paper-api.alpaca.markets`); belegt ist die Korrektheit durch die offizielle API-Doku (status enum `active`/`inactive`) und die Fixture-Tests.*

### 8.2 `FileNotFoundError`-Traceback beim Backtest ohne importierte Daten — **behoben**

Der vom Fehlerlog begleitete zweite Abbruch (`backtest_2y.py --data-dir var/backtests/data` ohne importierte Dateien) endete in einem rohen Traceback. Jetzt: `scripts/backtest_2y.py` fängt `FileNotFoundError`/`ValueError` und druckt eine einzeilige Fehlermeldung mit dem konkreten Import-Befehl; `loader.py:14-18` nennt zusätzlich, wie die Daten erzeugt werden. Regressionstest: `tests/test_benchmark_2y.py::test_missing_data_dir_reports_a_clean_error_instead_of_a_traceback`.

**Teststand nach beiden Fixes:** 352 bestanden, 2 skipped, ruff sauber.

---

## 9. Tests und Dokumentation

### Tests — ✅ **stark, mit zwei kleinen Lücken**

- 352 Tests, komplett offline (Fixture-Transports statt Netz), decken genau die sicherheitsrelevanten Kernpfade ab: Paper-Guards und Fehler-Mapping des Broker-Adapters, Kosten-/Slippage-Buchhaltung, GTC-Reprice-/Reconcile-Pfade, Kill-Switch-Datei-Sync, Audit-Hash-Kette, Failover-Rotation, Risk-Gate-Codes, Dashboard-API (via TestClient), Journal-Rendering.
- `filterwarnings = ["error::DeprecationWarning"]` (`pyproject.toml`) — gute Frühwarn-Hygiene.
- **Lücke 1:** keine Coverage-Messung/-Schwelle (`make test` ohne `--cov`; `[tool.coverage.run]` existiert, wird aber nie angewendet). → `pytest --cov=src/app --cov-fail-under=85` als Ziel.
- **Lücke 2:** `scripts/backtest_2y.py`-Kernpfade (Archiv, PDF-Fallback) sind getestet, aber Skript-Argumentvalidierung (5.2) nicht vollständig; Live-Smoke-Tests sind sauber per `OPTINSHANDEL_LIVE_SMOKE=1` entkoppelt (`Makefile`).

### Dokumentation — ✅ **ausgezeichnet, ein Widerspruch**

- Umfangreich, aktuell und bemerkenswert ehrlich: `docs/ALPACA_IMPORT.md` (Modellannahmen-Feldtabelle), `docs/BACKTEST_2Y.md`, `docs/API.md` (inkl. verbindlichem Alpha-Sicherheitshinweis), `docs/INCIDENT_RESPONSE.md`, `docs/RUNBOOK.md`, `docs/ASSUMPTIONS_AND_RISKS.md`; CHANGELOG konsequent gepflegt.
- **Widerspruch (Teil von 4.1):** `README.md:54` und `docs/DASHBOARD_UND_TUI.md:21` empfehlen `OPTINSHANDEL_API_HOST=127.0.0.1`, während `.env.example:25` `0.0.0.0` ausliefert. Nach dem Fix in 4.1 ist der Widerspruch aufgelöst.
- Setup-Anleitung (`README.md` Schnellstart + `Makefile`) ist vollständig und offline-lauffähig (`make demo`).

---

## 10. Priorisierte nächste Schritte

1. **[Hoch] API-Absicherung (4.1):** Default `api_host=127.0.0.1` (`config.py:146`, `.env.example:25`), Token-Auth via `secrets.compare_digest`, Start-Verweigerung bei externem Binden ohne Token, Compose-Beispiel mit `127.0.0.1:8000:8000`.
2. **[Mittel] Audit-Endpunkt und Health entlasten (4.3):** `list_events(limit, before)` + Cursor-Paginierung, Cap in `/api/v1/audit/events`, `/health` auf O(1)-Tip-Check; Rate-Limit-/Body-Limit im Gateway oder via Middleware.
3. **[Mittel] CLI-Credential-Flags deprecaten (4.2):** Warnung ausgeben, Doku auf `.env`/Umgebung umstellen, Entfernung in nächster Minor-Version ankündigen.
4. **[Mittel] CI + Supply-Chain (5.4, 6):** GitHub Actions mit `make lint && make test && pip-audit`; Lockfile (uv/pip-tools); Dependabot für Abhängigkeiten und Basisimage.
5. **[Mittel/Niedrig] Abhängigkeits-Updates (6):** Pillow im `pdf`-Extra-Kontext aktualisieren, setuptools/pytest in Dev-Umgebung anheben; im Dockerfile `pip install --upgrade pip setuptools` vor dem Projekt-Install.
6. **[Niedrig] Härtung kleinteilig (4.5, 4.6, 7.1, 7.3):** `0o600` für `var/`-Dateien, Security-Header-Middleware, `IntentRegistry`-Lock, JSONL-Rotation bzw. SQLite-Default für Langzeit-Bot, `docs_url=None` hinter Gateways.
7. **[Niedrig] Codepflege (5.1, 5.2, 5.3):** Black-Scholes konsolidieren, `backtest_2y.py`-Argumentvalidierung ergänzen, `.dockerignore`-Zeile `.var` entfernen.
8. **[Niedrig] DSGVO-Vorsorge für Multi-User (4.7):** Aufbewahrungs-/Löschkonzept für `var/` dokumentieren, sobald das Werkzeug mehrpersonig betrieben wird.

---

*Bericht erstellt durch ein automatisiertes Audit (Arena.ai Agent Mode). Alle Befunde mit ✅ sind durch Datei-/Zeilenangaben im Checkout von Commit `cf710b9` belegt; ⚠️ markierte Punkte sind plausibel, aber in dieser Umgebung nicht abschließend verifizierbar.*
