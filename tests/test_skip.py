"""Von Hand übersprungene Bauteile legt die Ordnerüberwachung nie wieder an."""
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from studio import core  # noqa: E402
from tests.test_dedupe import STEP, _Store  # noqa: E402


def test_uebersprungen_bleibt_draussen(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "log", lambda msg: None)
    monkeypatch.setattr(core, "load_config", lambda: {"render": {"res": "1080"}})
    f = tmp_path / "teil.step"
    f.write_text(STEP.format(n="teil", t="1"))
    (tmp_path / "kopie").mkdir()
    (tmp_path / "kopie" / "kopie.step").write_text(STEP.format(n="kopie", t="2"))   # gleicher Inhalt
    old = time.time() - 3600
    for p in (f, tmp_path / "kopie" / "kopie.step"):
        os.utime(p, (old, old))
    cfg = {"render": {}, "watch": {"enabled": True, "folders": [str(tmp_path)], "patterns": ["*.step"],
                                   "exclude": [], "min_age_minutes": 0}}
    st = _Store()
    added = core.scan_folders(cfg, st)
    assert len(added) == 1
    st.skip(st.jobs)
    assert st.jobs[0].state == core.SKIPPED
    f.write_text(STEP.format(n="teil", t="neu"))          # Datei geändert -> trotzdem nicht neu
    assert core.scan_folders(cfg, st) == []
    assert len(st.jobs) == 1 and st.next_waiting() is None
