# Dateien für die PDF-Rechnung

Werden von `server/services/invoice.py` eingebettet. Nicht öffentlich ausgeliefert.

- `logo.png`: Logo für weißes Papier. Schriftzug „DON'S“ in Dunkeloliv (#42452b) aus
  `_flask-app/unused-assets/logo-mark.png`, die farbige Tasse aus `assets/logo-mark-white.png`
  (beide 783×198 px, Spalten 0–497 bzw. 498–782). Auf 96 Farben reduziert, damit jede
  Rechnung klein bleibt (Logo im PDF etwa 30 KB).
- `Mulish-Regular.ttf`, `Mulish-Bold.ttf`, `Mulish-ExtraBold.ttf`: statische Schnitte
  (Gewicht 400, 700, 800) der variablen Website-Schrift `assets/fonts/mulish-latin.woff2`
  und `mulish-latin-ext.woff2`, mit fontTools instanziiert (`varLib.instancer`) und
  zusammengeführt (`fontTools.merge`). Lizenz: SIL Open Font License 1.1 (`Mulish-OFL.txt`),
  ohne reservierten Schriftnamen; Einbetten in PDFs ist erlaubt. reportlab bettet nur die
  benutzten Zeichen ein.
- `NotoSans-Regular.ttf`, `NotoSans-Bold.ttf`: Ersatzschrift für Namen und Anschriften in
  Schriften, die Mulish nicht enthält (Griechisch, Kyrillisch, Vietnamesisch u. a.). Teilmenge
  von Noto Sans 2.x (Latin, Griechisch, Kyrillisch), mit `fontTools.subset` ohne Hinting und
  ohne GSUB/GPOS erzeugt. Lizenz: SIL Open Font License 1.1 (`NotoSans-OFL.txt`).
  Chinesische, japanische und koreanische Zeichen setzt die Rechnung mit den
  Standard-Asienschriften von reportlab (STSong-Light, HYSMyeongJo-Medium, nicht eingebettet).
  Zeichen ohne Schrift (z. B. Emoji, Arabisch, Hebräisch) erscheinen als „?“; Don bekommt dann
  in Matrix einen Hinweis.
