"""Note names as SFM writes them: C3 = MIDI 60, so C-2 = 0."""
from __future__ import annotations

import re

_PC = {"C": 0, "C#": 1, "DB": 1, "D": 2, "D#": 3, "EB": 3, "E": 4, "F": 5, "F#": 6,
       "GB": 6, "G": 7, "G#": 8, "AB": 8, "A": 9, "A#": 10, "BB": 10, "B": 11}
_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]

# A note name followed by a separator, a velocity tag, a take suffix or the end.
NOTE_RE = re.compile(r"(?<![A-Za-z])([A-G](?:#|b)?)(-?\d)(?=$|[ _\-.]|V\d)")


def name_to_midi(name: str) -> int:
    m = re.fullmatch(r"([A-Ga-g](?:#|b)?)(-?\d)", name.strip())
    if not m:
        raise ValueError(f"not a note name: {name!r}")
    return _PC[m.group(1).upper()] + (int(m.group(2)) + 2) * 12


def midi_to_name(n: int) -> str:
    return f"{_NAMES[n % 12]}{n // 12 - 2}"


def note_in_filename(stem: str) -> int | None:
    """The last note name in a file stem, e.g. '60 Halen Strings OB C3' -> 60.

    The note name wins over SFM's numeric prefix, which is inconsistent between
    packs. The last match is used because preset names can contain letters
    that look like notes ('Bass D50 Pad C3')."""
    hits = list(NOTE_RE.finditer(stem))
    if not hits:
        return None
    m = hits[-1]
    n = _PC[m.group(1).upper()] + (int(m.group(2)) + 2) * 12
    return n if 0 <= n <= 127 else None


_VEL_RE = re.compile(r"(?:[ _]V(\d)|_000(\d))$")


def velocity_tag(stem: str) -> int:
    """0 for the base file, n for 'V<n+1>' or '_000n' suffixes (after stripping
    a 101-style random suffix is the caller's job)."""
    m = _VEL_RE.search(stem)
    if not m:
        return 0
    if m.group(1):
        return int(m.group(1)) - 1
    return int(m.group(2))
