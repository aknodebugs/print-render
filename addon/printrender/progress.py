"""Fortschritt für die Oberfläche: eine Zeile "Schritt: <Text> | <Prozent>" je Arbeitsschritt.

Das Studio liest die Ausgabe von Blender mit und zeigt den aktuellen Schritt an. Prozent ist optional
(ohne Prozent zeigt das Studio die verstrichene Zeit)."""
from __future__ import annotations

import sys


def step(text: str, pct: float | None = None) -> None:
    line = f"Schritt: {text}" + (f" | {pct:.0f}" if pct is not None else "")
    print(line, flush=True)
    sys.stdout.flush()
