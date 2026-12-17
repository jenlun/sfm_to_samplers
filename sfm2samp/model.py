"""Format-neutral description of an SFM instrument preset."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Region:
    """One sample mapped to a key/velocity range, as the source preset defines it."""
    path: Path
    lokey: int
    hikey: int
    root: int
    lovel: int = 0
    hivel: int = 127
    tune: float = 0.0           # cents
    gain_db: float = 0.0
    pan: float = 0.0            # -1..1
    start: int = 0              # frames, absolute in the file
    end: int | None = None      # frames, exclusive, absolute
    loop: tuple[int, int] | None = None   # (start, end exclusive), absolute frames
    loop_xfade: int = 0         # frames of crossfade the source preset asked for
    path_r: Path | None = None  # right channel when the pack ships L/R mono files


@dataclass
class Instrument:
    pack: str
    category: str
    name: str
    source: Path                # preset file (.sfz / .adg / .adv) or WAV folder
    kind: str                   # 'sfz' | 'ableton' | 'files'
    regions: list[Region] = field(default_factory=list)
    attack: float = 0.0         # seconds
    decay: float = 10.0
    sustain: float = 1.0        # 0..1
    release: float = 0.3
    vel_track: float = 0.3      # 0..1 velocity -> amplitude
    bend: int = 2               # semitones
    cutoff_hz: float | None = None
    volume_db: float = 0.0

    @property
    def key(self) -> str:
        return f"{self.pack}/{self.category}/{self.name}"
