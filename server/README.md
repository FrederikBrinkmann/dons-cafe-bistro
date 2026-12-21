# Don's Café — Bestell-Backend

Schlankes Flask-Backend, das

- die statische Website (`../index.html`, `../agb.html`, `../impressum.html`, `../datenschutz.html`, `../assets/`) direkt ausliefert,
- Catering-Bestellungen aus dem Formular auf der Website entgegennimmt (`POST /api/orders`),
- den Chef per **Matrix** (z. B. matrix.org, mit dem Element-Client) benachrichtigt — Bestätigen/Ablehnen per Emoji-Reaktion (✅/❌) auf die Bot-Nachricht,
- nach Bestätigung automatisch eine **PDF-Rechnung** erzeugt und sie dem Kunden per E-Mail zuschickt; Geschäftskunden mit Rechnungsanschrift bekommen zusätzlich eine **E-Rechnung (XRechnung 3.0, CII-XML)**.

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
        ├─ Chef reagiert mit ✅ → Status "bestaetigt", Rechnung ausstellen + ablegen, Bestätigungsmail
        │                         mit Rechnung an Kunden (Kopie an INVOICE_COPY_EMAIL)
        ├─ Chef reagiert mit ❌ → Status "abgelehnt", Absage-Mail an Kunden
        │    (außerhalb 08:00–18:00 wird die Reaktion vorgemerkt und um 08:00 ausgeführt)
        ├─ Chef schreibt „storno 57“   → Status "storniert", Stornorechnung an Kunden
        └─ Chef schreibt „rechnung 57“ → abgelegte Rechnung (erneut) an Kunden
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
   Nur Reaktionen und Befehle („storno 57“, „rechnung 57“) von diesem Account werden ausgeführt.
5. Ohne diese Werte funktioniert die Bestätigung nicht — Bestellungen gehen dann automatisch per
   **E-Mail-Fallback** an `STORE_NOTIFICATION_EMAIL`, müssen dann aber manuell bearbeitet werden
   (aktuell gibt es dafür noch keine Weboberfläche, siehe TODOs unten).

## SMTP einrichten

`.env` mit den Zugangsdaten eures Mail-Providers befüllen (`SMTP_HOST`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM`). Ohne `SMTP_USER` wird der Mailversand übersprungen (nur geloggt), die Website funktioniert aber weiter.

## Bestelltermine

Bestellen geht rund um die Uhr und an jedem Tag; ob Don annimmt, entscheidet er danach per Matrix.
Das Formular zeigt die nächsten `ORDER_DAYS_SHOWN` (Standard 21) buchbaren Tage als Auswahlleiste;
darunter öffnet „Anderes Datum im Kalender wählen“ einen Kalender für alle buchbaren Tage bis
`ORDER_MAX_DAYS_AHEAD` Tage im Voraus. Uhrzeiten gibt es von `ORDER_SLOT_START` bis
`ORDER_SLOT_END` (einschließlich) im Raster `ORDER_SLOT_STEP_MIN`, immer im 24-Stunden-Format und
nach Tageszeit gruppiert. Am ersten Tag erscheinen nur Uhrzeiten nach Ablauf von `LEAD_TIME_HOURS`;
ein Tag ohne freie Uhrzeit wird nicht angeboten. `ORDER_TIME_REQUIRED=true` macht die Uhrzeit zur
Pflicht. Ohne Uhrzeit zählt für die Vorlaufzeit die erste Uhrzeit des Tages: Am angebrochenen ersten
Tag muss der Kunde deshalb eine Uhrzeit wählen (das Formular zeigt „Bitte wählen (ab 14:15 Uhr)“).

Die Regeln liefert `GET /api/order-slots` an das Formular (`assets/order-slots.js`); `services/slots.py`
prüft jede Bestellung trotzdem selbst.

**Annahmezeit:** Bestellen geht immer; Annahme und Absage gehen nur zwischen
`ORDER_DECISION_START` und `ORDER_DECISION_END` (Standard 08:00 bis 18:00, Ortszeit Kiel) an den
Kunden, so wie es Formular und Eingangsbestätigung ankündigen. Reagiert Don außerhalb mit ✅/❌,
merkt der Bot die Entscheidung vor (`orders.pending_action`), bestätigt das in Matrix („wird um
08:00 Uhr ausgeführt“) und führt sie zu Beginn der nächsten Annahmezeit aus; eine spätere andere
Reaktion ersetzt sie. Die Matrix-Nachricht zu einer Bestellung, die außerhalb eingeht, kommt sofort
und trägt einen entsprechenden Hinweis.

## Rechnungen und E-Rechnung (XRechnung)

`services/einvoice.py` berechnet Netto, USt. und Brutto je Steuersatz; die PDF-Rechnung
(`services/invoice.py`) und die XRechnung verwenden dieselben Zahlen.

- **Preise:** Die Website zeigt Endkundenpreise inkl. USt. (`invoice.prices_include_vat: true`
  in `data/business.yaml`). Der bestellte Bruttobetrag bleibt exakt erhalten, die USt. wird je
  Satz herausgerechnet.
- **Steuersätze:** Jede Kategorie des Bestellformulars in `index.html` trägt eine Art:
  `<div class="prod-cat" data-kind="speisen">` bzw. `data-kind="getraenke"`. Die Bestellung
  speichert die Art je Position; `invoice.vat_rates` in `data/business.yaml` ordnet ihr den
  Satz zu (Speisen 7 %, Getränke 19 %). Ein neues Getränk in der Kategorie „Kaltgetränke“
  bekommt also automatisch 19 %. Ausnahmen je Produktname stehen unter `items`. Die
  Lieferpauschale (`delivery`) ist auf `"anteilig"` gestellt: Sie wird im Verhältnis der
  Warenwerte auf 7 % und 19 % verteilt (reine Speisebestellung: ganz 7 %); alternativ ein
  fester Satz `"7"` oder `"19"`. **Mit dem Steuerberater abstimmen.**
- **Gestaltung der PDF:** A4 nach DIN 5008 mit Logo, Website-Schrift Mulish (eingebettet) und
  Website-Farben; Fußzeile mit Anschrift, Kontakt, Steuernummer/USt-IdNr. und Bankverbindung,
  Seitenzahlen und Wiederholung des Tabellenkopfs bei langen Bestellungen. Logo und Schriften
  liegen in `data/invoice/` (Herkunft siehe `data/invoice/README.md`). Der Link zu den AGB
  kommt aus `website` in `data/business.yaml`.
- **Verkäuferdaten:** Name, Inhaber und Anschrift in `data/business.yaml`; Steuer- und
  Bankdaten nur in `.env` (`SELLER_VAT_ID` und/oder `SELLER_TAX_NUMBER`, `SELLER_IBAN`,
  `SELLER_BIC`, `SELLER_BANK`). Die E-Mail in der Rechnung ist `SELLER_EMAIL`, sonst `SMTP_FROM`.
  Eine USt-IdNr. muss „DE“ + 9 Ziffern haben; die persönliche 11-stellige
  Steuer-Identifikationsnummer ist dafür nicht zulässig und wird abgelehnt.
- **Wann gibt es eine XRechnung?** Nur wenn der Kunde im Bestellformular unter „Rechnung an
  eine Firma“ Firma, Straße, PLZ und Ort angibt, alle Positionen einen Preis haben und die
  Verkäuferdaten vollständig sind. Dann wird per Überweisung bezahlt (Frist
  `invoice.payment_days`, Standard 14 Tage). Fehlt etwas, wird nur die PDF verschickt und der
  Grund geloggt („Keine XRechnung für Bestellung …“). Käuferreferenz (BT-10) ist die
  angegebene Bestellnummer/Leitweg-ID, sonst „Bestellung <Nr.>“.
- **Bezeichnung auf der Rechnung** (§ 14 Abs. 4 Nr. 5 UStG): Der Kategorie-Block kann
  `data-invoice-prefix="Bagel"` tragen, ein Produkt `data-invoice-name="…"`. Aus „Cheddar“ wird so
  auf Rechnung und XRechnung „Bagel Cheddar“; Formular, Mails und Matrix behalten den Bestellnamen.
  Die Bezeichnung wird mit der Bestellung gespeichert.
- **Ablage (§ 14b UStG):** Jede ausgestellte Rechnung wird beim Ausstellen Byte für Byte abgelegt
  (`INVOICE_ARCHIVE_DIR`, Standard `server/instance/invoices/` im Docker-Volume): `RE-00057.pdf`,
  ggf. `RE-00057.xml` und `RE-00057.json` mit den eingefrorenen Rechnungsdaten (Positionen, Sätze,
  Beträge, Verkäufer- und Bankdaten). Abgelegte Rechnungen werden nie überschrieben; erneutes
  Versenden und Storno verwenden immer die Ablage. Scheitert die Ablage, geht keine Rechnung raus.
  Zusätzlich geht jede Rechnung als Bcc an `INVOICE_COPY_EMAIL` (sonst `STORE_NOTIFICATION_EMAIL`).
  **Der Ordner muss mitgesichert werden; die 8 Jahre Aufbewahrung sichert die Mail-Kopie bzw. die
  Buchhaltung, nicht die rotierende Server-Sicherung.**
- **Ohne Steuernummer keine Rechnung:** Fehlt `SELLER_TAX_NUMBER`/`SELLER_VAT_ID` (oder ist
  ungültig), meldet der Start einen Fehler im Log. Bestätigungen gehen dann ohne Rechnung raus
  („Die Rechnung schicken wir dir in einer separaten E-Mail“), Don bekommt in Matrix
  „Rechnung nicht versendet: Steuernummer fehlt“. Sobald die Nummer in `.env` steht und der
  Dienst neu gestartet ist, schickt „rechnung 57“ im Raum die Rechnung.
- **Storno (§ 14c UStG):** „storno 57“ im Raum storniert eine bestätigte Bestellung. War schon eine
  Rechnung ausgestellt, entsteht aus der abgelegten Rechnung eine Stornorechnung `ST-00057` (alle
  Beträge mit Minuszeichen, Verweis „Storno zu Rechnung RE-00057 vom …“; XRechnung mit TypeCode 381
  und Rechnungsbezug BT-25), wird abgelegt und dem Kunden mit Kopie geschickt. Eine geänderte
  Leistung (anderer Termin) also: stornieren und neu bestellen lassen.
- **Kontoinhaber:** `SELLER_ACCOUNT_HOLDER` muss genau dem Namen bei der Bank entsprechen
  (Empfängerüberprüfung bei Überweisungen seit 9.10.2025); er steht in der PDF und als
  Kontoname (BT-85) in der XRechnung. Ohne Angabe steht dort der Rechnungsname.
- **Schriften:** Namen und Anschriften in Kyrillisch, Griechisch u. a. setzt die PDF mit Noto Sans,
  Chinesisch/Japanisch/Koreanisch mit den Asienschriften von reportlab. Zeichen ohne Schrift (Emoji,
  Arabisch, Hebräisch) erscheinen als „?“, und Don bekommt dazu einen Hinweis in Matrix.
- **Datenbank:** Die neuen, optionalen Spalten (Firma, Rechnungsanschrift, Referenz, vorgemerkte
  Entscheidung, Stornodatum) werden beim Start automatisch in einer bestehenden `orders.db` ergänzt.
- **Prüfung:** `KOSIT_HOME=/pfad/zum/kosit python -m pytest server/tests -q` prüft die erzeugte
  XML zusätzlich mit dem KoSIT-Validator (validator.jar + XRechnung-Konfiguration unter
  `configuration/`). Getestet mit Validator 1.6.3 und Konfiguration XRechnung 3.0.2 (2026-08-31).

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
- [ ] `SELLER_VAT_ID` bzw. `SELLER_TAX_NUMBER`, `SELLER_IBAN`, `SELLER_BIC`, `SELLER_BANK`, `SELLER_ACCOUNT_HOLDER` in `.env` eintragen (siehe „Rechnungen“); ohne Steuernummer werden keine Rechnungen verschickt.
- [ ] `INVOICE_COPY_EMAIL` (Buchhaltungspostfach) setzen und `server/instance/invoices/` in die Sicherung aufnehmen.
- [ ] Steuersätze in `data/business.yaml` (`invoice.vat_rates`) und die Angabe „inkl. USt.“ in den AGB steuerlich prüfen lassen.
- [x] `agb.html` und `impressum.html` (im Repo-Root) fertig formuliert, ohne Platzhalter (anwaltliche Durchsicht empfehlenswert).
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
