# print-render – fotorealistische Renderings von FDM-Drucken in Blender

## Ziel
Aus einer **Bambu-Studio-Datei (.3mf)** automatisch fotorealistische Bilder und Videos erzeugen,
die so aussehen wie das **echte FDM-gedruckte Teil** – mit sichtbaren Schichtlinien und Druckbahnen,
richtiger Naht und dem Look des tatsächlichen Filaments. Kein „Spritzguss-Look“.
Läuft komplett **offline** auf dem eigenen PC (Ryzen 9 9950X3D, RTX 5080 16 GB, Windows 11).

## Bedienung (Zielbild)
- Als Blender-Add-on (Panel in der Sidebar) **und** als Kommandozeile:
  `blender -b -P render.py -- --input teil.3mf --mood studio --views all --video turntable`
- Eingabe: nur die Bambu-.3mf. Kein manueller G-Code-Export nötig.

## Pipeline
1. **3MF einlesen** (ist ein ZIP):
   - Bereits gesliced (`*.gcode.3mf` bzw. `Metadata/plate_*.gcode` vorhanden) → G-Code direkt verwenden.
   - Nicht gesliced → Bambu Studio im Hintergrund per CLI slicen lassen (genaue CLI-Parameter von
     `bambu-studio.exe` erst prüfen/testen, nicht raten).
   - Filament-Infos aus `Metadata/project_settings.config` lesen (u. a. `filament_type`,
     `filament_colour`, Schichthöhe, Linienbreite) → passendes Material-Preset automatisch wählen.
2. **G-Code → Geometrie**:
   - Extrusionsbewegungen parsen (Bambu-Kommentare wie `; FEATURE:` nutzen: Outer wall, Inner wall,
     Top surface, Sparse infill, Support …).
   - Druckbahnen als echte Geometrie erzeugen (Kurven mit ovalem/abgerundetem Querschnitt aus
     Linienbreite × Schichthöhe). Ausrichtung auf der Platte, Naht und Schichtlinien ergeben sich
     dadurch exakt wie beim echten Druck.
   - Performance: standardmäßig nur sichtbare Features (Außenwände, Top/Bottom-Flächen), Infill
     weglassen; Option für Detailstufe. Große Teile müssen mit 64 GB RAM / 16 GB VRAM machbar bleiben.
   - Optional: Support entfernen (Standard: weglassen).
3. **Material** (Principled BSDF, Presets als JSON in `presets/materials/`):
   - Mindestens: PLA, PLA Matte, PETG, **PETG HF**, ABS, **ASA**, **ASA CF**, PA-CF, TPU.
   - Unterschiede vor allem über Rauheit, Glanz, Sheen und Transluzenz:
     - **ASA CF**: hohe Rauheit, nur ganz gedämpfte Reflexion, feines Glitzern/Struktur der Fasern.
     - **PETG HF**: niedrigere Rauheit, sichtbar glänzender, an dünnen Kanten leicht durchscheinend.
     - Matte Filamente: kaum Spiegelung.
   - Farbe aus `filament_colour`. Mehrfarbige Drucke (AMS) berücksichtigen (Farbe pro Extruder/Tool).
   - Abgleich später mit normalen Handyfotos echter Drucke (keine Lupenaufnahmen nötig) → Presets nachjustieren.
4. **Szene & Moods** (Presets in `presets/moods/`), austauschbar:
   - `studio` – neutrales Studiolicht, Hohlkehle/Infinity-Hintergrund.
   - `cozy` – warmes, gemütliches Licht, Holztisch.
   - `gaming` – dunkler Raum, indirekte **pinke LED**-Beleuchtung; LED-Reflexe müssen auf dem Bauteil sichtbar sein.
   - Teil steht realistisch auf einem Tisch/Untergrund mit korrekten Schatten.
5. **Kameras**:
   - Feste Perspektiven automatisch: vorne, hinten, links, rechts, oben, 3/4-Ansicht,
     Teil 90°/180° gedreht, horizontal/vertikal – automatisch auf die Bounding-Box gerahmt.
   - **Video**: Kamerafahrt auf Kreisbahn um das stehende Teil (Turntable/Orbit), optional leichtes
     Heranfahren an Details. Formate 16:9 und **9:16 (Reels)**.
6. **Rendern**: Cycles, GPU (OptiX), Denoiser; Qualitätsstufen `preview` / `final`.
   Ausgabe nach `output/<teilname>/<mood>/…` (PNG + MP4).

## Technik
- Blender 4.x/5.x mit Python (`bpy`), keine Cloud-Dienste.
- Struktur: `addon/` (Add-on + Kernlogik), `render.py` (CLI-Einstieg), `presets/`, `examples/`.
- Code und Kommentare gerne auf Deutsch; README mit Bedienung.

## Meilensteine
1. 3MF öffnen, G-Code + Filament-Infos extrahieren (gesliced Fall).
2. G-Code → Druckbahn-Geometrie (nur Außenwände), Test an einem kleinen Teil.
3. Material-Presets PLA / PETG HF / ASA CF.
4. Mood `studio` + feste Perspektiven.
5. Turntable-Video (16:9 + 9:16).
6. Moods `cozy` und `gaming`, weitere Filamente.
7. Ungeslicte 3MF über Bambu-Studio-CLI.
8. Blender-Add-on-Panel.
