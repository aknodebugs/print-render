"""Windows-Systemabfragen ohne Zusatzpakete (ctypes): Leerlauf, Vollbild, Prozesse, GPU, CPU.

Damit entscheidet der Dienst, ob gerade gerendert werden darf:
* Leerlauf  – Sekunden seit der letzten Maus-/Tastatureingabe (GetLastInputInfo)
* Vollbild  – Vordergrundfenster deckt den ganzen Monitor (Spiel, Video, Präsentation)
* Prozesse  – läuft ein Programm aus der Sperrliste (CAD, Slicer, Spiele …)
* GPU       – Auslastung und Speicher per nvidia-smi
* Prozesssteuerung – Blender anhalten/fortsetzen (NtSuspendProcess) und Priorität senken
"""
from __future__ import annotations

import ctypes
import subprocess
import time
from ctypes import wintypes

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
ntdll = ctypes.windll.ntdll

CREATE_NO_WINDOW = 0x08000000
BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
IDLE_PRIORITY_CLASS = 0x00000040
PROCESS_ALL_ACCESS = 0x1F0FFF


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


def idle_seconds() -> float:
    li = _LASTINPUTINFO()
    li.cbSize = ctypes.sizeof(li)
    if not user32.GetLastInputInfo(ctypes.byref(li)):
        return 0.0
    return max(0.0, (kernel32.GetTickCount() - li.dwTime) / 1000.0)


class _RECT(ctypes.Structure):
    _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG), ("right", wintypes.LONG), ("bottom", wintypes.LONG)]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", _RECT), ("rcWork", _RECT), ("dwFlags", wintypes.DWORD)]


def foreground_fullscreen() -> bool:
    """Vordergrundfenster füllt seinen Monitor komplett (Spiel/Video im Vollbild)."""
    hwnd = user32.GetForegroundWindow()
    if not hwnd or hwnd in (user32.GetDesktopWindow(), user32.GetShellWindow()):
        return False
    cls = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, cls, 256)
    if cls.value in ("Progman", "WorkerW", "Shell_TrayWnd"):
        return False
    r = _RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(r)):
        return False
    mon = user32.MonitorFromWindow(hwnd, 2)
    mi = _MONITORINFO()
    mi.cbSize = ctypes.sizeof(mi)
    if not user32.GetMonitorInfoW(mon, ctypes.byref(mi)):
        return False
    m = mi.rcMonitor
    return r.left <= m.left and r.top <= m.top and r.right >= m.right and r.bottom >= m.bottom


def running_processes(exclude_pids=()) -> set[str]:
    """Namen aller laufenden Programme (klein, ohne .exe), ohne die angegebenen Prozess-IDs."""
    try:
        out = subprocess.run(["tasklist", "/fo", "csv", "/nh"], capture_output=True, text=True,
                             errors="replace", creationflags=CREATE_NO_WINDOW, timeout=10).stdout
    except Exception:
        return set()
    names = set()
    for line in out.splitlines():
        if line.startswith('"'):
            cols = line.strip().strip('"').split('","')
            if len(cols) > 1 and cols[1].isdigit() and int(cols[1]) in exclude_pids:
                continue
            n = cols[0].lower()
            names.add(n[:-4] if n.endswith(".exe") else n)
    return names


def gpu_usage() -> tuple[float, float] | None:
    """(Auslastung %, belegter Speicher MiB) der ersten NVIDIA-GPU, None ohne nvidia-smi."""
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=utilization.gpu,memory.used",
                              "--format=csv,noheader,nounits"], capture_output=True, text=True,
                             creationflags=CREATE_NO_WINDOW, timeout=10).stdout
        u, m = out.strip().splitlines()[0].split(",")
        return float(u), float(m)
    except Exception:
        return None


class _FILETIME(ctypes.Structure):
    _fields_ = [("lo", wintypes.DWORD), ("hi", wintypes.DWORD)]


def _ft(f: _FILETIME) -> int:
    return (f.hi << 32) | f.lo


class CpuMeter:
    """Gesamte CPU-Last zwischen zwei Abfragen (GetSystemTimes)."""

    def __init__(self):
        self._last = self._read()

    @staticmethod
    def _read():
        i, k, u = _FILETIME(), _FILETIME(), _FILETIME()
        kernel32.GetSystemTimes(ctypes.byref(i), ctypes.byref(k), ctypes.byref(u))
        return _ft(i), _ft(k), _ft(u)

    def percent(self) -> float:
        now = self._read()
        di, dk, du = (a - b for a, b in zip(now, self._last))
        self._last = now
        total = dk + du
        return 0.0 if total <= 0 else max(0.0, min(100.0, 100.0 * (total - di) / total))


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_void_p), ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", wintypes.LONG), ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260)]


def _process_tree(pid: int) -> list[int]:
    """pid und alle Kindprozesse (Toolhelp-Snapshot)."""
    snap = kernel32.CreateToolhelp32Snapshot(0x2, 0)
    children: dict[int, list[int]] = {}
    e = _PROCESSENTRY32W()
    e.dwSize = ctypes.sizeof(e)
    ok = kernel32.Process32FirstW(snap, ctypes.byref(e))
    while ok:
        children.setdefault(e.th32ParentProcessID, []).append(e.th32ProcessID)
        ok = kernel32.Process32NextW(snap, ctypes.byref(e))
    kernel32.CloseHandle(snap)
    tree, todo = [], [pid]
    while todo:
        q = todo.pop()
        if q in tree:
            continue
        tree.append(q)
        todo.extend(children.get(q, []))
    return tree


def _each(pid: int, fn_name: str) -> None:
    for p in _process_tree(pid):
        h = kernel32.OpenProcess(PROCESS_ALL_ACCESS, False, p)
        if h:
            getattr(ntdll, fn_name)(h)
            kernel32.CloseHandle(h)


def suspend(pid: int) -> None:
    _each(pid, "NtSuspendProcess")


def resume(pid: int) -> None:
    _each(pid, "NtResumeProcess")


def set_priority(pid: int, low: bool = True) -> None:
    h = kernel32.OpenProcess(PROCESS_ALL_ACCESS, False, pid)
    if h:
        kernel32.SetPriorityClass(h, IDLE_PRIORITY_CLASS if low else BELOW_NORMAL_PRIORITY_CLASS)
        kernel32.CloseHandle(h)


def gpu_busy_by_others(own_pids=()) -> float | None:
    """GPU-Auslastung (%) durch alle Prozesse außer ``own_pids``."""
    r = gpu_split(own_pids)
    return None if r is None else r[0]


def gpu_split(own_pids=()) -> tuple[float, float] | None:
    """GPU-Auslastung (%) (andere Prozesse, ``own_pids``) – über die Windows-Zähler
    „GPU Engine“ (pro Prozess). Es zählen 3D, Compute und Video; None, wenn die Zähler fehlen."""
    import csv
    import io
    import re
    try:
        out = subprocess.run(["typeperf", r"\GPU Engine(*)\Utilization Percentage", "-sc", "1"],
                             capture_output=True, text=True, errors="replace",
                             creationflags=CREATE_NO_WINDOW, timeout=20).stdout
        # typeperf beginnt mit einer Leerzeile und endet mit Statuszeilen: nur die breiten Zeilen zählen
        rows = [r for r in csv.reader(io.StringIO(out)) if len(r) > 1]
        head, vals = rows[0], rows[1]
    except Exception:
        return None
    own = set(own_pids)
    per_engine: dict[str, float] = {}
    mine: dict[str, float] = {}
    for name, v in zip(head[1:], vals[1:]):
        m = re.search(r"pid_(\d+)_.*?eng_(\d+)_engtype_(\w+)", name)
        if not m:
            continue
        pid, eng, typ = int(m.group(1)), m.group(2), m.group(3)
        if not (typ in ("3D", "VideoEncode", "VideoDecode", "Cuda") or typ.startswith("Compute")):
            continue
        d = mine if pid in own else per_engine
        try:
            d[typ + eng] = d.get(typ + eng, 0.0) + float(v)
        except ValueError:
            pass
    return (min(100.0, max(per_engine.values(), default=0.0)),
            min(100.0, max(mine.values(), default=0.0)))


class OwnCpu:
    """CPU-Anteil (% der Gesamtleistung) eines Prozessbaums zwischen zwei Abfragen."""

    def __init__(self):
        self._t = None
        self._wall = 0.0

    @staticmethod
    def _times(pid: int) -> int:
        total = 0
        for p in _process_tree(pid):
            h = kernel32.OpenProcess(0x1000, False, p)       # QUERY_LIMITED_INFORMATION
            if h:
                c, e, k, u = _FILETIME(), _FILETIME(), _FILETIME(), _FILETIME()
                if kernel32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e), ctypes.byref(k), ctypes.byref(u)):
                    total += _ft(k) + _ft(u)
                kernel32.CloseHandle(h)
        return total

    def percent(self, pid: int | None, ncpu: int) -> float:
        if not pid:
            self._t = None
            return 0.0
        now_t, now_w = self._times(pid), time.time()
        pct = 0.0
        if self._t is not None and now_w > self._wall:
            pct = 100.0 * ((now_t - self._t) / 1e7) / ((now_w - self._wall) * ncpu)
        self._t, self._wall = now_t, now_w
        return max(0.0, min(100.0, pct))


if __name__ == "__main__":
    c = CpuMeter()
    time.sleep(1)
    print(f"GPU durch andere: {gpu_busy_by_others()}")
    print(f"Leerlauf {idle_seconds():.0f} s, Vollbild {foreground_fullscreen()}, CPU {c.percent():.0f} %, "
          f"GPU {gpu_usage()}, {len(running_processes())} Prozesse")
