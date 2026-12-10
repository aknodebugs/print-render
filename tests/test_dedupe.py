"""Duplikaterkennung beim Hinzufügen von Ordnern und eigene Filamentfarben."""
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "addon"))

from studio import core  # noqa: E402
from printrender.materials import find_filament  # noqa: E402

STEP = "ISO-10303-21;\nHEADER;\nFILE_NAME('{n}','{t}');\nENDSEC;\nDATA;\n#1=CARTESIAN_POINT('',(0.,0.,0.));\nENDSEC;\n"


class _Store(core.JobStore):
    def __init__(self):
        import threading
        self.lock = threading.RLock()
        self.jobs = []

    def save(self):
        pass


def test_dedupe(tmp_path):
    a = tmp_path / "a"
    (a / "sub" / "tief").mkdir(parents=True)
    (a / "teil.step").write_text(STEP.format(n="teil", t="2026-01-01"))
    (a / "sub" / "kopie.stp").write_text(STEP.format(n="kopie", t="2026-02-02"))   # gleicher Inhalt
    (a / "sub" / "tief" / "anders.step").write_text(STEP.replace("0.,0.,0.", "1.,0.,0.").format(n="x", t="y"))
    with zipfile.ZipFile(a / "halter.3mf", "w") as z:
        z.writestr("3D/3dmodel.model", "<model/>")
    (a / "halter.step").write_text(STEP.replace("0.,0.,0.", "2.,0.,0.").format(n="h", t="t"))
    (a / "_slice").mkdir()
    (a / "_slice" / "x.step").write_text("egal")
    files = core.collect([a], exclude=["_slice"])
    assert len(files) == 5
    st = _Store()
    new, skipped = core.dedupe(files, st)
    names = sorted(Path(f).name for f in new)
    assert names == ["anders.step", "halter.3mf", "teil.step"] or names == ["anders.step", "halter.3mf", "kopie.stp"]
    reasons = " ".join(w for _, w in skipped)
    assert "gleicher Inhalt" in reasons and "gleichnamige 3MF" in reasons
    # nochmal hinzufügen: alles schon da
    for f in new:
        st.add(f, {})
    new2, skipped2 = core.dedupe(files, st)
    assert sorted(Path(f).name for f in new2) == names        # gleiche Pfade bleiben erlaubt (Neu-Rendern)
    other = tmp_path / "b"
    other.mkdir()
    (other / "nochmal.step").write_text(STEP.format(n="z", t="2027"))
    new3, skipped3 = core.dedupe([str(other / "nochmal.step")], st)
    assert new3 == [] and "gleicher Inhalt" in skipped3[0][1]


def test_custom_hex_filament():
    fid, line, col = find_filament("PLA Matte/#3a3f47")
    assert line["name"] == "PLA Matte" and col["hex"] == ["#3A3F47"]
