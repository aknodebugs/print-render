import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "addon"))
sys.path.insert(0, str(ROOT))
from printrender.assembly import orientation_candidates, orientation_score  # noqa: E402


def _box(w, d, h):
    v = np.array([[x, y, z] for x in (0, w) for y in (0, d) for z in (0, h)], float)
    q = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    tri = []
    for a, b, c, d_ in q:
        tri += [v[[a, b, c]], v[[a, c, d_]]]
    return np.array(tri)


def test_candidates_auto_first_and_flat_on_largest_face():
    tri = _box(100, 50, 10)          # flache Platte
    c = orientation_candidates(tri)
    assert c[0]["auto"]
    sc = orientation_score(tri, np.array(c[0]["rot"]))
    assert abs(sc["height"] - 10) < 1e-6           # liegt flach
    assert len({tuple(np.round(np.array(x["rot"])[2], 3)) for x in c}) == len(c)   # keine Doppelten


def test_unstable_print_pose_never_chosen():
    """Auf einer Kante balancierend (z. B. Schiene auf den Fasen ihrer Zähne) wird nie gedruckt."""
    from printrender.assembly import _rot_down, print_orientation
    tri = _box(100, 20, 20)
    edge = orientation_score(tri, _rot_down(np.array([0.0, 1.0, -1.0])))
    assert edge["tip"] < 0                            # fällt sofort um
    flat = orientation_score(tri, np.eye(3))
    assert flat["tip"] > 40
    R, sc = print_orientation(tri)
    assert sc["tip"] >= 10
    assert all(c["rot"] is not None for c in orientation_candidates(tri))


def test_render_command_passes_print_rot():
    from studio import core
    cfg = dict(core.DEFAULT_CONFIG, blender="blender", output="out")
    s = dict(core.DEFAULT_CONFIG["render"], print_rot={"*": np.eye(3).tolist()})
    cmd = core.render_command(cfg, core.Job("a.stl", s))
    assert json.loads(cmd[cmd.index("--print-rot") + 1])["*"][2][2] == 1


def test_user_pause_survives_restart(tmp_path, monkeypatch):
    from studio import core
    monkeypatch.setattr(core, "PAUSE_FILE", tmp_path / "pausiert")
    r = core.Runner.__new__(core.Runner)
    r._user_paused = False
    r.user_paused = True
    assert (tmp_path / "pausiert").exists()
    r2 = core.Runner.__new__(core.Runner)
    r2._user_paused = core.PAUSE_FILE.exists()
    assert r2.user_paused
    r2.user_paused = False
    assert not (tmp_path / "pausiert").exists()


def test_to_front_puts_dropped_jobs_next(monkeypatch):
    from studio import core
    st = core.JobStore.__new__(core.JobStore)
    import threading
    st.lock = threading.RLock()
    st.save = lambda: None
    run, a, b, new = (core.Job(n, {}) for n in ("run.stl", "a.stl", "b.stl", "neu.stl"))
    run.state = "läuft"
    st.jobs = [run, a, b, new]
    st.to_front([new])
    assert [j.source for j in st.jobs] == ["neu.stl", "run.stl", "a.stl", "b.stl"]
    assert new.state == "wartend" and run.state == "läuft"
    assert next(j for j in st.jobs if j.state == "wartend") is new


def test_render_what_modes():
    from studio import core
    cfg = dict(core.DEFAULT_CONFIG, blender="blender", output="out")
    base = dict(core.DEFAULT_CONFIG["render"])

    def cmd(**kw):
        return core.render_command(cfg, core.Job("a.stl", dict(base, **kw)))
    c = cmd(what="alles")
    assert "--video" in c and "--with-images" in c
    c = cmd(what="video")
    assert "--video" in c and "--with-images" not in c
    c = cmd(what="bilder")
    assert "--video" not in c
    c = cmd(what="ansicht", custom_views=[{"name": "ansicht", "layout": "upright"}])
    assert "--only-custom" in c and "--video" not in c
    assert "--only-custom" not in cmd(what="ansicht")          # ohne Ansicht -> normale Bilder
