"""STEP -> STL (binär) mit OpenCASCADE (Paket ``cadquery-ocp``), fein vernetzt fürs Slicen.

Bambu Studio liest STEP nur in der Oberfläche, nicht über die Kommandozeile. Deshalb wird STEP
vorher hier vernetzt. Läuft mit jeder Python-Umgebung, in der ``cadquery-ocp`` installiert ist:

    python tools/step_to_stl.py teil.step teil.stl [--deflection 0.005] [--angle 0.05]

Baugruppe in Einzelteile zerlegen (ein STL je Körper, Lage wie in der Konstruktion) samt
``manifest.json`` mit Namen und Art (``print`` = Druckteil, ``hardware`` = Schraube, Mutter,
Einschmelzmutter, Dummy … wird nicht gedruckt):

    python tools/step_to_stl.py baugruppe.step AUSGABEORDNER --split
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

HARDWARE = re.compile(r"schraube|mutter|scheibe|einschmelz|gewindeeinsatz|insert|screw|bolt|nut|washer|"
                      r"iso\s?\d|din\s?\d|dummy|kaufteil|magnet|lager|bearing", re.I)


def convert(src: str, dst: str, deflection: float = 0.005, angle: float = 0.05) -> int:
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.StlAPI import StlAPI_Writer
    from OCP.STEPControl import STEPControl_Reader

    r = STEPControl_Reader()
    if r.ReadFile(src) != IFSelect_RetDone:
        print(f"FEHLER: STEP-Datei nicht lesbar: {src}", file=sys.stderr)
        return 2
    r.TransferRoots()
    shape = r.OneShape()
    # relative=False: Sehnenfehler absolut in mm; fein genug, dass Rundungen im G-Code rund bleiben
    shape = _mesh(shape, deflection, angle)
    if not _write(shape, dst):
        print("FEHLER: STL konnte nicht geschrieben werden", file=sys.stderr)
        return 3
    return 0


def split(src: str, out_dir: str, deflection: float = 0.005, angle: float = 0.05) -> int:
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.StlAPI import StlAPI_Writer
    from OCP.STEPControl import STEPControl_Reader
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer

    r = STEPControl_Reader()
    if r.ReadFile(src) != IFSelect_RetDone:
        print(f"FEHLER: STEP-Datei nicht lesbar: {src}", file=sys.stderr)
        return 2
    r.TransferRoots()
    shape = r.OneShape()
    tr = r.WS().TransferReader()
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    parts, used = [], {}
    e = TopExp_Explorer(shape, TopAbs_SOLID)
    while e.More():
        solid = e.Current()
        e.Next()
        ent = tr.EntityFromShapeResult(solid, 1)
        name = ""
        try:
            name = ent.Name().ToCString() if ent is not None and ent.Name() is not None else ""
        except Exception:
            name = ""
        name = re.sub(r"[^\w\-]+", "_", name, flags=re.U).strip("_") or "Teil"
        used[name] = used.get(name, 0) + 1
        if used[name] > 1:
            name = f"{name}_{used[name]}"
        solid = _mesh(solid, deflection, angle)
        f = out / f"{name}.stl"
        if not _write(solid, f):
            print(f"FEHLER: {f} nicht geschrieben", file=sys.stderr)
            return 3
        parts.append({"name": name, "file": f.name, "kind": "hardware" if HARDWARE.search(name) else "print"})
    (out / "manifest.json").write_text(json.dumps({"source": str(src), "parts": parts}, indent=2,
                                                  ensure_ascii=False), encoding="utf-8")
    print(f"{len(parts)} Körper: " + ", ".join(f"{p['name']} ({p['kind']})" for p in parts))
    return 0


def _untriangulated(shape) -> int:
    from OCP.BRep import BRep_Tool
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopLoc import TopLoc_Location
    from OCP.TopoDS import TopoDS
    n, e = 0, TopExp_Explorer(shape, TopAbs_FACE)
    while e.More():
        if BRep_Tool.Triangulation_s(TopoDS.Face(e.Current()), TopLoc_Location()) is None:
            n += 1
        e.Next()
    return n


def _mesh(shape, deflection: float, angle: float):
    """Vernetzen. Manche Flächen (z. B. Kegel mit Naht) kann OpenCASCADE nicht direkt triangulieren –
    dann fehlen sie im STL, das Netz hat Löcher und Bambu Studio bricht das Slicen ab. In dem Fall die
    Geometrie in NURBS umwandeln (gleiche Form, allgemeine Flächen) und neu vernetzen."""
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    BRepMesh_IncrementalMesh(shape, deflection, False, angle, True)
    bad = _untriangulated(shape)
    if bad:
        from OCP.BRepBuilderAPI import BRepBuilderAPI_NurbsConvert
        nb = BRepBuilderAPI_NurbsConvert(shape, True).Shape()
        BRepMesh_IncrementalMesh(nb, deflection, False, angle, True)
        left = _untriangulated(nb)
        print(f"Hinweis: {bad} Fläche(n) nicht vernetzbar – als NURBS neu vernetzt"
              + (f" ({left} weiterhin fehlerhaft)" if left else ""))
        if left < bad:
            return nb
    return shape


def _write(shape, dst) -> bool:
    """STL schreiben. OpenCASCADE verstümmelt Umlaute im Pfad (Volumenkörper -> VolumenkÃ¶rper),
    daher erst in eine ASCII-Datei im Temp-Ordner, dann mit Python an den richtigen Namen verschieben."""
    import os
    import shutil
    import tempfile
    from OCP.StlAPI import StlAPI_Writer
    fd, tmp = tempfile.mkstemp(suffix=".stl", prefix="step2stl_")
    os.close(fd)
    try:
        w = StlAPI_Writer()
        w.ASCIIMode = False
        if not w.Write(shape, tmp) or os.path.getsize(tmp) == 0:
            return False
        shutil.move(tmp, str(dst))
        return True
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("src")
    ap.add_argument("dst")
    ap.add_argument("--deflection", type=float, default=0.005, help="max. Sehnenfehler in mm")
    ap.add_argument("--angle", type=float, default=0.05, help="max. Winkelfehler in rad")
    ap.add_argument("--split", action="store_true", help="dst ist ein Ordner: ein STL je Körper + manifest.json")
    a = ap.parse_args()
    if a.split:
        sys.exit(split(a.src, a.dst, a.deflection, a.angle))
    sys.exit(convert(a.src, a.dst, a.deflection, a.angle))
