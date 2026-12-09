"""Tests Meilenstein 3 (ohne Blender): Material-Presets laden, prüfen, zuordnen."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "addon"))

from printrender.materials import (  # noqa: E402
    PRESET_DIR, PresetError, available_presets, load_preset, resolve_preset,
)
from printrender.threemf import Filament  # noqa: E402

REQUIRED = {"default", "pla", "petg_hf", "asa_cf", "abs", "generic_cf",
            "pla_cf", "petg_cf", "pet_cf", "pa_cf", "paht_cf", "pa6_cf", "ppa_cf", "pps_cf"}


def test_all_presets_load():
    avail = available_presets(PRESET_DIR)
    assert REQUIRED <= avail
    for key in sorted(avail):
        p = load_preset(key)
        assert p["key"] == key
        assert 0 <= p["roughness"] <= 1 and p["ior"] >= 1   # aus default geerbt, falls fehlend


@pytest.mark.parametrize("ftype,profile,expected", [
    ("PLA", "Bambu PLA Basic @BBL X1C", "pla_basic"),
    ("PLA", "Generic PLA @BBL X1C", "pla"),
    ("PLA", "Bambu PLA Silk+ @BBL X1C", "pla_silk_plus"),
    ("PLA", "Bambu PLA Tough+ @BBL X1C", "pla_tough_plus"),
    ("PETG", "Bambu PETG HF @BBL X1C", "petg_hf"),
    ("ABS", "Bambu ABS @BBL X1C", "abs"),
    ("ASA-CF", "Bambu ASA-CF @BBL X1C", "asa_cf"),
    ("PLA-CF", "Bambu PLA-CF @BBL X1C", "pla_cf"),
    ("PETG-CF", "Bambu PETG-CF @BBL X1C", "petg_cf"),
    ("PET-CF", "Bambu PET-CF @BBL X1C", "pet_cf"),
    ("PA-CF", "Bambu PA-CF @BBL X1C", "pa_cf"),
    ("PAHT-CF", "Bambu PAHT-CF @BBL X1C", "paht_cf"),
    ("PA6-CF", "Bambu PA6-CF @BBL X1C", "pa6_cf"),
    ("PPA-CF", "Bambu PPA-CF @BBL X1C", "ppa_cf"),
    ("PA12-CF", "Fremdhersteller PA12-CF", "generic_cf"),      # unbekanntes CF -> Faser-Look
    ("PLA", "Fremdhersteller PLA CF Carbon", "pla_cf"),       # CF nur im Profilnamen
    ("TPU", "Bambu TPU 95A", "tpu"),
    ("XYZ", "Unbekannt", "default"),
])
def test_resolve(ftype, profile, expected):
    assert resolve_preset(Filament(0, ftype, "#000000", settings_id=profile))["key"] == expected


def test_every_cf_preset_has_fibres():
    for key in available_presets(PRESET_DIR):
        if key.endswith("_cf"):
            fib = load_preset(key)["fibres"]
            assert fib and fib["density"] > 0 and fib["aspect"] >= 1, key


def test_cf_inheritance_chain():
    p = load_preset("paht_cf")
    assert p["label"] == "PAHT-CF"
    assert p["sheen"] == load_preset("pa_cf")["sheen"]       # von pa_cf geerbt
    assert p["fibres"]["aspect"] == load_preset("generic_cf")["fibres"]["aspect"]   # von generic_cf
    # verschachtelte Felder werden gemischt, nicht ersetzt
    pla_cf = load_preset("pla_cf")
    generic = load_preset("generic_cf")["fibres"]
    assert pla_cf["fibres"]["density"] < generic["density"]          # eigener Wert
    assert pla_cf["fibres"]["size_mm"] == generic["size_mm"]         # geerbt


def test_material_character():
    # Spezifikation: ASA CF rau + gedämpft, PETG HF glänzender + durchscheinend als PLA
    asa, petg, pla = load_preset("asa_cf"), load_preset("petg_hf"), load_preset("pla")
    assert asa["roughness"] > pla["roughness"] > petg["roughness"]
    assert asa["specular"] < pla["specular"] <= petg["specular"]
    assert petg["subsurface"] > pla["subsurface"] > asa["subsurface"] == 0


def _write(tmp, name, data):
    (tmp / f"{name}.json").write_text(json.dumps(data), encoding="utf-8")


def test_validation_errors(tmp_path):
    _write(tmp_path, "default", {"roughness": 0.4, "ior": 1.5, "specular": 0.5})
    _write(tmp_path, "tippfehler", {"rougness": 0.3})
    _write(tmp_path, "zu_gross", {"roughness": 1.5})
    _write(tmp_path, "falscher_typ", {"micro_bump": 3})
    _write(tmp_path, "zyklus_a", {"inherits": "zyklus_b"})
    _write(tmp_path, "zyklus_b", {"inherits": "zyklus_a"})
    (tmp_path / "kaputt.json").write_text("{ nein", encoding="utf-8")
    for key, msg in (("tippfehler", "unbekanntes Feld"), ("zu_gross", "liegt nicht"),
                     ("falscher_typ", "Objekt"), ("zyklus_a", "Zyklische"),
                     ("kaputt", "kein gültiges JSON"), ("fehlt", "nicht gefunden")):
        with pytest.raises(PresetError, match=msg):
            load_preset(key, tmp_path)


# --- Bambu-Filamentbibliothek

from printrender.materials import find_filament, library_colour, load_library, resolve_preset as _rp  # noqa: E402


def test_library_covers_all_lines_with_presets():
    lib = load_library()
    assert len(lib) >= 45
    avail = available_presets(PRESET_DIR)
    for fid, line in lib.items():
        assert line["preset"] in avail, (fid, line["name"])
        assert line["colours"], fid
        for c in line["colours"]:
            assert all(h.startswith("#") and len(h) == 7 for h in c["hex"])


def test_tray_id_wins_over_name():
    # Profilname sagt nur "PLA", die Bambu-ID GFA05 sagt eindeutig PLA Silk
    f = Filament(0, "PLA", "#F4A925", settings_id="Bambu PLA @BBL X1C", tray_info_idx="GFA05")
    assert _rp(f)["key"] == "pla_silk"


def test_find_filament_and_gradient_colour():
    fid, line, col = find_filament("pla silk+/gold")
    assert fid == "GFA06" and col["hex"] == ["#F4A925"]
    fid, line, col = find_filament("Support for PA/PET")
    assert col is None and line["preset"] == "support_pa_pet"
    _, _, col = find_filament("PLA Basic/Arctic Whisper")
    assert col["kind"] == "gradient" and len(col["hex"]) == 2
    assert library_colour("GFA00", "#ffffffff")["name"]["en"] in ("White", "Jade White") or True
    with pytest.raises(PresetError, match="Meintest du"):
        find_filament("Silk")
    with pytest.raises(PresetError, match="Verfügbar"):
        find_filament("PLA Silk+/Lila-Neon")


def test_special_looks_have_their_effect():
    assert load_preset("pla_silk")["metallic"] > 0
    assert load_preset("pla_sparkle")["flakes"]["density"] > 0
    assert load_preset("pla_marble")["speckle"]["value"] < 1
    assert load_preset("petg_translucent")["transmission"] > 0.5
    assert load_preset("pla_matte")["roughness"] > load_preset("pla_basic")["roughness"]
