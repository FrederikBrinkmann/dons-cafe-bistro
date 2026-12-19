# Don's Café — Bestell-Backend

Schlankes Flask-Backend, das

- die statische Website (`../index.html`, `../agb.html`, `../impressum.html`, `../datenschutz.html`, `../assets/`) direkt ausliefert,
- Catering-Bestellungen aus dem Formular auf der Website entgegennimmt (`POST /api/orders`),
- den Chef per **Matrix** (z. B. matrix.org, mit dem Element-Client) benachrichtigt — Bestätigen/Ablehnen per Emoji-Reaktion (✅/❌) auf die Bot-Nachricht,
- nach Bestätigung automatisch eine **PDF-Rechnung** erzeugt und sie dem Kunden per E-Mail zuschickt.

Der alte Ordner `_flask-app/` ist ein Relikt der Vorgängerversion und wird von diesem Backend **nicht** verwendet.

## Architektur in Kürze

```
Kunde füllt Bestellformular aus
        │  POST /api/orders
        ▼
   Order in DB (status "neu")
        │
        ├─ Matrix-Nachricht an Chef ("mit ✅ bestätigen, mit ❌ ablehnen")
        │      (falls Matrix nicht konfiguriert/erreichbar: Fallback-E-Mail an STORE_NOTIFICATION_EMAIL)
        ▼
matrix_worker.py (separater Dauerprozess) hört per Matrix-Sync auf Reaktionen
        │
        ├─ Chef reagiert mit ✅ → Status "bestaetigt", PDF-Rechnung + Bestätigungsmail an Kunden
        └─ Chef reagiert mit ❌ → Status "abgelehnt", Absage-Mail an Kunden
```

Es gibt bewusst **keine** eigene Admin-Weboberfläche — Matrix (z. B. Element als App/Web-Client)
ist die Bestätigungs-Oberfläche für den Chef.

**Warum Matrix und keine Inline-Buttons wie bei Telegram?** Matrix hat kein standardisiertes
Button-Konzept, das in jedem Client funktioniert. Emoji-Reaktionen sind dagegen ein nativer,
überall unterstützter Matrix-Mechanismus (in Element: gedrückt halten auf die Nachricht →
Reaktion auswählen) und fühlen sich in der Praxis fast identisch an.

**Wichtige Einschränkung:** Der Raum zwischen Bot und Chef darf **nicht verschlüsselt** sein.
Verschlüsselte Matrix-Räume brauchen einen zusätzlichen Crypto-Stack (libolm/python-olm),
der hier bewusst nicht eingebunden wurde, um die Installation einfach zu halten. Beim
Anlegen des Raums in Element die Verschlüsselung explizit **deaktiviert** lassen.

## Setup (lokal)

```bash
cd server
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # danach .env mit echten Werten befüllen, siehe unten
python -m server.app   # NICHT "python app.py" — wegen relativer Imports als Paket starten
```

Wichtig: Das Backend muss als Paket (`server.app` / `server.matrix_worker`) gestartet werden, **vom Repo-Root aus** (`Dons Website/`), nicht aus dem `server/`-Ordner heraus:

```bash
cd "Dons Website"
python -m server.app
# in einem zweiten Terminal:
python -m server.matrix_worker
```

Danach ist die Website unter `http://127.0.0.1:8000` erreichbar.

## Matrix-Bot einrichten

1. **Bot-Account anlegen:** Auf matrix.org (oder einem eigenen Homeserver) einen zweiten Account
   registrieren, der als Bot dient, z. B. `@donscafe-bot:matrix.org`. → `MATRIX_USER_ID` in `.env`,
   Passwort → `MATRIX_PASSWORD` in `.env`. `MATRIX_DEVICE_ID` kann auf dem Default
   (`dons-cafe-server`) bleiben.

   *Hinweis:* Der Bot loggt sich bei jedem Start per Benutzername+Passwort ein, statt einen
   kopierten Access-Token zu nutzen — matrix.org gibt seit der Umstellung auf den Matrix
   Authentication Service (MAS) nur noch kurzlebige Tokens aus (Präfix `mat_`), die nach ein
   paar Stunden ungültig werden. Ein fest in `.env` hinterlegtes Passwort ist die stabile Variante.
3. **Raum anlegen:** Einen **unverschlüsselten** Raum erstellen (Verschlüsselung beim Anlegen
   explizit deaktiviert lassen — siehe Hinweis oben) und den Bot-Account hineinladen. Der Bot
   nimmt die Einladung beim nächsten Start von `matrix_worker.py` automatisch an. Die Raum-ID
   (Format `!abcDEF:matrix.org`, in Element unter Raumeinstellungen → Erweitert sichtbar)
   → `MATRIX_ROOM_ID`.
4. **Chef-ID eintragen:** Die Matrix-ID des Chefs (z. B. `@chef:matrix.org`) → `MATRIX_CHEF_USER_ID`.
   Nur Reaktionen von diesem Account werden als Bestätigung/Ablehnung gewertet.
5. Ohne diese Werte funktioniert die Bestätigung nicht — Bestellungen gehen dann automatisch per
   **E-Mail-Fallback** an `STORE_NOTIFICATION_EMAIL`, müssen dann aber manuell bearbeitet werden
   (aktuell gibt es dafür noch keine Weboberfläche, siehe TODOs unten).

## SMTP einrichten

`.env` mit den Zugangsdaten eures Mail-Providers befüllen (`SMTP_HOST`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM`). Ohne `SMTP_USER` wird der Mailversand übersprungen (nur geloggt), die Website funktioniert aber weiter.

## Docker

```bash
cd server
docker compose up --build
```

Startet zwei Container: `web` (Website + API) und `matrix-bot` (Sync-Prozess), beide teilen sich die SQLite-Datenbank über ein Docker-Volume.

## Offene TODOs vor dem Live-Gang

- [x] Echten Matrix-Bot-Account (Access-Token, Raum-ID, Chef-ID) in `.env` eintragen (siehe oben).
- [x] Echte SMTP-Zugangsdaten eintragen (Resend, Domain `raum5.tech` verifiziert — Testsetup, echte Geschäftsdomain folgt noch).
- [x] `STORE_NOTIFICATION_EMAIL` setzen (Fallback, falls Matrix mal ausfällt).
- [ ] In `services/invoice.py` den Platzhalter `"[Kleinunternehmerregelung gem. §19 UStG / USt-IdNr — bitte ergänzen]"` durch die echten Steuerangaben ersetzen.
- [ ] `agb.html` und `impressum.html` (im Repo-Root) juristisch prüfen lassen — beide enthalten bewusst markierte Platzhalter.
- [ ] Hosting-Ziel festlegen (Server/VPS mit Docker, Domain, HTTPS/Reverse-Proxy — hier noch nicht enthalten).
- [ ] `SECRET_KEY` in Produktion auf einen zufälligen Wert setzen.
- [ ] Optional: serverseitige Preisvalidierung gegen eine Menükarte einbauen (aktuell werden die vom Frontend gesendeten Preise übernommen — der Chef sieht die Bestellung aber vor jeder Bestätigung in Matrix und kann bei Unstimmigkeiten ablehnen/anrufen).

## Image-Auslieferung (CI → GHCR)

`.github/workflows/ci-publish.yml`:

- **PR & main:** Tests, Image-Build, Prüfung, dass keine `.env`/DB-Dateien im Image liegen, Container-Smoke-Test (`/ready`, `/health`).
- **Nur main (nach grünem Test):** Push nach `ghcr.io/frederikbrinkmann/dons-cafe-bistro:sha-<commit>` (+ `:main`) und signierte GitHub-Build-Provenance (Attestation) für den Image-Digest. Der Digest steht in der Job-Summary.

Der Server soll ausschließlich per Digest pullen (`image@sha256:…`) und vorher
`gh attestation verify oci://ghcr.io/frederikbrinkmann/dons-cafe-bistro@sha256:… --repo FrederikBrinkmann/dons-cafe-bistro` ausführen. Geheimnisse (`.env`) liegen nur auf dem Server, nie im Image.

Health-Contract: `GET /health` = Liveness, `GET /ready` = Readiness (DB + Website-Dateien; 503 sonst). Das Image hat einen `HEALTHCHECK` auf `/ready`.

**Noch offen (extern, nicht Teil dieses Repos):** Der Server-seitige Pull/Deploy-Mechanismus (z. B. Timer, der den neuen Digest verifiziert, pullt und per `docker compose` neu startet) ist nicht eingerichtet. Außerdem war `/dons/` bisher ein bekanntes 404; DNS/Reverse-Proxy müssen `/dons/` auf Port 8000 weiterleiten und das Präfix entfernen (strip prefix). Die Seite nutzt relative URLs (inkl. `api/orders`), daher funktioniert sie unter `/dons/` (mit Slash) und unter `/`.
