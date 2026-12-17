"""Turn an Instrument into a compact, format-neutral preset folder:

    <out>/<Pack>/<Preset>/preset.json + <sample>.wav (16-bit, smpl chunk)

The E-mu and Akai writers both read these folders."""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np

from .model import Instrument, Region
from .notes import midi_to_name
from .pitchfix import fix_octaves
from .reduce import Zone, plan_zones
from .shorten import Caps, Shortened, shorten, to_int16
from .wav import write_wav

SPACINGS = (3, 4, 6, 8, 12)
SHORTER_CAPS = (Caps(2.0, 3.0), Caps(1.5, 2.0))


@dataclass
class Settings:
    max_mb: float = 10.0
    spacing: int = 3
    max_layers: int = 2
    caps: Caps = field(default_factory=Caps)
    fix_octaves: bool = True       # correct octave-folded roots (see pitchfix.py)


@dataclass
class SampleOut:
    name: str          # <= 20 chars, unique across the library (Akai keeps samples by name)
    file: str
    root: int
    rate: int
    channels: int
    frames: int
    loop: list[int] | None
    how: str


@dataclass
class ZoneOut:
    sample: str
    lokey: int
    hikey: int
    lovel: int
    hivel: int
    root: int
    tune: float
    gain_db: float
    pan: float


@dataclass
class PresetOut:
    pack: str
    category: str
    name: str
    short16: str       # E-mu preset/bank name
    akai20: str        # Akai program name
    source: str
    kind: str
    spacing: int
    layers: int
    caps: list[float]
    src_bytes: int
    bytes: int
    attack: float
    decay: float
    sustain: float
    release: float
    vel_track: float
    bend: int
    cutoff_hz: float | None
    samples: list[SampleOut]
    zones: list[ZoneOut]
    pitch_fix: str = ""            # what pitchfix changed, if anything


def compact(name: str) -> str:
    """'Halen Strings (Dark)' -> 'HalenStringsDark'."""
    words = re.findall(r"[A-Za-z0-9]+", name)
    return "".join(w[:1].upper() + w[1:] for w in words)


def ascii_name(s: str) -> str:
    return re.sub(r"[^ -~]", "_", s)


def _src_bytes(inst: Instrument) -> int:
    seen = set()
    total = 0
    for r in inst.regions:
        for p in (r.path, r.path_r):
            if p and p not in seen:
                seen.add(p)
                total += p.stat().st_size
    return total


class _Cache:
    def __init__(self):
        self.d: dict[tuple[int, Caps], Shortened] = {}

    def get(self, r: Region, caps: Caps) -> Shortened:
        k = (id(r), caps)
        if k not in self.d:
            self.d[k] = shorten(r, caps)
        return self.d[k]


def _size(zones: list[Zone], caps: Caps, cache: _Cache) -> int:
    seen = {}
    for z in zones:
        if id(z.region) not in seen:
            s = cache.get(z.region, caps)
            seen[id(z.region)] = s.audio.shape[0] * s.audio.shape[1] * 2
    return sum(seen.values())


def choose(inst: Instrument, st: Settings, cache: _Cache) -> tuple[list[Zone], Caps, int, int]:
    """Smallest change that fits the budget: wider spacing first, then shorter
    samples, then a single velocity layer."""
    limit = int(st.max_mb * 1024 * 1024)
    plans = [(sp, st.caps, st.max_layers) for sp in SPACINGS if sp >= st.spacing]
    plans += [(SPACINGS[-1], c, st.max_layers) for c in SHORTER_CAPS]
    plans += [(SPACINGS[-1], SHORTER_CAPS[-1], 1)]
    last = None
    for sp, caps, layers in plans:
        zones = plan_zones(inst, sp, layers)
        size = _size(zones, caps, cache)
        last = (zones, caps, sp, size)
        if size <= limit:
            break
    return last


def build_instrument(inst: Instrument, abbrev: str, out_root: Path, st: Settings,
                     used_names: set[str], used_programs: set[str] | None = None) -> PresetOut:
    pitch_fix = ""
    if st.fix_octaves:
        inst, pitch_fix = fix_octaves(inst)
    cache = _Cache()
    zones, caps, spacing, size = choose(inst, st, cache)
    n_layers = len({(z.lovel, z.hivel) for z in zones})

    used_programs = used_programs if used_programs is not None else set()
    short16 = _unique(f"{abbrev} {compact(inst.name)}"[:16], used_programs, 16, "e:")
    akai20 = _unique(ascii_name(f"{abbrev} {inst.name}")[:20].strip(), used_programs, 20, "a:")
    dest = out_root / _safe(inst.pack) / _safe(f"{inst.category} {inst.name}".strip())
    dest.mkdir(parents=True, exist_ok=True)
    for old in dest.glob("*.wav"):
        old.unlink()

    samples: dict[int, SampleOut] = {}
    zouts = []
    stem = f"{abbrev}{compact(inst.name)}"
    for z in zones:
        r = z.region
        if id(r) not in samples:
            s = cache.get(r, caps)
            layer = "" if n_layers == 1 else ("S" if z.hivel < 127 else "L")
            tail = f" {midi_to_name(r.root)}{layer}"
            name = _unique(stem[: 20 - len(tail)] + tail, used_names)
            pcm = to_int16(s.audio, seed=hash(name) & 0xFFFF)
            fname = re.sub(r"[^A-Za-z0-9#_ -]", "_", name) + ".wav"
            write_wav(dest / fname, pcm, s.rate, r.root, s.loop)
            samples[id(r)] = SampleOut(name, fname, r.root, s.rate, pcm.shape[1], pcm.shape[0],
                                       list(s.loop) if s.loop else None, s.how)
        zouts.append(ZoneOut(samples[id(r)].name, z.lokey, z.hikey, z.lovel, z.hivel, r.root,
                             r.tune, r.gain_db, r.pan))

    p = PresetOut(
        pack=inst.pack, category=inst.category, name=inst.name, short16=short16, akai20=akai20,
        source=str(inst.source), kind=inst.kind, spacing=spacing, layers=n_layers,
        caps=[caps.loop_s, caps.decay_s], src_bytes=_src_bytes(inst), bytes=size,
        attack=inst.attack, decay=inst.decay, sustain=inst.sustain, release=inst.release,
        vel_track=inst.vel_track, bend=inst.bend, cutoff_hz=inst.cutoff_hz,
        samples=list(samples.values()), zones=zouts, pitch_fix=pitch_fix)
    (dest / "preset.json").write_text(json.dumps(asdict(p), indent=1))
    return p


def _safe(s: str) -> str:
    return re.sub(r'[/\\:*?"<>|]', "_", s).strip()


def _unique(name: str, used: set[str], limit: int = 20, ns: str = "") -> str:
    base, n = name, 2
    while ns + name.upper() in used:
        suffix = f"_{n}"
        name = base[: limit - len(suffix)] + suffix
        n += 1
    used.add(ns + name.upper())
    return name


def load_preset(folder: Path) -> PresetOut:
    d = json.loads((folder / "preset.json").read_text())
    d["samples"] = [SampleOut(**s) for s in d["samples"]]
    d["zones"] = [ZoneOut(**z) for z in d["zones"]]
    return PresetOut(**d)
