"""Kippwinkel: flach liegende Platte steht sicher, hochkant balancierte fällt um."""
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addon"))
from printrender.rest import tip_angle  # noqa: E402


def _box(sx, sy, sz):
    return np.array([(x, y, z) for x in (0, sx) for y in (0, sy) for z in (0, sz)], float)


def test_flach_liegt_sicher():
    pts = _box(0.1, 0.02, 0.005)                      # Leiste flach: breite Auflage, tiefer Schwerpunkt
    assert tip_angle(pts, pts.mean(axis=0)) > 60


def test_auf_der_spitze_faellt_um():
    # Leiste auf einer Kante: nur eine Linie liegt auf, Schwerpunkt seitlich daneben
    pts = np.array([(0, 0, 0), (0.1, 0, 0), (0, 0.004, 0.02), (0.1, 0.004, 0.02),
                    (0, -0.002, 0.02), (0.1, -0.002, 0.02)], float)
    com = np.array([0.05, 0.003, 0.01])
    assert tip_angle(pts, com) < 0


def test_hochkant_schmal_kippt_leicht():
    pts = _box(0.1, 0.003, 0.05)                      # 3 mm dünn, 50 mm hoch
    assert 0 < tip_angle(pts, pts.mean(axis=0)) < 8
