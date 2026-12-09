"""Tests Meilenstein 1: 3MF lesen, G-Code parsen, Preset-Wahl.  Start: python -m pytest tests"""
import io
import json
import math
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "addon"))

from printrender.gcode import FEATURES_OUTER, parse_gcode  # noqa: E402
from printrender.materials import candidate_presets, choose_preset  # noqa: E402
from printrender.threemf import Filament, ThreeMFError, open_project, parse_hex_colour  # noqa: E402

EXAMPLE = ROOT / "examples" / "Bambu_Spool_Weight_1C_100.gcode.3mf"

GCODE = """\
; HEADER_BLOCK_START
; model label id: 7
; HEADER_BLOCK_END
M83
G90
M620 S0A
; FEATURE: Custom
G1 X0 Y0 Z.2
G1 X50 Y0 E5 ; purge line, vor Schicht 1 -> ignorieren
; layer num/total_layer_count: 1/2
; LAYER_HEIGHT: 0.2
; start printing object, unique label id: 7
; FEATURE: Outer wall
; LINE_WIDTH: 0.42
G1 X10 Y10 Z.2
G1 X20 Y10 E.5
G1 X20 Y20 E.5
G3 X10 Y20 I-5 J0 E.8
; WIPE_START
G1 X12 Y20 E-.3
; WIPE_END
; FEATURE: Sparse infill
G1 X15 Y15
G1 X16 Y16 E.1
; stop printing object, unique label id: 7
; layer num/total_layer_count: 2/2
; LAYER_HEIGHT: 0.2
G1 Z.4
M620 S1A
T1
; start printing object, unique label id: 7
; FEATURE: Outer wall
G1 X30 Y30
G2 I1 J0 E1
; stop printing object, unique label id: 7
M620 S255
T1000
"""


def _make_3mf(tmp_path: Path, sliced=True) -> Path:
    p = tmp_path / ("teil.gcode.3mf" if sliced else "teil.3mf")
    settings = {
        "filament_type": ["PETG", "ASA-CF", "PLA"],
        "filament_colour": ["#FF0000", "#202020", "#00FF00"],
        "filament_settings_id": ["Bambu PETG HF @BBL X1C", "Bambu ASA-CF @BBL X1C", "Bambu PLA Matte @BBL X1C"],
        "filament_vendor": ["Bambu Lab", "Bambu Lab", "Bambu Lab"],
        "layer_height": "0.2",
        "outer_wall_line_width": "0.42",
        "printable_area": ["0x0", "256x0", "256x256", "0x256"],
        "printer_model": "Bambu Lab X1 Carbon",
        "nozzle_diameter": ["0.4"],
    }
    slice_info = """<?xml version="1.0"?><config><header>
      <header_item key="X-BBL-Client-Version" value="02.07.01.57"/></header>
      <plate><metadata key="index" value="1"/><metadata key="support_used" value="false"/>
      <filament id="1" type="PETG" color="#FF0000" used_g="3.5" used_m="1.1"/>
      <filament id="2" type="ASA-CF" color="#202020" used_g="1.0" used_m="0.3"/>
      </plate></config>"""
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("Metadata/project_settings.config", json.dumps(settings))
        if sliced:
            z.writestr("Metadata/slice_info.config", slice_info)
            z.writestr("Metadata/plate_1.gcode", GCODE)
            z.writestr("Metadata/plate_1.json", json.dumps(
                {"bbox_objects": [{"id": 7, "name": "Teil", "bbox": [10, 10, 31, 31], "layer_height": 0.2}]}))
    return p


# ------------------------------------------------------------------ 3MF

def test_sliced_project(tmp_path):
    with open_project(_make_3mf(tmp_path)) as pr:
        info = pr.info
        assert info.sliced and info.name == "teil"
        assert info.slicer_version == "02.07.01.57"
        assert info.settings.layer_height == 0.2
        assert info.settings.bed_size == (256.0, 256.0)
        assert len(info.all_filaments) == 3
        pl = info.plates[0]
        # nur benutzte Filamente, mit Profilname aus project_settings
        assert [f.index for f in pl.filaments] == [0, 1]
        assert pl.filaments[0].settings_id == "Bambu PETG HF @BBL X1C"
        assert pl.filaments[1].used_g == 1.0
        assert pl.objects[0].name == "Teil"
        assert "G1 X20" in pr.read_gcode(1)
        with pytest.raises(ThreeMFError):
            pr.read_gcode(2)


def test_unsliced_project(tmp_path):
    with open_project(_make_3mf(tmp_path, sliced=False)) as pr:
        assert not pr.info.sliced and pr.info.plates == []


def test_not_a_zip(tmp_path):
    f = tmp_path / "kaputt.3mf"
    f.write_text("kein zip")
    with pytest.raises(ThreeMFError):
        open_project(f)


def test_hex_colour():
    assert parse_hex_colour("#FF0000") == (1.0, 0.0, 0.0, 1.0)
    assert parse_hex_colour("#00000080")[3] == pytest.approx(128 / 255)
    assert parse_hex_colour("quatsch") == (0.5, 0.5, 0.5, 1.0)


# ------------------------------------------------------------------ G-Code

def test_parse_outer_walls_only():
    res = parse_gcode(io.StringIO(GCODE), FEATURES_OUTER)
    assert res.has_object_labels and res.layer_count == 2
    assert res.tools_used == {0, 1}
    # Purge-Linie (vor Schicht 1) und Infill fehlen; Wipe (E<0) beendet nichts Neues
    assert [p.feature for p in res.paths] == ["Outer wall", "Outer wall"]
    p1, p2 = res.paths
    assert p1.tool == 0 and p1.layer == 1 and p1.object_id == 7
    assert p1.points[0] == (10, 10, 0.2) and p1.points[-1] == (10, 20, 0.2)
    assert len(p1.points) == len(p1.widths) and set(p1.widths) == {0.42}
    # G3 Halbkreis um (15,20) r=5 gegen den Uhrzeigersinn -> geht über y=25
    arc = p1.points[3:]
    assert max(pt[1] for pt in arc) == pytest.approx(25, abs=0.05)
    assert all(math.dist(pt[:2], (15, 20)) == pytest.approx(5) for pt in arc)
    # Werkzeugwechsel + Vollkreis (G2 ohne XY)
    assert p2.tool == 1 and p2.layer == 2 and p2.points[0] == p2.points[-1]
    assert p2.length == pytest.approx(2 * math.pi, rel=0.01)
    assert res.bbox[2] == 0.2 and res.bbox[5] == 0.4


def test_parse_counts_all_features():
    res = parse_gcode(io.StringIO(GCODE), FEATURES_OUTER)
    assert res.feature_counts["Sparse infill"] == 1
    assert "Custom" not in res.feature_counts   # Purge vor Schicht 1 zählt nicht


def test_absolute_e_and_no_labels():
    g = "M82\n; layer num/total_layer_count: 1/1\n; FEATURE: Outer wall\nG1 X0 Y0 Z.2 E1\nG1 X5 Y0 E2\nG1 X5 Y5 E2\nG1 X6 Y6 E3\n"
    res = parse_gcode(io.StringIO(g), FEATURES_OUTER)
    # ohne Objekt-Labels wird trotzdem übernommen; E2->E2 ist keine Extrusion -> neue Bahn
    assert not res.has_object_labels
    assert [len(p.points) for p in res.paths] == [2, 2]


# ------------------------------------------------------------------ Presets

@pytest.mark.parametrize("ftype,name,first", [
    ("PETG", "Bambu PETG HF @BBL X1C", "petg_hf"),
    ("ASA-CF", "Bambu ASA-CF @BBL X1C", "asa_cf"),
    ("PLA", "Bambu PLA Matte @BBL X1C", "pla_matte"),
    ("PA-CF", "", "pa_cf"),
    ("TPU", "Bambu TPU 95A @BBL X1C", "tpu"),
])
def test_candidate_presets(ftype, name, first):
    c = candidate_presets(Filament(0, ftype, "#000000", settings_id=name))
    assert c[0] == first and c[-1] == "default"


def test_choose_preset_fallback():
    f = Filament(0, "PETG", "#fff", settings_id="Bambu PETG HF")
    assert choose_preset(f, {"petg", "default"}) == "petg"
    assert choose_preset(f, set()) is None


# ------------------------------------------------------------------ echtes Beispiel

@pytest.mark.skipif(not EXAMPLE.exists(), reason="Beispieldatei fehlt")
def test_real_example():
    from printrender.inspect3mf import inspect
    d = inspect(EXAMPLE, detail="outer")
    pl = d["plates"][0]
    assert [f["type"] for f in pl["filaments"]] == ["ABS"]     # PLA-Slot ist unbenutzt
    g = pl["gcode"]
    assert g["layers"] == 332 and g["tools_used"] == [0]
    assert g["bbox_mm"][2] == pytest.approx(0.2) and g["bbox_mm"][5] == pytest.approx(66.4)
    assert set(g["kept_by_feature"]) <= {"Outer wall", "Overhang wall"}


def test_parse_cli_gcode_counts_change_layer():
    """G-Code aus der Bambu-Studio-CLI hat kein '; layer num/…' – Schichten über CHANGE_LAYER zählen."""
    g = """M83
G1 X0 Y0 E1 ; Startcode, vor der ersten Schicht -> ignorieren
; CHANGE_LAYER
; Z_HEIGHT: 0.2
G1 Z.2
; FEATURE: Outer wall
; LINE_WIDTH: 0.42
; LAYER_HEIGHT: 0.2
G1 X0 Y0
G1 X10 Y0 E1
; CHANGE_LAYER
G1 Z.4
; FEATURE: Outer wall
G1 X0 Y0 E1
""".splitlines()
    r = parse_gcode(g)
    assert [p.layer for p in r.paths] == [1, 2]
    assert r.layer_count == 2
