"""Meilenstein 1: 3MF öffnen, G-Code + Filament-Infos extrahieren, Zusammenfassung ausgeben.

Läuft ohne Blender::

    python -m printrender.inspect3mf teil.gcode.3mf [--plate 1] [--detail visible] [--json out.json]
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from .gcode import DETAIL_LEVELS, parse_gcode
from .materials import available_presets, candidate_presets, choose_preset
from .threemf import ThreeMFError, open_project

PRESET_DIR = Path(__file__).resolve().parents[2] / "presets" / "materials"


def inspect(path: str | Path, plate: int | None = None, detail: str = "visible",
            include_support: bool = False, parse: bool = True) -> dict:
    with open_project(path) as proj:
        info = proj.info
        out: dict = {
            "file": str(info.path),
            "name": info.name,
            "sliced": info.sliced,
            "slicer_version": info.slicer_version,
            "settings": info.to_dict()["settings"],
            "plates": [],
        }
        if not info.sliced:
            out["hint"] = ("Datei ist nicht gesliced (kein Metadata/plate_*.gcode). "
                           "Slicen per Bambu-Studio-CLI folgt in Meilenstein 7.")
            return out

        avail = available_presets(PRESET_DIR)
        plates = [p for p in info.plates if plate is None or p.index == plate]
        if plate is not None and not plates:
            raise ThreeMFError(f"Platte {plate} nicht gefunden "
                               f"(vorhanden: {[p.index for p in info.plates]}).")
        for p in plates:
            pd = {
                "index": p.index,
                "support_used": p.support_used,
                "print_time_min": round(p.print_time_s / 60, 1) if p.print_time_s else None,
                "weight_g": p.weight_g,
                "objects": [{"id": o.id, "name": o.name, "bbox": o.bbox} for o in p.objects],
                "filaments": [],
            }
            for f in p.filaments:
                pd["filaments"].append({
                    "tool": f.index,
                    "type": f.type,
                    "colour": f.colour,
                    "profile": f.settings_id,
                    "vendor": f.vendor,
                    "used_g": f.used_g,
                    "preset_candidates": candidate_presets(f),
                    "preset": choose_preset(f, avail),
                })
            if parse:
                t0 = time.perf_counter()
                first_tool = p.filaments[0].index if p.filaments else 0
                res = parse_gcode(proj.iter_gcode_lines(p.index), DETAIL_LEVELS[detail],
                                  include_support=include_support, initial_tool=first_tool)
                pd["gcode"] = res.summary()
                pd["gcode"]["detail"] = detail
                pd["gcode"]["parse_s"] = round(time.perf_counter() - t0, 2)
            out["plates"].append(pd)
        return out


def _print_human(d: dict) -> None:
    try:   # Windows-Konsole/Pipe: Umlaute sauber ausgeben
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    print(f"Datei:   {d['file']}")
    print(f"Teil:    {d['name']}")
    print(f"Gesliced: {'ja' if d['sliced'] else 'nein'}  (Bambu Studio {d['slicer_version'] or '?'})")
    s = d["settings"]
    print(f"Drucker: {s['printer_model']}  Düse {s['nozzle_diameter']} mm  Profil {s['print_profile']}")
    print(f"Schicht: {s['layer_height']} mm (erste {s['initial_layer_height']} mm)  "
          f"Linienbreite aussen {s['outer_wall_line_width']} mm  Naht: {s['seam_position']}")
    if d.get("hint"):
        print("HINWEIS:", d["hint"])
    for p in d["plates"]:
        print(f"\nPlatte {p['index']}: {len(p['objects'])} Objekt(e), "
              f"{p['print_time_min']} min, {p['weight_g']} g, Support: {p['support_used']}")
        for f in p["filaments"]:
            print(f"  Werkzeug {f['tool']}: {f['type']:<8} {f['colour']:<10} {f['profile']}  "
                  f"-> Preset {f['preset'] or '(noch keins)'}  Kandidaten {f['preset_candidates']}")
        g = p.get("gcode")
        if g:
            print(f"  G-Code ({g['detail']}, {g['parse_s']} s): {g['layers']} Schichten, "
                  f"{g['paths']} Bahnen, {g['points']} Punkte, Werkzeuge {g['tools_used']}")
            print(f"  Box (mm): {g['bbox_mm']}")
            for feat, v in g["kept_by_feature"].items():
                print(f"    {feat:<16} {v['paths']:>6} Bahnen {v['points']:>8} Punkte {v['length_mm']:>10} mm")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Bambu-3MF untersuchen (Meilenstein 1)")
    ap.add_argument("input")
    ap.add_argument("--plate", type=int)
    ap.add_argument("--detail", choices=sorted(DETAIL_LEVELS), default="visible")
    ap.add_argument("--support", action="store_true", help="Support mit übernehmen")
    ap.add_argument("--no-parse", action="store_true", help="G-Code nicht parsen")
    ap.add_argument("--json", help="Ergebnis zusätzlich als JSON speichern")
    a = ap.parse_args(argv)
    try:
        d = inspect(a.input, a.plate, a.detail, a.support, parse=not a.no_parse)
    except ThreeMFError as e:
        print("FEHLER:", e, file=sys.stderr)
        return 2
    _print_human(d)
    if a.json:
        Path(a.json).write_text(json.dumps(d, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"\nJSON: {a.json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
