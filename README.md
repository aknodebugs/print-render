# print-render
Fotorealistische Blender-Renderings von FDM-Drucken direkt aus Bambu-.3mf-Dateien.
Spezifikation und Arbeitsanweisungen: siehe CLAUDE.md.

## Stand
- [x] Meilenstein 1: 3MF öffnen, G-Code + Filament-Infos extrahieren (geslicte Datei)
- [x] Meilenstein 2: G-Code → Druckbahn-Geometrie in Blender, Kontrollbilder
- [x] Meilenstein 3: Material-Presets PLA, PETG HF, ABS, ASA CF **und alle CF-Filamente**
- [x] Komplette **Bambu-Filamentbibliothek** (45 Linien, 306 Farben) mit eigenen Presets
- [x] Meilenstein 4: Moods + feste Ansichten, Formate 16:9 / 9:16 / 1:1 / 4:5
- [x] Meilenstein 5: Turntable-Video (MP4, H.264) 16:9 + 9:16
- [x] Meilenstein 6: Moods `desk`, `dark`, `gaming` (RGB), `cozy` mit Scan-Assets, Physik-Anordnungen
- [x] Meilenstein 7: STEP/STL/OBJ/ungeslicte 3MF werden im Hintergrund mit Bambu Studio geslict
- [x] **print-render Studio**: Oberfläche (Dark Mode) + Leerlauf-Dienst mit Ordnerüberwachung
- [x] STEP-Baugruppen: zerlegt, je Teil geslict, zusammengebaut + auseinandergebaut gerendert
- [ ] Meilenstein 8: Add-on-Panel in Blender

## Einrichtung (einmalig)
```
python tools/fetch_assets.py
```
lädt die CC0-Assets von Poly Haven (Holz-, Leder-, Boden- und Wand-Scans, HDRIs, Modelle; 1,5 GB) nach
`assets/polyhaven/`. Danach läuft alles offline. Ohne Assets fällt die Szene auf prozedurale
Materialien zurück (deutlich weniger realistisch).

Für **STEP** braucht es OpenCASCADE (`cadquery-ocp`) in einer Python-Umgebung; gefunden wird
`PRINTRENDER_OCP_PYTHON`, sonst die Splitwerk-Umgebung (`%LOCALAPPDATA%\Splitwerk\venv`).

## Schnellstart
```
"C:\Program Files\Blender Foundation\Blender 5.3\blender.exe" -b -P render.py -- --input examples/Bambu_Spool_Weight_1C_100.gcode.3mf --mood desk
```
→ alle Anordnungen × Ansichten nach `output/<teil>/<mood>/` (Vorschau: 1920 px, Cycles adaptiv).

## print-render Studio (Oberfläche + Automatik)
Doppelklick auf **`print-render Studio.cmd`** (oder `pythonw studio\app.pyw`). Fenster schliessen = weiter im
Infobereich (Taskleiste). Braucht Python 3.12 mit PySide6.

| Reiter | Inhalt |
|---|---|
| Aufträge | Dateien/Ordner hineinziehen oder hinzufügen; Jetzt rendern, Pause, Abbrechen, Erneut, Ausgabe öffnen |
| Render-Einstellungen | Mood, Filament, Druckplatte, Anordnungen, Perspektiven, Formate, Qualität; Drucker, Düse, Schichthöhe, Wände, Füllung, beliebige Bambu-Werte |
| Automatik & Leistung | überwachte Ordner (neue/geänderte STEP automatisch), Leerlauf-Regeln, Nachtfenster, Sperrliste, Autostart |
| Galerie / Protokoll | fertige Bilder, Verlauf |

Leistungsregeln: gerendert wird nur im Leerlauf (Standard: 5 min ohne Eingabe) oder im Nachtfenster. Sobald
du arbeitest, ein Vollbild-Spiel läuft oder ein Programm der Sperrliste (Fusion, Bambu Studio, Blender-GUI,
Steam, OBS …) startet, wird Blender **angehalten** (sofort weiter, sobald frei). Dauert die Pause länger
(Standard 10 min), wird Blender beendet, damit der GPU-Speicher frei ist; später geht es mit
`--skip-existing` an der gleichen Stelle weiter. Blender läuft immer mit niedriger Priorität.
Zustand: `%LOCALAPPDATA%\print-render\` (config.json, jobs.json, studio.log).

## STEP-Baugruppen
Eine STEP mit mehreren Körpern wird automatisch als Baugruppe behandelt (`--single` schaltet ab):
1. zerlegt in ein STL je Körper; Schrauben, Muttern, Scheiben, Einschmelzmuttern, Dummies = Kaufteile
2. jedes Druckteil wie in Bambu Studio automatisch hingelegt (`--orient`) und geslict, parallel
3. Einbaulage zurückgerechnet (Bambu behält die Eckpunkt-Reihenfolge -> Kabsch-Registrierung)

Anordnungen: `assembled` (zusammengebaut, Kaufteile in Stahl/Messing sichtbar) und `exploded`
(auseinandergebaut, jedes Teil liegt so wie gedruckt auf dem Tisch, per Physik abgelegt).

## Druckplatte (Unterseite)
`--bed auto|smooth|textured`: Die erste Schicht ist flach auf die Platte gedrückt. Smooth PEI (High Temp
Plate) = glänzende, glatte Unterseite; Textured PEI = feine matte Körnung. `auto` liest die Platte aus der 3MF.

## Natürliche Variation
Jedes Bild weicht leicht ab (±7° Drehung, ±3,5° Höhe, ±8 % Brennweite, ±0,15 EV, Licht ±12°),
reproduzierbar je Datei und Ansicht – 30 Teile sehen nicht 1:1 gleich aus. Im Mood unter
`"variation"` einstellbar, `{"enabled": false}` schaltet ab.

## STEP/STL slicen und rendern (Meilenstein 7)
```
blender -b -P render.py -- --input gehaeuse.step --layer-height 0.16 --nozzle 0.4 --printer X1C --filament "PLA Matte/Kohlschwarz" --mood desk
```
| Option | Wirkung |
|---|---|
| `--printer` | X1C, X1E, P1S, P1P, P2S, A1, A1M, A2L, H2D, H2S, H2C, X2D (Standard X1C) |
| `--nozzle` | 0.2 / 0.4 / 0.6 / 0.8 mm |
| `--layer-height` | Schichthöhe; das passende Bambu-Prozessprofil wird gewählt, die Höhe exakt gesetzt |
| `--process` | Variante: Standard, Fine, Optimal, Strength, Draft |
| `--walls`, `--infill` | Wandanzahl, Füllung in % |
| `--set KEY=WERT` | jede Bambu-Einstellung, z. B. `--set seam_position=back --set ironing_type=top` |
| `--filament` | wählt Filamentprofil *und* Farbe/Material fürs Rendern |
| `--no-orient`, `--reslice` | Lage nicht automatisch optimieren / geslicte 3MF neu slicen |

Ablauf: STEP → STL (OpenCASCADE, 0,005 mm Sehnenfehler) → Bambu-Studio-CLI (`--orient`, `--arrange`,
Benutzer-Presets mit `inherits` + geänderten Werten) → `output/<teil>/slice/<teil>.gcode.3mf` → Rendern.
Die Bambu-CLI liest STEP selbst nicht („can not be parsed“), daher die Vernetzung vorab.

## Moods, Anordnungen, Belichtung
| `--mood` | Szene |
|---|---|
| `studio` | hellgraue Hohlkehle, Produktlicht |
| `desk` | Eichentisch, Pflanze, Bücher, Wecker, Vase (Scans), Tageslicht-HDRI |
| `dark` | Nussbaum, Nacht-HDRI, warme Lampe, kühle Kanten |
| `gaming` | schwarzer Tisch, Mauspad, Monitor + LED-Streifen, Akzentfarben (`--accent "#9B30FF,#FF2D95"`) |
| `cozy` | Eiche + Lederunterlage, warmes Abendlicht |

`--layouts`: `upright` (wie gedruckt), `lean` (Deckel angelehnt), `stacked` (aufgelegt), `beside`
(umgedreht daneben), `lying` (liegend), `flipped` (kopfüber) – per Rigid-Body-Physik abgelegt, nichts schwebt.
`--exposure` (EV), `--light` (Faktor), `--fstop` (Blende, 0 = aus) zum Feinjustieren.

Licht: kompakte Hauptlampe, schwache Aufhellung, zwei schmale Streifen-Softboxen schräg hinten und
ein Streifen von oben – die Glanzkanten reissen an jeder Schichtrille ab, so erkennt man den Druck.
Schärfentiefe automatisch: das ganze Teil scharf, der Hintergrund weich. Kamera-Look: leichte
Vignette, Farbsäume, Sensorkorn (`"camera"` im Mood, 0 = aus).

### Shop-Fotos (`--shop-set`)
Produktbilder für einen Online-Shop: jedes Teil in fünf Szenen und bis zu vier Farben, je Szene immer dieselbe
Perspektive. Im Studio: Auftrag „Shop-Fotos“, Szenen/Farben/Formate unter „Render-Einstellungen“.

| Szene | Aufbau | Objektiv |
|---|---|---|
| `shop_weiss` | reines Weiss (255) mit weichem Schatten | 75 mm |
| `shop_grau` | hellgrauer, gebrauchter Boden (echter Scan mit Kratzern und Staub, ohne Farbe) | 75 mm |
| `shop_schwarz` | derselbe Boden in Schwarz | 75 mm |
| `shop_werkbank` | Stahl-Werkbank vor verputzter Wand, Fensterlicht | 50 mm |
| `shop_werkbank_holz` | Werkbank aus rohen, benutzten Brettern (Scan mit Relief) vor Betonwand, Fensterlicht | 50 mm |

Alle Shop-Szenen nutzen das Foto-Finish (`"finish": "photo"`): der Block `photo` im Material-Preset überschreibt dort
Korn, Glanz und Bahnstruktur (nach Fotos echter Drucke abgestimmt). Andere Szenen behalten das normale Material.

Alle Szenen rechnen eine echte Vollformat-Kamera nach (`"dof": {"real": true, "fstop": 2.8}`): Fokus auf der
Vorderkante, Blende fest f/2.8, Naheinstellgrenze 35 cm, 1:1 und 4:5 als Zuschnitt aus 36 × 24 mm.
Wählbar zusätzlich oder stattdessen (`"aperture": "open,closed"`): Blende geschlossen, bis das ganze Teil scharf ist
(Dateiname `…-scharf.jpg`).
Ergebnis: `<Teil>/Shop/<teil>-<szene>-<farbe>.jpg` zum Hochladen, PNG-Originale in `Shop/original/`.

## Render-Einstellungen (nur Cycles)
Pfadverfolgung mit adaptiver Abtastung (Vorschau: Rauschschwelle 0,02, bis 384 Samples, 1920 px;
`--quality final`: 0,005, bis 4096 Samples, 3840 px), 16 Lichtsprünge, Kaustiken an, Light Tree,
OpenImageDenoise mit Albedo + Normalen (erhält Schichtlinien), 1,5-px-Pixelfilter gegen Moiré.

## Ansichten, Formate, Video
| `--views` | Bild |
|---|---|
| `three_quarter`, `three_quarter_back` | 3/4-Ansicht von vorne / hinten |
| `front`, `back`, `left`, `right`, `top` | Seiten und Draufsicht |
| `detail`, `seam` | Nahaufnahme der Schichtlinien / der Naht (nur Anordnung `upright`) |
| `all`, `standard` | alle / nur 3/4 + fünf Seiten |

`--format`: `16:9`, `9:16`, `1:1`, `4:5` (Komma-Liste). Dateien: `<anordnung>_<ansicht>[_9x16].png`.

Video: `--video turntable --format 16:9,9:16 [--video-layout lean] [--seconds 8] [--fps 30] [--push-in 0.12]`
→ `turntable_<anordnung>[_9x16].mp4`, Kamera und Licht umkreisen das Teil einmal (nahtlose Schleife).
Übersicht aller Bilder: `python tools/contact_sheet.py output/<teil>/<mood>`.

## Bambu-Filamentbibliothek
`presets/bambu_library.json` enthält alle Bambu-Filamente mit offiziellen Farbcodes (aus der
lokalen Bambu-Studio-Installation übernommen; aktualisieren: `python tools/import_bambu_library.py`).
Die 3MF speichert je Filament die Bambu-ID (`tray_info_idx`, z. B. `GFA05` = PLA Silk) – darüber
wird das Preset eindeutig gewählt; Verlaufs-/Mehrfarbfilamente bekommen alle Farbtöne (Verlauf
über die Teilhöhe).
```
python render.py --list-filaments
blender -b -P render.py -- --input teil.gcode.3mf --filament "PLA Silk+/Gold"
blender -b -P render.py -- --input teil.gcode.3mf --filament "PLA Wood/Walnuss"
```
Farbnamen deutsch oder englisch, ein eindeutiger Teil des Namens reicht.

| Effekt | Linien |
|---|---|
| matt, kreidig | PLA Matte, PETG Matte, Aero, Support |
| Seidenglanz in Filamentfarbe (metallisch) | PLA Silk, Silk+ |
| Metallpigmente | PLA Metal |
| Glitzerplättchen | PLA Sparkle, Galaxy |
| Farbkörner | PLA Marble, PLA Wood |
| durchscheinend | PLA/PETG Translucent |
| Fasern | alle CF und GF |
| samtig, leicht transluzent | TPU (alle Härten) |

## Material-Presets (Meilenstein 3)
Das Preset wird automatisch aus Filament-Typ und Profilname der 3MF gewählt, z. B.
`PETG` + „Bambu PETG HF“ → `petg_hf`, `PAHT-CF` → `paht_cf`. Jedes unbekannte `*-CF`-Filament
bekommt `generic_cf` (Faser-Look), alles andere ohne eigenes Preset `default`.

| Preset | Charakter |
|---|---|
| `pla` | seidenmatt, leicht transluzent |
| `petg_hf` | etwas glänzender als PLA (satiniert, kein Hochglanz), an dünnen Kanten durchscheinend |
| `abs` | halbglänzend, opak |
| `asa_cf` | sehr matt, kaum Reflexion, feine Faserpunkte |
| `pla_cf` | matt, dezente Fasern |
| `petg_cf`, `pet_cf` | satiniert-matt, Fasern gut sichtbar |
| `pa_cf`, `paht_cf`, `pa6_cf`, `ppa_cf`, `pps_cf` | samtig-matt, tiefschwarz, viele Faserpunkte |
| `generic_cf` | Rückfall für jedes andere CF-Filament |

Fasern liegen wie beim echten Druck in Bahnrichtung (kurze waagrechte Glanzpunkte an Wänden).
Presets sind JSON in `presets/materials/` (Felder und Wertebereiche: Kopf von
`addon/printrender/materials.py`); `"inherits"` übernimmt ein anderes Preset als Basis.
Fehlerhafte Presets (Tippfehler, Werte außerhalb des Bereichs) werden mit Meldung abgelehnt.

Teil in einem anderen Material/Farbe ansehen (Bilder nach `output/<teil>/studio-<preset>/`):
```
blender -b -P render.py -- --input teil.gcode.3mf --material pa_cf --colour "#1A1A1A"
```
Vergleichsblatt mehrerer Presets (`output/<teil>/materials/sheet.png`):
```
blender -b -P tools/material_sheet.py -- --input teil.gcode.3mf --presets "pla:#C8102E;pa_cf:#000000;PLA Silk+/Gold"
python tools/compose_sheet.py output/<teil>/materials
```
Die Werte sind an Bambus Produktfotos abgeglichen (PETG Basic, PLA-CF, ASA-CF, PAHT-CF);
der Abgleich mit Handyfotos echter Drucke steht noch aus.

## Geometrie (Meilenstein 2)
Jede Druckbahn wird echte Geometrie: flacher Querschnitt mit gerundeten Kanten aus Linienbreite ×
Schichthöhe, Nachbarschichten leicht ineinandergedrückt (übrig bleibt nur eine flache Kerbe),
Naht und Schichtlinien exakt wie gesliced. Breite und Lage der Bahnen schwanken minimal wie bei
einem echten Drucker (deterministisch). `--save-blend` speichert die Szene als `.blend`.

Weitere Optionen: `--detail outer|visible|full`, `--profile-points 8` (Punkte je Querschnitt),
`--no-render` (nur Geometrie).

Messwerte Spool Weight (126 × 62 × 66 mm, 332 Schichten, RTX 5080):

| Detail    | Faces | Aufbau | Spitzen-RAM |
|-----------|------:|-------:|------------:|
| `visible` | 1,9 Mio. | ~2 s | 0,7 GB |
| `full`    | 7,6 Mio. | ~7 s | 1,9 GB |

Ein Vorschaubild (1280 × 720, 64 Samples, OptiX) dauert ~2 s.

## Bedienung ohne Blender (Auswertung, Meilenstein 1)
```
python render.py --input examples/Bambu_Spool_Weight_1C_100.gcode.3mf
python render.py --input teil.gcode.3mf --plate 2 --detail outer
```
Ausgabe: Drucker, Schichthöhe, Linienbreiten, **benutzte** Filamente je Platte (Typ, Farbe,
Profil, vorgeschlagenes Material-Preset) und eine Auswertung des G-Codes (Schichten, Druckbahnen
je Feature, Bounding-Box).

`--detail`: `outer` (nur Außenwände), `visible` (Standard: + Top/Bottom/Bridge), `full` (alles inkl. Infill).
`--support` übernimmt Support. Ungeslicte `.3mf` werden erkannt (Slicen folgt in Meilenstein 7).


## Aufbau
- `addon/printrender/threemf.py` – 3MF lesen (Platten, Filamente aus `slice_info`, Einstellungen)
- `addon/printrender/gcode.py` – G-Code → Druckbahnen (G1/G2/G3, Wipe, Werkzeugwechsel, Features)
- `addon/printrender/materials.py` – Filament → Material-Preset-Key (z. B. `petg_hf`, `asa_cf`)
- `addon/printrender/geometry.py` – Druckbahnen → Mesh-Arrays (numpy, ohne bpy): Querschnitt-Sweep,
  Gehrung an Ecken, Bahnrichtung über ±0,1 mm, Naht leicht überlappend geschlossen
- `addon/printrender/blender_build.py` – Mesh in Blender, Material-Zuordnung, Kameras, GPU-Render
- `addon/printrender/moods.py` – Moods laden, feste Ansichten, Formate, Qualitätsstufen (ohne bpy)
- `addon/printrender/scene.py` – Studio-Rig (Hohlkehle, Licht), Teil-Ausrichtung, Kamera-Rahmung
- `addon/printrender/blender_materials.py` – Preset → Principled-BSDF-Shader (Rauschen, Relief,
  Transluzenz, Fasern)
- `presets/materials/*.json` – Material-Presets, `presets/moods/*.json` – Moods
- `presets/bambu_library.json` – Bambu-Filamente + Farben (`tools/import_bambu_library.py`)
- `tools/material_sheet.py`, `tools/compose_sheet.py` – Material-Vergleichsblatt
- `tools/contact_sheet.py` – Übersicht aller Bilder eines Ordners
- `addon/printrender/inspect3mf.py` – Zusammenfassung / JSON (`python -m printrender.inspect3mf`)
- `render.py` – CLI-Einstieg (Python und Blender)
- `tests/` – `python -m pytest tests`

## Hinweise
- Koordinaten stammen aus dem G-Code (Maschinenkoordinaten). Die Bounding-Box in
  `Metadata/plate_N.json` weicht davon um ein paar mm ab und wird nur als Info genutzt.
- `project_settings` listet alle Filament-Slots des Projekts; welche gedruckt werden, steht
  in `slice_info` – nur diese werden verwendet.
- Naht: Bambu lässt zwischen Schleifenende und -anfang einen Seam Gap (hier 0,06 mm). Zwei glatte
  Bahnenden mit so wenig Abstand werfen im Render einen tiefen Schattenspalt; deshalb läuft das
  Ende 0,05 mm über den Anfang hinaus (wie beim echten Druck, wo das Material zusammenfliesst).
- Offen: PLA Silk wirkt im gleichmäßig grauen Studio noch zu matt (Metallglanz braucht etwas zum
  Spiegeln, z. B. Lichtstreifen) – wird mit den weiteren Moods angegangen.

## Installation, Autostart, Updates
- **Installieren** (lokal, nicht vom Netzlaufwerk): `powershell -ExecutionPolicy Bypass -File tools\install.ps1`
  klont `github.com/aknodebugs/print-render` (privat) nach `%LOCALAPPDATA%\Programs\print-render`, kopiert/ladet die Assets
  und legt Verknüpfungen an (`-Output <Ordner>` setzt den Ausgabeordner, `-AssetsFrom` kopiert vorhandene Assets).
- **Autostart**: beim ersten Start schaltet sich der Windows-Autostart ein (Reiter *Automatik & Leistung* → abschaltbar).
- **Leistung**: Standardmodus *load* – rendert immer, pausiert aber nach ~8 s, wenn andere Programme GPU (>35 %) oder
  CPU (>60 %) belasten (eigene Blender-Last wird herausgerechnet), und setzt nach 30 s Ruhe fort.
- **Updates**: bei jedem Start `git fetch`; neue Version wird per fast-forward eingespielt, sobald kein Render läuft, danach Neustart.
  Entwicklung: Änderungen in diesem Ordner committen und pushen – die installierte Kopie zieht sie selbst.
