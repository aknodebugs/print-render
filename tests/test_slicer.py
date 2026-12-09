"""Slicer-Anbindung (Profilwahl, Benutzer-Presets). Braucht eine installierte Bambu Studio."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addon"))
from printrender import slicer  # noqa: E402

try:
    PROF = slicer.Profiles()
except slicer.SliceError:
    PROF = None
pytestmark = pytest.mark.skipif(PROF is None, reason="Bambu Studio nicht installiert")


def test_machine_and_nozzle():
    assert PROF.machine("X1C", 0.6) == "Bambu Lab X1 Carbon 0.6 nozzle"
    assert PROF.machine("a1m", 0.4) == "Bambu Lab A1 mini 0.4 nozzle"
    with pytest.raises(slicer.SliceError):
        PROF.machine("X1C", 0.5)


def test_process_follows_layer_height():
    m = PROF.machine("X1C", 0.4)
    assert PROF.process(m, 0.2).startswith("0.20mm Standard")
    assert PROF.process(m, 0.12).startswith("0.12mm")
    assert PROF.process(m, 0.2, "Strength").startswith("0.20mm Strength")


def test_inherits_resolved():
    p = PROF.resolve("0.20mm Standard @BBL X1C")
    assert float(p["layer_height"]) == pytest.approx(0.2)
    assert "inherits" not in p


def test_user_presets_only_hold_changes(tmp_path):
    s = slicer.SliceSettings(nozzle=0.6, layer_height=0.28, walls=3, infill=25)
    (machine, process), filament, info = slicer.build_profiles(s, tmp_path, PROF)
    proc = json.loads(Path(process).read_text(encoding="utf-8"))
    assert proc["inherits"] == info["process"] and proc["from"] == "User"
    assert proc["layer_height"] == "0.28" and proc["wall_loops"] == "3"
    assert proc["sparse_infill_density"] == "25%"
    assert proc["compatible_printers"] == ["Bambu Lab X1 Carbon 0.6 nozzle"]
    # Maschine: Kopie der System-Datei mit ausdrücklichem Bauraum (CLI löst ihn sonst nicht auf)
    mach = json.loads(Path(machine).read_text(encoding="utf-8"))
    assert mach["name"] == info["machine"] and mach["from"] == "system"
    assert float(mach["printable_height"]) >= 250


def test_needs_slicing(tmp_path):
    assert slicer.needs_slicing(tmp_path / "x.step")
    ex = Path(__file__).resolve().parents[1] / "examples" / "Bambu_Spool_Weight_1C_100.gcode.3mf"
    assert not slicer.needs_slicing(ex)


def test_lay_flat_and_registration_roundtrip(tmp_path):
    import numpy as np
    from printrender import assembly
    rng = np.random.default_rng(1)
    pts = rng.normal(size=(500, 3)) * [30, 20, 10]
    a = np.radians(37)
    r = np.array([[np.cos(a), -np.sin(a), 0], [np.sin(a), np.cos(a), 0], [0, 0, 1]]) @         np.array([[1, 0, 0], [0, 0, -1], [0, 1, 0]])
    m, err = assembly.kabsch(pts, pts @ r.T + [100, 120, 5])
    assert err < 1e-9 and np.allclose(m[:3, :3], r)
    # Quader 40x20x10, hochkant gestellt: grösste Fläche (40x20) muss unten landen
    box = np.array([[i, j, k] for i in (0, 10) for j in (0, 20) for k in (0, 40)], float)
    f = [(0,2,1),(1,2,3),(4,5,6),(5,7,6),(0,1,4),(1,5,4),(2,6,3),(3,6,7),(0,4,2),(2,4,6),(1,3,5),(3,7,5)]
    tri = box[np.array(f)].reshape(-1, 3)
    w = tri @ assembly.lay_flat_rotation(tri).T
    assert np.ptp(w[:, 2]) == pytest.approx(10.0, abs=1e-6)
