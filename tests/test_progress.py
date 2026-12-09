"""Fortschritt/Restzeit: Blender-Ausgabe wird richtig gezählt."""
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from studio import core  # noqa: E402


class _P:
    def __init__(self, text):
        self.stdout = io.StringIO(text)


def test_reader_counts_plan_images_and_video(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "log", lambda *a, **k: None)
    store = core.JobStore.__new__(core.JobStore)
    r = core.Runner.__new__(core.Runner)
    r.on_change = lambda: None
    job = core.Job(source=str(tmp_path / "x.step"), settings={})
    out = ("Geplant: 6 Bilder\n"
           "Bild assembled_front.png                 3840x2160  120.5 s\n"
           "Bild assembled_top.png                   3840x2160  100.0 s\n"
           "Video turntable.mp4: 120 Frames, 1920x1080, 64 Samples ...\n"
           + "x  render | Video append frame 1\n" * 10)
    r._reader(_P(out), job)
    assert job.planned == 6
    assert job.images == 2 and job.img_timed == 2 and abs(job.img_secs - 220.5) < 1e-6
    assert job.video_frames == 120 and job.video_done == 10
