import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addon"))
from printrender.support_marks import SupportMap  # noqa: E402


def _iface(z=5.0):
    # dichtes Interface-Feld 10x10 mm, Oberkante z, Linienabstand 0,5 mm
    return [(0.0, y, 10.0, y, z, 0.4, 0.2, True) for y in np.arange(0, 10.01, 0.5)]


def test_contact_only_just_above_support_top():
    m = SupportMap(_iface())
    V = np.array([[5, 5, 5.2], [5, 5, 6.5], [5, 5, 4.0], [30, 30, 5.2]], float)
    c = m.contact(V)
    assert c[0] > 0.9          # Unterseite der ersten Schicht über dem Interface
    assert c[1] == 0 and c[2] == 0 and c[3] == 0


def test_sidewall_beside_support_stays_clean():
    m = SupportMap(_iface())
    # Wand 0,55 mm neben der äussersten Support-Linie (xy-Abstand des Slicers)
    V = np.array([[5, 10.0 + 0.2 + 0.35, 5.1]], float)
    assert m.contact(V)[0] == 0


def test_down_weight_limits_to_bead_bottom():
    m = SupportMap(_iface())
    V = np.array([[[5, 5, 5.2], [5, 5, 5.2]]], float)
    c = m.contact(V, down=np.array([[1.0, 0.0]]))
    assert c[0, 0] > 0.9 and c[0, 1] == 0
