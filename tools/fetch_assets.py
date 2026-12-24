"""Lädt die CC0-Assets von Poly Haven (polyhaven.com) einmalig nach assets/polyhaven/.

Danach läuft alles offline. Prüft jede Datei per MD5 und lädt nur, was fehlt oder kaputt ist.

    python tools/fetch_assets.py            # alles laden
    python tools/fetch_assets.py --list     # nur anzeigen, was geladen würde (mit Grösse)

Lizenz: alle Poly-Haven-Assets sind CC0 (gemeinfrei), siehe https://polyhaven.com/license
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "assets" / "polyhaven"
API = "https://api.polyhaven.com/files/"
UA = {"User-Agent": "print-render-asset-fetch/1.0"}

# id -> (Art, Auflösung)
TEXTURES = {
    "wood_table_001": "8k",        # Eiche, Tischplatte
    "dark_wood": "8k",             # Nussbaum/Mahagoni, satiniert
    "kitchen_wood": "8k",          # helle Eiche/Kiefer, lackiert
    "brown_leather": "2k",         # Schreibtischunterlage Leder
    "beige_wall_001": "2k",        # Wand gestrichen
    "white_rough_plaster": "2k",   # Wand Putz hell
    "painted_concrete": "2k",      # Wand dunkel/grau
    "plywood": "8k",               # Werkbank-Platte Multiplex
    "concrete_wall_006": "2k",     # Werkstattwand
    "worn_asphalt": "8k",          # Strasse/Parkplatz (Supermoto)
    "brown_mud_dry": "8k",         # trockener Waldboden mit Steinchen (Enduro)
    "concrete_floor_worn_001": "8k",   # Betonboden (Tageslicht, Hallenboden)
}
HDRIS = {
    "studio_small_08": "2k",
    "white_home_studio": "2k",
    "unfinished_office_night": "2k",
    "neon_photostudio": "2k",
    "wooden_lounge": "2k",
    "autoshop_01": "2k",           # Werkstatt
    "garage": "2k",
    "suburban_parking_area": "4k",     # Parkplatz in der Dämmerung
    "misty_pines": "4k",               # Kiefernwald, bedeckt
    "rural_asphalt_road": "4k",        # Sonne mit Wolken
    "machine_shop_02": "4k",           # Maschinenhalle
}
MODELS = {
    "potted_plant_04": "2k",
    "potted_plant_01": "2k",
    "decorative_book_set_01": "2k",
    "book_encyclopedia_set_01": "2k",
    "ceramic_vase_01": "2k",
    "desk_lamp_arm_01": "2k",
    "alarm_clock_01": "2k",
    "binder_notebook": "2k",
    # Werkbank
    "combination_wrench": "2k",
    "adjustable_wrench": "2k",
    "flathead_screwdriver": "2k",
    "measuring_tape_01": "2k",
    "lubricant_spray": "2k",
    "metal_toolbox": "2k",
    "bench_vice_01": "2k",
    "garden_gloves_01": "2k",
}
MAPS = {"Diffuse": "diff", "Rough": "rough", "nor_gl": "nor_gl", "Displacement": "disp"}


def _get_json(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
        return json.load(r)


def _plan() -> list[tuple[Path, str, str, int]]:
    """Liste (Zielpfad, URL, md5, Grösse)."""
    out = []
    for tid, res in TEXTURES.items():
        f = _get_json(API + tid)
        for key, short in MAPS.items():
            fmts = f.get(key, {}).get(res, {})
            ent = fmts.get("jpg") or fmts.get("png")
            if ent:
                ext = ent["url"].rsplit(".", 1)[1]
                out.append((ROOT / "textures" / tid / f"{short}.{ext}", ent["url"], ent["md5"], ent["size"]))
    for hid, res in HDRIS.items():
        ent = _get_json(API + hid)["hdri"][res]["hdr"]
        out.append((ROOT / "hdris" / f"{hid}.hdr", ent["url"], ent["md5"], ent["size"]))
    for mid, res in MODELS.items():
        ent = _get_json(API + mid)["blend"][res]["blend"]
        base = ROOT / "models" / mid
        out.append((base / f"{mid}.blend", ent["url"], ent["md5"], ent["size"]))
        for rel, inc in ent.get("include", {}).items():
            out.append((base / rel, inc["url"], inc["md5"], inc["size"]))
    return out


def _md5(p: Path) -> str:
    h = hashlib.md5()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--list", action="store_true")
    a = ap.parse_args()
    plan = _plan()
    total = sum(s for *_, s in plan)
    todo = [(p, u, m, s) for p, u, m, s in plan if not (p.is_file() and _md5(p) == m)]
    print(f"{len(plan)} Dateien, {total / 1e6:.0f} MB gesamt; fehlend: {len(todo)} "
          f"({sum(s for *_, s in todo) / 1e6:.0f} MB)")
    if a.list:
        for p, _, _, s in todo:
            print(f"  {s / 1e6:7.1f} MB  {p.relative_to(ROOT)}")
        return 0
    for i, (p, url, md5, size) in enumerate(todo, 1):
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".part")
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=120) as r, tmp.open("wb") as fh:
            while chunk := r.read(1 << 20):
                fh.write(chunk)
        if _md5(tmp) != md5:
            tmp.unlink()
            print(f"FEHLER: Prüfsumme falsch: {p.name}", file=sys.stderr)
            return 1
        tmp.replace(p)
        print(f"[{i}/{len(todo)}] {p.relative_to(ROOT)}  {size / 1e6:.1f} MB")
    (ROOT / "LICENSE.txt").write_text(
        "Alle Dateien in diesem Ordner stammen von Poly Haven (https://polyhaven.com) und sind CC0 (gemeinfrei).\n",
        encoding="utf-8")
    print("fertig:", ROOT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
