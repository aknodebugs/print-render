"""Shop-Fotosatz: Auswahl, Dateinamen, Presets und Studio-Befehl (ohne Blender)."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "addon")]
from printrender import moods, shop  # noqa: E402
from printrender.materials import PresetError  # noqa: E402
from studio import core  # noqa: E402


def test_default_set_is_valid_and_complete():
    cfg = shop.parse("")
    assert cfg["scenes"] == shop.scenes()
    s = shop.shots(cfg, "Halter-Größe")
    # 5 Szenen x 3 Farben x 2 Formate, dazu 2 weitere Ansichten auf Weiss für die erste Farbe
    assert len(s) == 5 * 3 * 2 + 2 * 2
    names = [x["jpg"] for x in s]
    assert len(set(names)) == len(names)
    assert "halter-groesse-weiss-schwarz.jpg" in names
    assert "halter-groesse-werkbank-orange-4x5.jpg" in names
    assert len({(x["dir"], x["stem"]) for x in s}) == len(s)


def test_every_variant_gets_the_same_views():
    s = shop.shots(shop.parse({"extra": False}), "Teil")
    per = [{(x["scene"], x["view"], x["format"]) for x in s if x["variant"] == i} for i in range(3)]
    assert per[0] == per[1] == per[2]


def test_shop_scenes_have_no_random_variation():
    for k in shop.scenes():
        assert moods.load_mood(k)["variation"] == {"enabled": False}, k


def test_shop_scenes_use_a_real_full_frame_camera():
    for k in shop.scenes():
        m = moods.load_mood(k)
        assert 28 <= m["lens_mm"] <= 75, k
        assert m["dof"]["real"] and m["dof"]["fstop"] == 2.8, k
        assert {"azimuth", "elevation"} <= set(m["shop"]), k


def test_closed_aperture_is_an_additional_set():
    one = shop.shots(shop.parse({}), "T")
    both = shop.shots(shop.parse({"aperture": "open,closed"}), "T")
    assert len(both) == 2 * len(one)
    assert {x["jpg"] for x in one} == {x["jpg"] for x in both if x["aperture"] == "open"}
    assert "t-werkbank-orange-scharf-4x5.jpg" in {x["jpg"] for x in both}
    assert len({(x["dir"], x["stem"]) for x in both}) == len({x["jpg"] for x in both}) == len(both)


def test_shop_scenes_are_plain_or_a_workbench_with_a_wall():
    """Nur einfarbiger Hintergrund oder Werkbank mit Wand – nie ein sichtbares HDRI-Panorama."""
    for k in shop.scenes():
        env = moods.load_mood(k)["environment"]
        plain = env["type"] == "ground" and env["horizon"] is False and env["saturation"] == 0
        assert env["type"] == "white" or plain or (env["type"] == "desk" and env["wall"]), k
        if plain:                                     # echter Scan mit Relief statt glattem Farbverlauf
            assert env["relief_m"] > 0 and env["dust"] > 0, k
        assert not env.get("decor"), k


def test_wooden_workbench_is_a_scan_of_real_boards():
    """Kein Dekor-Laminat: Bretter mit Fugen als echtes Relief; ohne Überblendung, sonst doppelte Fugen."""
    env = moods.load_mood("shop_werkbank_holz")["environment"]
    assert env["desk"] == "planks" and env["relief_m"] > 0 and env["relief_flat"] and env["antitile"] is False
    assert env["wall_micro"] < 0.3 and env["wall_bump"] < 0.6


def test_photo_finish_only_in_shop_scenes():
    from printrender.materials import load_preset, with_finish
    for k in moods.available_moods():
        assert (moods.load_mood(k).get("finish") == "photo") == (k in shop.scenes()), k
    p = load_preset("asa_cf")
    normal, photo = with_finish(p, None), with_finish(p, "photo")
    assert "photo" not in normal and "photo" not in photo
    assert normal == {k: v for k, v in p.items() if k != "photo"}
    assert photo["roughness"] < normal["roughness"] and photo["grain"]["size_mm"] > normal["grain"]["size_mm"]


def test_every_raster_line_has_its_own_value():
    import numpy as np
    from printrender.gcode import ToolPath
    from printrender.geometry import sweep_paths
    pts = [(0, 0, .2), (20, 0, .2), (20, .4, .2), (0, .4, .2), (0, .8, .2), (20, .8, .2)]
    path = ToolPath("Top surface", 0, None, 1, .2, points=pts, widths=[.42] * 6)
    m = sweep_paths([path], irregularity=0)
    assert len(np.unique(m.vert_bead)) == 1 and len(np.unique(m.vert_line)) == 5
    turn = m.vert_turn.reshape(len(pts), -1)[:, 0]            # Kehren und Enden; hier ist jeder Punkt eine Kehre
    assert turn.tolist() == [1.0] * len(pts)
    wall = ToolPath("Outer wall", 0, None, 1, .2, points=pts, widths=[.42] * 6)
    assert sweep_paths([wall], irregularity=0).vert_turn.max() == 0


def test_crop_from_full_frame():
    from studio.viewer3d import film_mm
    assert film_mm(True, 16 / 9) == 36 and film_mm(True, 9 / 16) == 36
    assert film_mm(True, 1.0) == 24 and film_mm(True, 4 / 5) == pytest.approx(30)
    assert film_mm(False, 1.0) == 36


def test_white_background_reaches_255_at_the_border():
    np = pytest.importorskip("numpy")
    from printrender.post import white_alpha
    a = np.full((100, 100), 0.3, np.float32)          # Schatten überall
    a[40:60, 40:60] = 1.0                             # Teil
    out = white_alpha(a)
    assert out[0].max() == out[:, -1].max() == 0
    assert (out[40:60, 40:60] == 1).all() and out[50, 30] > 0.2


def test_changed_perspective_gets_new_file():
    cfg = shop.parse({"scenes": ["shop_weiss"], "extra": False, "format": "1:1"})
    a = {"name": "ansicht", "layout": "upright", "yaw": 0, "azimuth": 10, "elevation": 20, "zoom": 1}
    one, two = (shop.shots(cfg, "T", [c])[0] for c in (a, {**a, "azimuth": 40}))
    assert one["stem"] != two["stem"] and one["jpg"] == two["jpg"]


@pytest.mark.parametrize("bad", [{"scenes": []}, {"scenes": ["gaming"]}, {"variants": []},
                                 {"variants": [{"name": "A", "filament": "ASA/Schwarz"}] * 2},
                                 {"variants": [{"name": "A", "filament": "Gibtsnicht/Rot"}]},
                                 {"format": "3:7"}, {"aperture": ""}, {"aperture": "f8"}])
def test_bad_settings_are_reported(bad):
    with pytest.raises(PresetError):
        shop.parse(bad)


def test_switched_off_variant_is_left_out():
    v = [dict(x, on=i != 1) for i, x in enumerate(shop.DEFAULT["variants"])]
    assert [x["name"] for x in shop.parse({"variants": v})["variants"]] == ["Schwarz", "Carbon"]


def test_studio_command_and_folder():
    cfg = json.loads(json.dumps(core.DEFAULT_CONFIG))
    cfg["output"] = "X:/out"
    cfg["shop"] = {"scenes": ["shop_werkbank"]}
    job = core.Job("X:/a/Teil.step", dict(cfg["render"], what="shop"))
    cmd = core.render_command(cfg, job)
    assert json.loads(cmd[cmd.index("--shop-set") + 1]) == {"scenes": ["shop_werkbank"]}
    assert "--video" not in cmd
    assert core.image_dir_for(cfg, job) == Path("X:/out/Teil/Shop")
