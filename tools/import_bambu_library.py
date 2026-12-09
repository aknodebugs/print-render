"""Bambu-Filamentbibliothek aus der lokalen Bambu-Studio-Installation übernehmen.

Liest ``resources/profiles/BBL/filament/filaments_color_codes.json`` (offizielle Farbcodes
aller Bambu-Filamente) und schreibt ``presets/bambu_library.json``:

    {"source": ..., "lines": {"GFA00": {"name": "PLA Basic", "preset": "pla_basic",
        "colours": [{"code": "10300", "name": {"de": "Orange", "en": "Orange"},
                     "hex": ["#FF6A13"], "kind": "solid"}, ...]}}}

Die Datei wird mit ins Projekt gelegt, damit alles auch ohne Bambu Studio funktioniert.
``fila_id`` (z. B. GFA00) ist dieselbe ID, die Bambu Studio im 3MF als ``tray_info_idx`` ablegt.

    python tools/import_bambu_library.py [--source <Pfad zur JSON>]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE = Path(r"C:\Program Files\Bambu Studio\resources\profiles\BBL\filament\filaments_color_codes.json")
OUT = ROOT / "presets" / "bambu_library.json"

# Bambu-Linie (fila_id) -> Material-Preset (presets/materials/<key>.json)
LINE_PRESETS = {
    "GFA00": "pla_basic", "GFA01": "pla_matte", "GFA02": "pla_metal", "GFA05": "pla_silk",
    "GFA06": "pla_silk_plus", "GFA07": "pla_marble", "GFA08": "pla_sparkle", "GFA09": "pla_tough",
    "GFA10": "pla_tough_plus", "GFA11": "pla_aero", "GFA12": "pla_glow", "GFA13": "pla_dynamic",
    "GFA15": "pla_galaxy", "GFA16": "pla_wood", "GFA17": "pla_translucent", "GFA18": "pla_lite",
    "GFA19": "pla_pure", "GFA50": "pla_cf",
    "GFG00": "petg_basic", "GFG01": "petg_translucent", "GFG02": "petg_hf", "GFG50": "petg_cf",
    "GFB00": "abs", "GFB50": "abs_gf", "GFB01": "asa", "GFB02": "asa_aero", "GFB51": "asa_cf",
    "GFC00": "pc", "GFC01": "pc_fr",
    "GFN04": "paht_cf", "GFN05": "pa6_cf", "GFN06": "ppa_cf", "GFN08": "pa6_gf",
    "GFT01": "pet_cf", "GFT02": "pps_cf",
    "GFU00": "tpu_95a_hf", "GFU01": "tpu_95a", "GFU02": "tpu_for_ams", "GFU03": "tpu_90a", "GFU04": "tpu_85a",
    "GFS02": "support_pla", "GFS03": "support_pa_pet", "GFS04": "pva", "GFS05": "support_pla_petg",
    "GFS06": "support_abs",
}
KIND = {"单色": "solid", "渐变色": "gradient", "多拼色": "multi"}


def convert(src: dict) -> dict:
    lines: dict[str, dict] = {}
    unknown = set()
    for e in src["data"]:
        fid = e["fila_id"]
        if fid not in LINE_PRESETS:
            unknown.add(f"{fid} ({e['fila_type']})")
        line = lines.setdefault(fid, {"name": e["fila_type"], "preset": LINE_PRESETS.get(fid, "default"),
                                      "colours": []})
        names = e.get("fila_color_name") or {}
        line["colours"].append({
            "code": e.get("fila_color_code", ""),
            "name": {k: names[k] for k in ("de", "en") if k in names},
            "hex": [c[:7].upper() for c in e["fila_color"]],      # Alpha ist immer FF
            "kind": KIND.get(e.get("fila_color_type"), "solid"),
        })
    if unknown:
        print("WARNUNG: Linien ohne Preset-Zuordnung (-> default):", ", ".join(sorted(unknown)))
    return dict(sorted(lines.items(), key=lambda kv: kv[1]["name"]))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    ap.add_argument("--output", type=Path, default=OUT)
    a = ap.parse_args(argv)
    if not a.source.is_file():
        print(f"Bambu-Studio-Datei nicht gefunden: {a.source}", file=sys.stderr)
        return 1
    src = json.loads(a.source.read_text(encoding="utf-8"))
    lines = convert(src)
    out = {"source": "Bambu Studio filaments_color_codes.json", "lines": lines}
    a.output.write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    n = sum(len(l["colours"]) for l in lines.values())
    print(f"{len(lines)} Linien, {n} Farben -> {a.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
