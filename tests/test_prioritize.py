"""Knopf "Jetzt rendern" mit Auswahl: vorziehen und laufenden Auftrag unterbrechen."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from studio import core  # noqa: E402


class FakeProc:
    pid = 0
    killed = False

    def poll(self):
        return 0 if self.killed else None

    def kill(self):
        self.killed = True


def _setup(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "JOBS_FILE", tmp_path / "jobs.json", raising=False)
    monkeypatch.setattr(core.system, "resume", lambda pid: None)
    monkeypatch.setattr(core, "log", lambda msg: None)
    store = core.JobStore.__new__(core.JobStore)
    import threading
    store.lock, store.jobs, store.save = threading.RLock(), [], lambda: None
    jobs = [core.Job(f"/x/{n}.step", {}) for n in "abcd"]
    store.jobs[:] = jobs
    r = core.Runner(store)
    return store, r, jobs


def test_vorziehen_unterbricht_laufenden(tmp_path, monkeypatch):
    store, r, (a, b, c, d) = _setup(tmp_path, monkeypatch)
    a.state = "fertig"
    r.job, r.proc = b, FakeProc()
    b.state = "läuft"
    r.prioritize([d])
    assert r.proc.killed
    assert b.state == "wartend"
    assert store.jobs[:2] == [d, b]
    assert store.next_waiting() is d
    assert r.force_run


def test_vorziehen_ohne_laufenden(tmp_path, monkeypatch):
    store, r, (a, b, c, d) = _setup(tmp_path, monkeypatch)
    c.state = "abgebrochen"
    r.prioritize([c])
    assert store.next_waiting() is c and c.state == "wartend"


def test_laufenden_selbst_waehlen_unterbricht_nicht(tmp_path, monkeypatch):
    store, r, (a, b, c, d) = _setup(tmp_path, monkeypatch)
    r.job, r.proc = b, FakeProc()
    b.state = "läuft"
    r.prioritize([b])
    assert not r.proc.killed and b.state == "läuft"
