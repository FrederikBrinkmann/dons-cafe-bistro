# Don's Café & Bistro — Website

Mobile-first optimierte Website für Don's Café & Bistro, Kiel, mit Online-Bestellung
(Catering-Stepper), Chef-Bestätigung per Matrix und automatischer PDF-Rechnung.

## Struktur

```
index.html            → die komplette Website (HTML, CSS, JS in einer Datei), mobile-first
agb.html               → Allgemeine Geschäftsbedingungen (Muster, juristisch prüfen!)
impressum.html         → Impressum (/impressum)
datenschutz.html       → Datenschutzerklärung (/datenschutz)
assets/                → verwendete Bilder (komprimiert), Originale in assets/_originals/
  logo-mark-white.png    Logo (freigestellt, weiß)
  bagels.jpg              Hero-Bild
  cafe1–3.jpg             Café-/Galeriebilder
  catering.jpg            Catering
  zimtschnecken.jpg       Süßes
  fonts/                  selbst gehostete Webfonts (Mulish, Permanent Marker, mit Lizenz);
                          hier auch die echten Markenfonts ablegen (siehe unten)
server/                → Backend (Flask): liefert die Website aus + nimmt Bestellungen
                          entgegen (POST /api/orders) + Matrix-Bestätigung durch den
                          Chef + PDF-Rechnung per E-Mail. Siehe server/README.md.
_flask-app/            → ALTES Backend, Relikt der Vorgängerversion — wird nicht mehr
                          verwendet, bleibt nur zur Referenz liegen.
```

Die Website läuft nicht mehr eigenständig als reine Datei, sondern wird vom Backend in
`server/` ausgeliefert (`python -m server.app` bzw. Docker) — siehe `server/README.md`
für Setup, Matrix-Bot-Einrichtung und Deployment. Zum reinen Ansehen des Designs kann
`index.html` weiterhin direkt im Browser geöffnet werden, aber Bestellungen funktionieren
dann nicht (der Bestell-Button ruft `/api/orders` auf, das gibt es nur über das Backend).

## Bestell- & Bestätigungs-Ablauf

1. Kunde stellt sich im Catering-Stepper Produkte zusammen, akzeptiert die AGB und sendet ab.
2. Backend legt die Bestellung an (Status „neu") und schickt dem Chef eine Matrix-Nachricht
   mit der Bitte, mit „✅" zu bestätigen bzw. mit „❌" abzulehnen (Emoji-Reaktion; Fallback:
   E-Mail, falls Matrix nicht erreichbar).
3. Bestätigt der Chef in Matrix, bekommt der Kunde automatisch eine E-Mail mit PDF-Rechnung.
   Lehnt er ab, bekommt der Kunde eine höfliche Absage-Mail.

## Noch zu erledigen

1. **Backend live schalten** (siehe `server/README.md`): Matrix-Bot-Account + Access-Token +
   Raum-ID ✅ und SMTP-Zugangsdaten ✅ sind eingetragen (Testsetup mit `raum5.tech`, echte
   Geschäftsdomain folgt noch) — offen bleibt das Hosting-Ziel (Server/VPS, Domain, HTTPS/Reverse-Proxy).
2. **Markenfonts (Smoothie & Basic Sans):**
   Die Font-Dateien als `assets/fonts/basic-sans.woff2` und `assets/fonts/smoothie.woff2`
   ablegen — sie werden dann automatisch genutzt. Solange sie fehlen, laufen die
   selbst gehosteten Fallbacks Mulish bzw. Permanent Marker (`assets/fonts/fonts.css`).
   Bitte keine Schriften oder Karten von Google o. Ä. extern einbinden (Datenschutz).
3. **AGB & Impressum juristisch prüfen lassen** — beide enthalten bewusst markierte
   Platzhalter (`agb.html`, `impressum.html`), u. a. Steuerdaten und Widerrufsrecht.

## Catering-Eckdaten (in index.html hinterlegt)

- Echte Produkte & Preise aus der Speisekarte
- Warenkorb mit Gesamtsumme
- Abholung (kostenlos) oder Lieferung (pauschal 50 €)
- Beim Catering nur kalte Getränke
- Mindestbestellwert 50 € (Waren), 48 Std. Vorlauf
- Zimtschnecke/Kuchen: „Preis auf Anfrage" (kein Festpreis hinterlegt)

## Kontakt / Daten

Dreieckspl. 10, 24103 Kiel · Di–Fr 10–18, Sa/So 11–18 · Mo geschlossen
Tel. 0178 9303643 · Instagram @dons.cafe.bistro
