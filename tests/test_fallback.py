"""Ausweichordner, wenn Quell- oder Zielordner nicht erreichbar sind."""
import os
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from studio import core  # noqa: E402


def _runner(monkeypatch, jobs, cfg):
    monkeypatch.setattr(core, "log", lambda msg: None)
    monkeypatch.setattr(core, "load_config", lambda: cfg)
    store = core.JobStore.__new__(core.JobStore)
    store.lock, store.jobs, store.save = threading.RLock(), list(jobs), lambda: None
    return core.Runner(store)


def test_map_path(tmp_path):
    orig, alt = str(tmp_path / "nas" / "Auftraege"), str(tmp_path / "lokal")
    m = {orig: alt}
    assert core.map_path(os.path.join(orig, "a", "x.step"), m) == os.path.join(alt, "a", "x.step")
    assert core.map_path(str(tmp_path / "nas" / "Auftraege2" / "x.step"), m) is None


def test_quelle_offline_wartet_und_meldet(tmp_path, monkeypatch):
    offline = tmp_path / "nas"                       # existiert nicht = offline
    j = core.Job(str(offline / "a" / "x.step"), {})
    cfg = {"watch": {"folders": [str(offline)], "enabled": True}, "output": str(tmp_path / "out")}
    r = _runner(monkeypatch, [j], cfg)
    job, src = r.next_startable(r.effective(cfg))
    assert job is None and j.state == "wartend" and "nicht erreichbar" in j.message
    assert r.problem == ("source", str(offline))


def test_quelle_aus_ausweichordner(tmp_path, monkeypatch):
    offline, alt = tmp_path / "nas", tmp_path / "kopie"
    (alt / "a").mkdir(parents=True)
    (alt / "a" / "x.step").write_text("x")
    j = core.Job(str(offline / "a" / "x.step"), {})
    cfg = {"watch": {"folders": [str(offline)], "enabled": True}, "output": str(tmp_path / "out")}
    r = _runner(monkeypatch, [j], cfg)
    r.tmp_source_map[str(offline)] = str(alt)
    job, src = r.next_startable(r.effective(cfg))
    assert job is j and src == str(alt / "a" / "x.step")
    assert r.effective(cfg)["watch"]["folders"] == [str(alt)]


def test_datei_weg_ordner_da_ist_fehler(tmp_path, monkeypatch):
    j = core.Job(str(tmp_path / "fehlt.step"), {})
    cfg = {"watch": {"folders": [], "enabled": False}, "output": str(tmp_path / "out")}
    r = _runner(monkeypatch, [j], cfg)
    assert r.next_startable(r.effective(cfg)) == (None, None)
    assert j.state == "fehler"


def test_ziel_voruebergehend(tmp_path, monkeypatch):
    cfg = {"watch": {"folders": [], "enabled": False}, "output": chr(92) * 2 + "gibtsnicht" + chr(92) + "out"}
    r = _runner(monkeypatch, [], cfg)
    assert not r._ok(cfg["output"], create=True)
    r.tmp_output = str(tmp_path)
    assert r.effective(cfg)["output"] == str(tmp_path)
