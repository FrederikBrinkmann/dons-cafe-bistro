# Don's Café & Bistro — Website

Statische Website (eine Datei) für Don's Café & Bistro, Kiel.

## Struktur

```
index.html            → die komplette Website (HTML, CSS, JS in einer Datei)
assets/               → verwendete Bilder
  logo-mark-white.png   Logo (freigestellt, weiß)
  bagels.jpg            Hero-Bild
  cafe1–3.jpg           Café-/Galeriebilder
  catering.jpg          Catering
  zimtschnecken.jpg     Süßes
  fonts/                hier die echten Markenfonts ablegen (siehe unten)
_flask-app/           → altes Flask-Backend + ungenutzte Dateien (nicht für die Website nötig)
```

Öffnen: `index.html` einfach im Browser doppelklicken.

## Noch zu erledigen

1. **Catering-Formular verbinden (Formspree):**
   Auf formspree.io ein kostenloses Formular anlegen (Empfänger = Dons E-Mail), die
   Formular-ID kopieren und in `index.html` `YOUR_FORM_ID` ersetzen
   (Zeile mit `action="https://formspree.io/f/YOUR_FORM_ID"`).
   Für die automatische Kundenbestätigung in Formspree die „Autoresponse" aktivieren.

2. **Markenfonts (Smoothie & Basic Sans):**
   Die Font-Dateien als `assets/fonts/basic-sans.woff2` und `assets/fonts/smoothie.woff2`
   ablegen — sie werden dann automatisch genutzt. Solange sie fehlen, laufen nahe
   Web-Fallbacks (Mulish bzw. Permanent Marker).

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
