"""Update-Prüfung über GitHub: der Programmordner ist ein Git-Klon, aktualisiert wird per fast-forward-Pull.

Ohne Git oder ohne Internet passiert nichts (Fehler landen nur im Protokoll). Lokale Änderungen an
verfolgten Dateien verhindern das automatische Einspielen, damit nichts überschrieben wird.
"""
from __future__ import annotations

import subprocess
from dataclasses import dataclass, field

from . import core, system


def _git(*args: str, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run([core.git_exe() or "git", "-C", str(core.ROOT), *args], capture_output=True, text=True,
                          errors="replace", timeout=timeout, creationflags=system.CREATE_NO_WINDOW)


@dataclass
class UpdateInfo:
    available: bool = False
    behind: int = 0
    current: str = ""
    latest: str = ""
    changes: list[str] = field(default_factory=list)
    dirty: bool = False
    error: str = ""


def current_version() -> str:
    try:
        r = _git("rev-parse", "--short", "HEAD", timeout=10)
        return r.stdout.strip() if r.returncode == 0 else "unbekannt"
    except Exception:
        return "unbekannt"


def check() -> UpdateInfo:
    info = UpdateInfo(current=current_version())
    try:
        if _git("rev-parse", "--is-inside-work-tree", timeout=10).returncode != 0:
            info.error = "Programmordner ist kein Git-Klon"
            return info
        f = _git("fetch", "--quiet", "origin", timeout=90)
        if f.returncode != 0:
            info.error = (f.stderr or "fetch fehlgeschlagen").strip().splitlines()[-1]
            return info
        branch = _git("rev-parse", "--abbrev-ref", "HEAD", timeout=10).stdout.strip() or "main"
        remote = f"origin/{branch}"
        n = _git("rev-list", "--count", f"HEAD..{remote}", timeout=10)
        info.behind = int(n.stdout.strip() or 0) if n.returncode == 0 else 0
        info.latest = _git("rev-parse", "--short", remote, timeout=10).stdout.strip()
        if info.behind:
            info.available = True
            info.changes = _git("log", "--format=%s", f"HEAD..{remote}", "-n", "15", timeout=10).stdout.splitlines()
        info.dirty = bool(_git("status", "--porcelain", "--untracked-files=no", timeout=20).stdout.strip())
    except Exception as e:  # noqa: BLE001 – Netzwerk/Git dürfen den Start nie stören
        info.error = str(e)
    return info


def install() -> tuple[bool, str]:
    """Spielt die neue Version ein (nur fast-forward). Gibt (ok, Meldung) zurück."""
    try:
        if _git("status", "--porcelain", "--untracked-files=no", timeout=20).stdout.strip():
            return False, "Lokale Änderungen vorhanden – bitte zuerst einchecken oder verwerfen"
        r = _git("pull", "--ff-only", "--quiet", timeout=180)
        if r.returncode != 0:
            return False, (r.stderr or "pull fehlgeschlagen").strip()
        return True, f"Aktualisiert auf {current_version()}"
    except Exception as e:  # noqa: BLE001
        return False, str(e)
