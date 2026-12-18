# Don's Café — Bestell-Backend

Schlankes Flask-Backend, das

- die statische Website (`../index.html`, `../agb.html`, `../impressum.html`, `../assets/`) direkt ausliefert,
- Catering-Bestellungen aus dem Formular auf der Website entgegennimmt (`POST /api/orders`),
- den Chef per **Matrix** (z. B. matrix.org, mit dem Element-Client) benachrichtigt — Bestätigen/Ablehnen per Emoji-Reaktion (✅/❌) auf die Bot-Nachricht,
- nach Bestätigung eine **PDF-Bestellbestätigung** (keine Rechnung) per E-Mail zuschickt.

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
        ├─ Chef reagiert mit ✅ → Status "bestaetigt", PDF-Bestellbestätigung an Kunden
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

### SQLite-Bestellnummern

Neu angelegte SQLite-Datenbanken verwenden für `orders.id` ausdrücklich
`AUTOINCREMENT`, damit gelöschte IDs nicht wiederverwendet werden. Das ist besonders
wichtig für ältere PDF-Rechnungsnummern im Format `RE-{order.id:05d}`.
`db.create_all()` migriert vorhandene Tabellen **nicht**: Eine bestehende Datenbank
ohne `AUTOINCREMENT` muss vor einem Löschen von Bestellungen separat nach überprüftem
Backup und mit Erhalt der bisherigen höchsten Nummer migriert werden. Tabellen nicht
einfach neu anlegen oder `sqlite_sequence` zurücksetzen. Externe Rechnungsnummern
müssen unabhängig davon durch den Rechnungssteller verwaltet werden.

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

## Private Bestellmetriken

`GET /internal/order-metrics` liefert ausschließlich aggregierte Prometheus-Gauges:
aktuelle Bestellungen nach Status (`neu`, `bestaetigt`, `abgelehnt`, `other`),
Anzahlen in den letzten 1/7/30 Tagen und feste EUR-Buckets der Bestellschätzung.
`abgelehnt` bedeutet keine fehlgeschlagene E-Mail oder fehlgeschlagene Zahlung;
solche Fehler und Zahlungen werden nicht erfasst. `total_estimate` ist ein vom
Client übermittelter Schätzwert, **kein Umsatz**. Metriken können bei kleinen
Gruppen Rückschlüsse ermöglichen und sind deshalb nicht öffentlich.

Standardmäßig ist der Endpoint deaktiviert (503). Für einen privaten Prometheus-
Collector `ORDER_METRICS_TOKEN_FILE` auf eine für den Webprozess lesbare Secret-Datei
mit mindestens 32 zufälligen ASCII-Zeichen setzen und bei jedem Scrape
`Authorization: Bearer <Token>` senden. Token nie in Git oder Dashboard-JSON
eintragen. Der Endpoint muss zusätzlich per privatem Netzwerk/Proxy isoliert und am
öffentlichen `/dons/`-Proxy gesperrt werden; bei hostübergreifender Übertragung TLS
und Zugriffsbeschränkung verwenden. Grafana liest nur Prometheus, niemals die
Bestelldatenbank. Die tatsächliche Netzwerk- und Secret-Konfiguration übernimmt der
Monitoring-Betreiber. Ein fehlender/ungültiger Token oder ein Datenbankfehler führt
nicht zu scheinbar erfolgreichen Nullwerten. Kein Schema- oder Datenbankupdate nötig.
Das Dashboard `monitoring/dons-orders-dashboard.json` kann nach sicherer Einrichtung
des privaten Scrapes in Grafana importiert und mit der Prometheus-Datenquelle verbunden
werden; es ist nicht automatisch bereitgestellt. Es nimmt einen einzelnen gemeinsamen
Bestellbestand und den Prometheus-Jobnamen `dons-orders` an; `up` zeigt nur Scrape-,
nicht E-Mail- oder Zahlungsfehler.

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
- [ ] Steuerliche Behandlung und tatsächliche Rechnungsangaben vor der Rechnungsstellung fachlich klären.
- [ ] `agb.html` und `impressum.html` (im Repo-Root) juristisch prüfen lassen — beide enthalten bewusst markierte Platzhalter.
- [ ] Hosting-Ziel festlegen (Server/VPS mit Docker, Domain, HTTPS/Reverse-Proxy — hier noch nicht enthalten).
- [ ] `SECRET_KEY` in Produktion auf einen zufälligen Wert setzen.
- [ ] Optional: serverseitige Preisvalidierung gegen eine Menükarte einbauen (aktuell werden die vom Frontend gesendeten Preise übernommen — der Chef sieht die Bestellung aber vor jeder Bestätigung in Matrix und kann bei Unstimmigkeiten ablehnen/anrufen).

## Image-Auslieferung (CI → GHCR)

`.github/workflows/ci-publish.yml`:

- **PR & main:** Tests inklusive KoSIT mit synthetischen Daten, ein Image-Build,
  Prüfung auf `.env`/DB-Dateien und Container-Smoke-Test (`/ready`, `/health`).
- **Nur main:** Das getestete Image wird als Workflow-Artefakt übertragen, nicht neu
  gebaut. Nach Prüfsumme und Image-ID-Prüfung wird ein Kandidat gepusht; dessen
  Registry-Konfigurationsdigest muss mit dem Konfigurationsdigest aus dem getesteten
  Archiv übereinstimmen (die Image-ID kann je nach Docker-Image-Store anders sein).
  Erst nach Attestierung und erfolgreicher Provenance-Prüfung werden `:sha-<commit>`
  und `:main` auf diesen Digest gesetzt und geprüft. Ein `candidate-*`-Tag ist kein
  freigegebenes Release. Der freigegebene Digest steht in der Job-Summary.

Der Server soll ausschließlich per Digest pullen (`image@sha256:…`) und vorher
`gh attestation verify oci://ghcr.io/frederikbrinkmann/dons-cafe-bistro@sha256:… --repo FrederikBrinkmann/dons-cafe-bistro` ausführen. Geheimnisse (`.env`) liegen nur auf dem Server, nie im Image.

Health-Contract: `GET /health` = Liveness, `GET /ready` = Readiness (DB + Website-Dateien; 503 sonst). Das Image hat einen `HEALTHCHECK` auf `/ready`.

**Noch offen (extern, nicht Teil dieses Repos):** Der Server-seitige Pull/Deploy-Mechanismus (z. B. Timer, der den neuen Digest verifiziert, pullt und per `docker compose` neu startet) ist nicht eingerichtet. Außerdem war `/dons/` bisher ein bekanntes 404; DNS/Reverse-Proxy müssen `/dons/` auf Port 8000 weiterleiten und das Präfix entfernen (strip prefix). Die Seite nutzt relative URLs (inkl. `api/orders`), daher funktioniert sie unter `/dons/` (mit Slash) und unter `/`.

## Separater XRechnung-Export

`/xrechnung/` ist ein geschütztes Formular für den Betrieb; es erstellt weder Bestellungen
noch sendet es E-Mails. Bestätigte Bestellungen können per Bestellnummer als Entwurf
geladen werden: nur Kundenname, Positionsnamen und Mengen werden übernommen und müssen
überprüft werden. Preise, Termine, Lieferkosten und Gesamtsumme werden nicht übernommen.
Eine bestätigte Anfrage
oder eine geschätzte Summe ist keine ausreichende Grundlage für eine Rechnung. Nur nach
Feststellung der tatsächlich vereinbarten Leistung und Rechnungsdaten manuell ausfüllen.
Die PDF-Bestätigung ist ausdrücklich keine Rechnung und enthält keinen Steuerplatzhalter.
Historisch versandte PDFs werden durch dieses Update nicht zurückgerufen oder berichtigt;
der Betreiber muss deren Behandlung gegebenenfalls selbst prüfen.

Der Export ist standardmäßig deaktiviert. Zur gezielten Inbetriebnahme:

1. Ausschließlich hinter HTTPS und zusätzlicher betrieblicher Zugriffsbeschränkung
   (z. B. VPN bzw. authentifizierter Proxy mit Rate-Limit) betreiben. Basic Auth allein
   schützt nicht ausreichend vor Passwortangriffen; niemals über unverschlüsseltes HTTP
   verwenden. Den Zugang nur Berechtigten geben.
2. `XRECHNUNG_USER` und ein zufälliges `XRECHNUNG_PASSWORD` (mindestens 24 Zeichen)
   als serverseitige Secrets setzen. Nicht in Git oder Chat ablegen.
3. KoSIT Validator **1.6.3** und XRechnung-Konfiguration **2026-08-31** (XRechnung
   **3.0.2**, CEN-Regeln **1.3.16**) von den offiziellen Releases beziehen,
   SHA-256 prüfen und nur lesbar in den Web-Container mounten:
   [Validator](https://github.com/itplr-kosit/validator/releases/tag/v1.6.3)
   `validator-1.6.3-standalone.jar`:
   `799e64befca97d4080e03608c80b85dd5a5ecc5f4ae4f35d1116ec2855b9a7c9`;
   [Konfiguration](https://github.com/itplr-kosit/validator-configuration-xrechnung/releases/tag/v2026-08-31)
   `xrechnung-3.0.2-validator-configuration-2026-08-31.zip`:
   `2530cd107c414511c5d0462ec10f886910395abfca820db82e83d70bf01221a8`.
   ZIP entpacken; `XRECHNUNG_VALIDATOR_JAR` auf die JAR-Datei und
   `XRECHNUNG_SCENARIOS` auf die darin enthaltene `scenarios.xml` setzen. Das
   Image enthält eine Java-Laufzeit, aber keine KoSIT-Dateien. Die KoSIT-Dateien müssen
   vom nichtprivilegierten App-Benutzer lesbar sein. Releases regelmäßig auf Aktualität
   prüfen und Aktualisierungen erneut testen.
4. Die notwendigen tatsächlichen Geschäfts- und Rechnungsdaten vom Rechnungssteller
   bereitstellen lassen; insbesondere Rechnungsnummer, Steuerkennung, Steuersätze und
   Käuferreferenz werden nicht erfunden. Bei Angabe einer Steuernummer statt einer
   USt-ID ist zusätzlich eine tatsächliche Verkäuferkennung (BT-29) erforderlich.
   Unterstützt sind ausschließlich inländische
   EUR-Rechnungen mit Überweisung, Stückpositionen und positivem Umsatzsteuersatz
   (Kategorie S). Befreiungen, Kleinunternehmer und andere Fälle benötigen eine andere
   Lösung. Das Formular begrenzt sich bewusst auf diesen Teilbereich.

Vor dem Export berechnet der Server die Nettosumme, Steuersummen und den Gesamtbetrag;
der Betrieb muss die Daten und diese Summen ausdrücklich prüfen und freigeben. Die
XML-Datei wird nur bei erfolgreicher lokaler KoSIT-Prüfung heruntergeladen. Die
technische Prüfung bestätigt weder tatsächliche Geschäftsangaben noch steuerliche oder
rechtliche Richtigkeit. Temporäre Prüfdateien liegen während der Prüfung in einem
privaten temporären Verzeichnis des Web-Prozesses und werden danach entfernt; darauf
achten, dass der temporäre Speicher ausreichend geschützt ist. Kein Schema- oder
Datenbank-Migrationsschritt ist erforderlich. Um das Feature zu deaktivieren, Zugang
oder Validator-Konfiguration entfernen und den Web-Prozess neu starten.

Für den isolierten Test der offiziellen Prüfung `KOSIT_TEST_JAR` und
`KOSIT_TEST_SCENARIOS` auf diese lokalen Dateien setzen und
`python -m pytest server/tests/test_xrechnung.py -q` ausführen. Ohne die Variablen
werden die KoSIT-Integrationstests als übersprungen angezeigt.
