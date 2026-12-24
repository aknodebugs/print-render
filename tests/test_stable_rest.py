"""Stabile Auflage einer Baugruppe (arrange.stable_rest), ohne Blender."""
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addon"))
from printrender.rest import stable_rest  # noqa: E402
from scipy.spatial import ConvexHull  # noqa: E402


def _normals(pts):
    h = ConvexHull(pts)
    return h.equations[:, :3]


def _box(lo, hi, n=6):
    g = np.stack(np.meshgrid(*[np.linspace(a, b, n) for a, b in zip(lo, hi)]), -1).reshape(-1, 3)
    return g


def test_stable_box_stays():
    pts = _box((0, 0, 0), (0.2, 0.1, 0.05))
    R = stable_rest(pts, _normals(pts))
    assert np.allclose(R, np.eye(3), atol=1e-6)


def test_tipping_assembly_lies_down():
    # Kasten schwebt auf einem dünnen Rohr, das seitlich weit herausragt: kippt um
    box = _box((0, 0, 0.1), (0.2, 0.2, 0.2))
    pipe = _box((0.25, 0.09, 0.0), (0.27, 0.11, 0.1))
    pts = np.concatenate([box, pipe])
    R = stable_rest(pts, _normals(pts))
    q = pts @ R.T
    sup = q[q[:, 2] <= q[:, 2].min() + 1e-3]
    com = q.mean(axis=0)
    # Schwerpunkt liegt innerhalb der Auflage
    assert sup[:, 0].min() < com[0] < sup[:, 0].max()
    assert sup[:, 1].min() < com[1] < sup[:, 1].max()
    assert not np.allclose(R, np.eye(3))


def test_wavy_print_surface_still_stands():
    """Gedruckte Unterseite ist durch die Bahnen leicht wellig (±0,15 mm): die Box muss trotzdem
    flach auf der Unterseite stehen bleiben, nicht auf eine Kante kippen."""
    rng = np.random.default_rng(3)
    g = np.linspace(0, 1, 15)
    X, Y, Z = np.meshgrid(g * 0.12, g * 0.08, g * 0.04)
    pts = np.stack([X.ravel(), Y.ravel(), Z.ravel()], axis=1)
    pts = pts[(np.isin(pts[:, 0], [0, 0.12])) | np.isin(pts[:, 1], [0, 0.08]) | np.isin(pts[:, 2], [0, 0.04])]
    pts = pts + rng.normal(0, 0.00015, pts.shape)
    from scipy.spatial import ConvexHull
    R = stable_rest(pts, ConvexHull(pts).equations[:, :3])
    assert R[2, 2] > 0.99


def test_tilted_facet_does_not_block_flat_pose():
    """Flacher Sechskant-Puck: die erste Hüllfacette der welligen Unterseite ist 2,5° schräg. Er muss
    trotzdem flach liegen bleiben und nicht hochkant auf einer Sechskantseite stehen."""
    a = np.radians(np.arange(0, 360, 60))
    ring = np.stack([np.cos(a), np.sin(a)], axis=1) * 0.04
    pts = np.concatenate([np.column_stack([ring * k, np.full(6, z)]) for z in (0, 0.02) for k in (0.3, 0.7, 1.0)])
    t = np.radians(2.5)
    tilted = np.array([[np.sin(t), 0, -np.cos(t)], [-np.sin(t), 0, np.cos(t)]])
    sides = np.stack([np.cos(a + np.pi / 6), np.sin(a + np.pi / 6), np.zeros(6)], axis=1)
    R = stable_rest(pts, np.concatenate([tilted, sides]))
    assert R[2, 2] > 0.999
