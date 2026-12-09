"""Tests Meilenstein 2 (ohne Blender): Querschnitt-Sweep."""
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "addon"))

from printrender.gcode import ToolPath  # noqa: E402
from functools import partial  # noqa: E402

from printrender.geometry import FEATURE_IDS  # noqa: E402
from printrender.geometry import sweep_paths as _sweep_real  # noqa: E402

# Massprüfungen mit mathematisch perfekten Bahnen; die Unregelmäßigkeit hat eigene Tests.
sweep_paths = partial(_sweep_real, irregularity=0, layer_overlap=1.0)


def test_irregularity_is_small_and_deterministic():
    pts = [(0, 0, .2), (20, 0, .2)]
    m1 = _sweep_real([_path(pts)], k=8)
    m2 = _sweep_real([_path(pts)], k=8)
    assert np.array_equal(m1.verts, m2.verts)                 # gleicher Seed -> gleiche Geometrie
    assert m1.n_verts > 2 * 8                                 # lange Strecke wurde unterteilt
    ys = m1.verts.reshape(-1, 8, 3)[:, :, 1]
    widths = ys.max(axis=1) - ys.min(axis=1)
    assert widths.std() > 0.001                               # Breite schwankt ...
    assert np.all(np.abs(widths - 0.41) < 0.03)               # ... aber nur ein paar Prozent
    m3 = _sweep_real([_path(pts)], k=8, seed=99)
    assert not np.array_equal(m1.verts, m3.verts)


def _path(pts, w=0.42, h=0.2, feature="Outer wall", tool=0, layer=1):
    return ToolPath(feature, tool, 1, layer, h, [tuple(p) for p in pts], [w] * len(pts))


def _face_normals(m):
    out = []
    for s, t in zip(m.loop_start, m.loop_total):
        idx = m.loop_verts[s:s + t]
        v = m.verts[idx].astype(np.float64)
        n = np.zeros(3)
        for i in range(t):       # Newell-Verfahren
            a, b = v[i], v[(i + 1) % t]
            n += [(a[1] - b[1]) * (a[2] + b[2]), (a[2] - b[2]) * (a[0] + b[0]), (a[0] - b[0]) * (a[1] + b[1])]
        out.append((n / np.linalg.norm(n), v.mean(axis=0)))
    return out


def test_straight_bead_dimensions_and_normals():
    m = sweep_paths([_path([(0, 0, 0.2), (10, 0, 0.2)])], k=8)
    assert m.n_verts == 16 and m.n_faces == 8 + 2
    ys, zs = m.verts[:, 1], m.verts[:, 2]
    # Breite ~0.42, Höhe ~0.2, Unterkante bei z=0
    assert ys.max() - ys.min() == pytest.approx(0.42, abs=0.02)
    assert zs.min() == pytest.approx(0.0, abs=0.01) and zs.max() == pytest.approx(0.2, abs=0.01)
    # Oberseite flach: es gibt zwei Ring-Punkte mit maximaler Höhe
    ring = m.verts[:8]
    assert np.sum(np.isclose(ring[:, 2], ring[:, 2].max())) == 2
    # Alle Normalen zeigen nach aussen
    axis_y, axis_z = 0.0, 0.1
    for n, c in _face_normals(m)[:8]:
        assert n[1] * (c[1] - axis_y) + n[2] * (c[2] - axis_z) > 0
    (ns, cs), (ne, ce) = _face_normals(m)[8:]
    assert ns[0] < -0.99 and ne[0] > 0.99          # Deckel vorne/hinten


def test_corner_keeps_width():
    # Quadrat 10x10 im Uhrzeigersinn; an den Ecken Gehrung -> Wand bleibt 0.42 dick
    sq = [(0, 0, .2), (10, 0, .2), (10, 10, .2), (0, 10, .2), (0, 0, .2)]
    m = sweep_paths([_path(sq)], k=8)
    ring_corner = m.verts[8:16]           # Punkt (10,0)
    # Abstand der äussersten Punkte zur Linie x=10 bzw. y=0 = halbe Breite
    off = ring_corner[np.argmax(ring_corner[:, 0])]
    assert abs(off[0] - 10) == pytest.approx(0.21, abs=0.02)
    assert abs(off[1] - 0) == pytest.approx(0.21, abs=0.02)


def test_attributes_and_multiple_paths():
    p1 = _path([(0, 0, .2), (1, 0, .2)], tool=0, layer=1)
    p2 = _path([(0, 0, .4), (1, 0, .4), (1, 1, .4)], tool=2, layer=2, feature="Top surface")
    m = sweep_paths([p1, p2], k=6)
    assert m.n_verts == (2 + 3) * 6
    assert set(m.face_tool) == {0, 2}
    assert set(m.face_feature) == {FEATURE_IDS["Outer wall"], FEATURE_IDS["Top surface"]}
    assert len(m.loop_verts) == m.loop_total.sum()
    assert m.loop_verts.max() < m.n_verts
    # keine Quads zwischen den Bahnen
    assert (1 + 2) * 6 + 4 == m.n_faces


def test_degenerate_inputs():
    assert sweep_paths([]).n_verts == 0
    m = sweep_paths([_path([(0, 0, .2), (0, 0, .2), (0, 0, .2)])])
    assert m.n_verts == 0                  # nur doppelte Punkte -> nichts
    m = sweep_paths([_path([(0, 0, .2), (1, 0, .2), (0, 0, .2)])])   # 180°-Umkehr
    assert np.isfinite(m.verts).all()


def test_tiny_sideways_first_segment_does_not_twist():
    # wie im echten G-Code (Schicht 154): 0,011 mm Segment fast quer zur Wand am Bahnanfang
    pts = [(0, 0, .2), (-0.006, -0.009, .2), (-5, 0, .2), (-10, 0, .2)]
    m = sweep_paths([_path(pts)], k=8, seam_residual=None)
    ring0 = m.verts[:8]
    # Querschnitt muss quer zur Fahrtrichtung (-x) liegen: x-Ausdehnung klein, y = Breite
    assert np.ptp(ring0[:, 0]) < 0.05
    assert np.ptp(ring0[:, 1]) == pytest.approx(0.42, abs=0.03)


def test_seam_gap_is_closed_to_residual():
    # Quadrat-Schleife, Ende 0.3 mm vor dem Start (Seam Gap)
    sq = [(0, 0, .2), (10, 0, .2), (10, 10, .2), (0, 10, .2), (0, 0.3, .2)]
    m = sweep_paths([_path(sq)], k=8, seam_residual=0.04)
    assert m.n_verts == 6 * 8                         # ein Punkt angehängt
    end_ring = m.verts[-8:]
    assert end_ring[:, 1].mean() == pytest.approx(0.04, abs=1e-3)
    m2 = sweep_paths([_path(sq)], k=8, seam_residual=None)
    assert m2.n_verts == 5 * 8                        # abgeschaltet
    # Standard: leichte Überlappung über den Start hinaus
    m4 = sweep_paths([_path(sq)], k=8)
    assert m4.verts[-8:, 1].mean() == pytest.approx(-0.05, abs=1e-3)
    # Ende exakt auf dem Start -> Verlängerung entlang der ersten Bahnrichtung (+x)
    closed = sq[:-1] + [(0, 0, .2)]
    m5 = sweep_paths([_path(closed)], k=8)
    assert m5.verts[-8:, 0].mean() == pytest.approx(0.05, abs=1e-3)
    # offene Linie (Abstand gross) bleibt offen
    m3 = sweep_paths([_path([(0, 0, .2), (10, 0, .2), (10, 10, .2), (0, 10, .2), (0, 3, .2)])])
    assert m3.n_verts == 5 * 8


def test_narrow_bead_vertical_stadium():
    m = sweep_paths([_path([(0, 0, .3), (5, 0, .3)], w=0.2, h=0.3)], k=8)
    assert np.ptp(m.verts[:, 1]) <= 0.2 + 1e-6
    assert np.ptp(m.verts[:, 2]) == pytest.approx(0.3, abs=0.02)


def test_layer_overlap_leaves_realistic_groove():
    """Zwei Schichten übereinander: überlappen sich, nur eine schmale, flache Fuge bleibt."""
    from printrender.geometry import profile
    pts0 = [(0, 0, .2), (10, 0, .2)]
    pts1 = [(0, 0, .4), (10, 0, .4)]
    m = _sweep_real([_path(pts0), _path(pts1)], k=16, irregularity=0)
    rings = m.verts.reshape(-1, 16, 3)
    z_top_layer0 = rings[0, :, 2].max()
    z_bot_layer1 = rings[-1, :, 2].min()
    assert z_top_layer0 > z_bot_layer1                       # Schichten greifen ineinander
    # Kerbtiefe an der Schichtgrenze (Profil analytisch): wenige Hundertstel mm
    from printrender.geometry import LAYER_OVERLAP, PROFILE_EXPONENT
    n, ov, a = PROFILE_EXPONENT, LAYER_OVERLAP, 0.21
    depth = a * (1 - (1 - (1 / ov) ** n) ** (1 / n))
    assert 0.02 < depth < 0.045
    assert profile(8).shape == (8, 2)
