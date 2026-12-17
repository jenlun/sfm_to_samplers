"""Instruments built from note names in file names, for presets SFM ships
without any SFZ or Ableton mapping."""
from __future__ import annotations

import re
from pathlib import Path

from .model import Instrument, Region
from .notes import note_in_filename, velocity_tag

# A 4-character random tag after the note, as in '36_Hover_SH101_C1-8UFY'.
_RAND_SUFFIX = re.compile(r"-[A-Z0-9]{4}$")


def parse_folder(folder: Path, pack: str, category: str, name: str) -> Instrument:
    by_note: dict[tuple[int, int], Path] = {}
    for p in sorted(folder.iterdir()):
        if p.suffix.lower() != ".wav" or p.name.startswith("._"):
            continue
        stem = _RAND_SUFFIX.sub("", p.stem)
        vel = velocity_tag(stem)
        stem = re.sub(r"(?:[ _]V\d|_000\d)$", "", stem)
        note = note_in_filename(stem)
        if note is None:
            continue
        by_note.setdefault((note, vel), p)

    inst = Instrument(pack=pack, category=category, name=name, source=folder, kind="files")
    layers = sorted({v for _, v in by_note})
    nl = len(layers)
    for li, vel in enumerate(layers):
        notes = sorted(n for n, v in by_note if v == vel)
        lovel = round(li * 128 / nl)
        hivel = round((li + 1) * 128 / nl) - 1
        for i, n in enumerate(notes):
            lo = 0 if i == 0 else (notes[i - 1] + n) // 2 + 1
            hi = 127 if i == len(notes) - 1 else (n + notes[i + 1]) // 2
            inst.regions.append(Region(path=by_note[(n, vel)], lokey=lo, hikey=hi, root=n,
                                       lovel=lovel, hivel=hivel))
    return inst
