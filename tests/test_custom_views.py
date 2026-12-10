import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "addon"))
sys.path.insert(0, str(ROOT))

from printrender import custom  # noqa: E402


def test_sanitize_clamps_camera_and_name():
    v = custom.sanitize({"name": "Mein Bild!", "elevation": -20, "zoom": 10, "azimuth": 270, "yaw": -30})
    assert v["name"] == "mein_bild"
    assert v["elevation"] == custom.ELEV_MIN          # nie unter die Tischkante
    assert v["zoom"] == custom.ZOOM_MAX
    assert v["azimuth"] == -90
    assert v["yaw"] == 330


def test_load_accepts_object_list_and_file(tmp_path):
    assert len(custom.load('{"layout":"upright"}')) == 1
    f = tmp_path / "v.json"
    f.write_text(json.dumps([{"name": "a"}, {"name": "b"}]), encoding="utf-8")
    assert [v["name"] for v in custom.load(str(f))] == ["a", "b"]


def test_cluster_decimate_reduces_and_keeps_extent():
    g = np.linspace(0, 1, 40)
    x, y = np.meshgrid(g, g)
    verts = np.stack([x.ravel(), y.ravel(), np.zeros(x.size)], 1)
    idx = np.arange(x.size).reshape(40, 40)
    a, b, c, d = idx[:-1, :-1].ravel(), idx[:-1, 1:].ravel(), idx[1:, :-1].ravel(), idx[1:, 1:].ravel()
    faces = np.concatenate([np.stack([a, b, d], 1), np.stack([a, d, c], 1)])
    v2, f2 = custom.cluster_decimate(verts, faces, 0.1)
    assert len(f2) < len(faces) / 10 and len(f2) > 0
    assert v2.min() < 0.06 and v2[:, :2].max() > 0.94


def test_render_command_passes_custom_views():
    from studio import core
    cfg = dict(core.DEFAULT_CONFIG, blender="blender", output="out")
    s = {"mood": "gaming", "layouts": "all", "views": "all", "format": "16:9", "quality": "preview",
         "bed": "auto", "printer": "X1C", "nozzle": 0.4,
         "custom_views": [{"name": "eigene_1", "layout": "upright", "yaw": 0, "azimuth": 10, "elevation": 20,
                           "zoom": 1}]}
    cmd = core.render_command(cfg, core.Job("a.3mf", s))
    i = cmd.index("--custom-views")
    assert json.loads(cmd[i + 1])[0]["azimuth"] == 10


def test_sanitize_pan_is_clamped():
    from printrender.custom import sanitize
    v = sanitize({"pan_x": 5, "pan_y": -5, "zoom": 0.1})
    assert v["pan_x"] == 0.8 and v["pan_y"] == -0.8 and v["zoom"] == 0.25
    assert sanitize({})["pan_x"] == 0.0
