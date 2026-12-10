import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from studio import core  # noqa: E402


def test_desk_variants_pair():
    assert core.desk_variants("gaming") == ["gaming", "gaming_weiss"]
    assert core.desk_variants("gaming_weiss") == ["gaming", "gaming_weiss"]


def test_desk_variants_single():
    assert core.desk_variants("cozy") == ["cozy"]
    assert core.desk_variants("gibtsnicht") == ["gibtsnicht"]
