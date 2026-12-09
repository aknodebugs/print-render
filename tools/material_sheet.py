"""Material-Vergleich: ein Teil in mehreren Presets rendern (in Blender ausführen).

    blender -b -P tools/material_sheet.py -- --input examples/teil.gcode.3mf
        [--presets "pla:#C8102E;PLA Silk+/Gold;PLA Basic/Arctic Whisper"] [--samples 128]

Einträge mit ';' trennen: entweder <preset>:<#farbe> oder ein Bambu-Filament <Linie>[/<Farbe>].

Ergebnis: output/<teil>/materials/<preset>_<ansicht>.png und sheet.png (Raster mit Beschriftung,
zusammengesetzt mit tools/compose_sheet.py ausserhalb von Blender, falls Pillow fehlt).
"""
from __future__ import annotations

import argparse
import re
import json
import sys
import time
from pathlib import Path

import bpy
from mathutils import Vector

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "addon"))

from printrender import blender_build as bb  # noqa: E402
from printrender.blender_materials import build_material  # noqa: E402
from printrender.gcode import DETAIL_LEVELS, parse_gcode  # noqa: E402
from printrender.materials import find_filament, load_preset  # noqa: E402
from printrender.threemf import open_project, parse_hex_colour  # noqa: E402

DEFAULT = ("pla:#C8102E;petg_hf:#C8102E;abs:#000000;asa_cf:#000000;"
           "pla_cf:#000000;petg_cf:#000000;pa_cf:#000000")

# "pla_cf:#1A1A1A" bzw. "pla" = Preset-Key (+ Farbe); alles andere ist ein Bambu-Filamentname
PRESET_ITEM = re.compile(r"^[a-z0-9_]+(:#?[0-9A-Fa-f]{6,8})?$")


def main():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True)
    ap.add_argument("--presets", default=DEFAULT)
    ap.add_argument("--samples", type=int, default=128)
    ap.add_argument("--res", default="800x500")
    ap.add_argument("--name", default="materials", help="Unterordner in output/<teil>/")
    a = ap.parse_args(argv)
    res = tuple(int(v) for v in a.res.split("x"))

    with open_project(a.input) as proj:
        info = proj.info
        plate = info.plates[0]
        pr = parse_gcode(proj.iter_gcode_lines(plate.index), DETAIL_LEVELS["visible"])

    bb.clear_scene()
    root, stats = bb.build_print(pr.paths, plate.filaments, info.name)
    objs = [o for o in bpy.data.objects if o.parent == root]
    lo, hi = bb.world_bbox(objs)
    bb.enable_gpu()
    bb.check_scene(lo, hi)
    views = {
        "overview": bb.frame_camera(lo, hi, Vector((1.0, -1.3, 0.9))),
        "wall": bb.closeup_camera(objs, lo, hi, field_mm=14.0),
        "macro": bb.closeup_camera(objs, lo, hi, field_mm=5.0),
    }

    out = ROOT / "output" / info.name / a.name
    out.mkdir(parents=True, exist_ok=True)
    order = []
    for item in a.presets.split(";"):
        item = item.strip()
        if PRESET_ITEM.match(item):
            key, _, colour = item.partition(":")
            preset = load_preset(key)
            cols, kind, label = [parse_hex_colour(colour or "#808080")], "solid", preset.get("label", key)
        else:
            _, line, col = find_filament(item)
            preset = load_preset(line["preset"])
            col = col or line["colours"][0]
            cols, kind = [parse_hex_colour(h) for h in col["hex"]], col["kind"]
            colour = " → ".join(col["hex"])
            label = f"{line['name']} {col['name'].get('de') or col['name'].get('en', '')}"
            key = preset["key"] + "__" + col["code"]
        mat = build_material(preset, cols[0], f"sheet_{key}", colours=cols, colour_kind=kind)
        for ob in objs:
            for i in range(len(ob.data.materials)):
                ob.data.materials[i] = mat
        for vname, cam in views.items():
            t = time.perf_counter()
            f = out / f"{key}_{vname}.png"
            bb.render_still(cam, f, res=res, samples=a.samples)
            print(f"SHEET {key} {vname} {time.perf_counter() - t:.1f} s")
        order.append({"key": key, "label": label, "colour": colour})
    (out / "sheet.json").write_text(json.dumps({"views": list(views), "rows": order}, indent=2),
                                    encoding="utf-8")
    print("SHEET_DIR", out)


main()
