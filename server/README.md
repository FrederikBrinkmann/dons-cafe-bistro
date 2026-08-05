# Don's Café — Bestell-Backend

Schlankes Flask-Backend, das

- die statische Website (`../index.html`, `../agb.html`, `../impressum.html`, `../assets/`) direkt ausliefert,
- Catering-Bestellungen aus dem Formular auf der Website entgegennimmt (`POST /api/orders`),
- den Chef per **Telegram** benachrichtigt (mit „Bestätigen"/„Ablehnen"-Buttons),
- nach Bestätigung automatisch eine **PDF-Rechnung** erzeugt und sie dem Kunden per E-Mail zuschickt.

Der alte Ordner `_flask-app/` ist ein Relikt der Vorgängerversion und wird von diesem Backend **nicht** verwendet.

## Architektur in Kürze

```
Kunde füllt Bestellformular aus
        │  POST /api/orders
        ▼
   Order in DB (status "neu")
        │
        ├─ Telegram-Nachricht an Chef mit ✅/❌-Buttons
        │      (falls Telegram nicht konfiguriert/erreichbar: Fallback-E-Mail an STORE_NOTIFICATION_EMAIL)
        ▼
telegram_worker.py (separater Dauerprozess) pollt Telegram
        │
        ├─ Chef klickt ✅ Bestätigen → Status "bestaetigt", PDF-Rechnung + Bestätigungsmail an Kunden
        └─ Chef klickt ❌ Ablehnen   → Status "abgelehnt", Absage-Mail an Kunden
```

Es gibt bewusst **keine** eigene Admin-Weboberfläche — Telegram ist die Bestätigungs-Oberfläche für den Chef.

## Setup (lokal)

```bash
cd server
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # danach .env mit echten Werten befüllen, siehe unten
python -m server.app   # NICHT "python app.py" — wegen relativer Imports als Paket starten
```

Wichtig: Das Backend muss als Paket (`server.app` / `server.telegram_worker`) gestartet werden, **vom Repo-Root aus** (`Dons Website/`), nicht aus dem `server/`-Ordner heraus:

```bash
cd "Dons Website"
python -m server.app
# in einem zweiten Terminal:
python -m server.telegram_worker
```

Danach ist die Website unter `http://127.0.0.1:8000` erreichbar.

## Telegram-Bot einrichten

1. In Telegram den Bot **@BotFather** öffnen, `/newbot` senden, Namen vergeben. Du bekommst einen **Bot-Token** (Format `123456789:AA...`) → in `.env` als `TELEGRAM_BOT_TOKEN` eintragen.
2. Eine Nachricht (z. B. „Hallo") an deinen neuen Bot schicken (einmalig nötig, damit Telegram eine Chat-ID kennt).
3. Deine **Chat-ID** herausfinden — am einfachsten:
   ```bash
   curl "https://api.telegram.org/bot<DEIN_TOKEN>/getUpdates"
   ```
   In der JSON-Antwort steht `"chat":{"id": 123456789, ...}` — diese Zahl ist deine `TELEGRAM_CHEF_CHAT_ID`.
   (Alternative: den Bot `@userinfobot` anschreiben, der zeigt die eigene Chat-ID direkt an.)
4. Beide Werte in `.env` eintragen. Ohne diese beiden Werte funktioniert die Bestätigung nicht — Bestellungen gehen dann automatisch per **E-Mail-Fallback** an `STORE_NOTIFICATION_EMAIL`, müssen dann aber manuell bearbeitet werden (aktuell gibt es dafür noch keine Weboberfläche, siehe TODOs unten).

## SMTP einrichten

`.env` mit den Zugangsdaten eures Mail-Providers befüllen (`SMTP_HOST`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM`). Ohne `SMTP_USER` wird der Mailversand übersprungen (nur geloggt), die Website funktioniert aber weiter.

## Docker

```bash
cd server
docker compose up --build
```

Startet zwei Container: `web` (Website + API) und `telegram-bot` (Poller-Prozess), beide teilen sich die SQLite-Datenbank über ein Docker-Volume.

## Offene TODOs vor dem Live-Gang

- [ ] Echten Telegram-Bot-Token + Chat-ID des Chefs in `.env` eintragen (siehe oben).
- [ ] Echte SMTP-Zugangsdaten eintragen.
- [ ] `STORE_NOTIFICATION_EMAIL` setzen (Fallback, falls Telegram mal ausfällt).
- [ ] In `services/invoice.py` den Platzhalter `"[Kleinunternehmerregelung gem. §19 UStG / USt-IdNr — bitte ergänzen]"` durch die echten Steuerangaben ersetzen.
- [ ] `agb.html` und `impressum.html` (im Repo-Root) juristisch prüfen lassen — beide enthalten bewusst markierte Platzhalter.
- [ ] Hosting-Ziel festlegen (Server/VPS mit Docker, Domain, HTTPS/Reverse-Proxy — hier noch nicht enthalten).
- [ ] `SECRET_KEY` in Produktion auf einen zufälligen Wert setzen.
- [ ] Optional: serverseitige Preisvalidierung gegen eine Menükarte einbauen (aktuell werden die vom Frontend gesendeten Preise übernommen — der Chef sieht die Bestellung aber vor jeder Bestätigung in Telegram und kann bei Unstimmigkeiten ablehnen/anrufen).
