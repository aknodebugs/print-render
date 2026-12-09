import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from studio import core  # noqa: E402


def _gate(monkeypatch):
    monkeypatch.setattr(core.PowerGate, "_sample", lambda self: None)       # kein Messthread
    return core.PowerGate()


def test_renders_when_free(monkeypatch):
    g = _gate(monkeypatch)
    cfg = core.json.loads(core.json.dumps(core.DEFAULT_CONFIG))
    g.gpu_others, g.cpu_others = 3.0, 5.0
    assert g.check(cfg, False)[0]


def test_pauses_after_sustained_load_and_resumes_later(monkeypatch):
    g = _gate(monkeypatch)
    cfg = core.json.loads(core.json.dumps(core.DEFAULT_CONFIG))
    t = [1000.0]
    monkeypatch.setattr(core.time, "time", lambda: t[0])
    g.free_since = t[0]
    g.gpu_others = 90.0
    assert g.check(cfg, True)[0]                       # Last gerade erst begonnen
    t[0] += cfg["power"]["pause_after_seconds"] + 1
    assert not g.check(cfg, True)[0]                   # jetzt pausieren
    g.gpu_others = 0.0
    t[0] += 5
    assert not g.check(cfg, True)[0]                   # noch nicht lange genug frei
    t[0] += cfg["power"]["resume_after_seconds"] + 1
    assert g.check(cfg, True)[0]                       # weiter
