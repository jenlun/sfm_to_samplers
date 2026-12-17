"""Reader for the Ableton Live Simpler/Sampler presets (.adg/.adv) SFM ships.

These are gzipped XML. For packs without SFZ files they are the only place that
holds the exact key/velocity mapping and the sustain loops."""
from __future__ import annotations

import gzip
import math
import xml.etree.ElementTree as ET
from pathlib import Path

from .model import Instrument, Region

SAMPLER_TAGS = ("OriginalSimpler", "MultiSampler")


class WavIndex:
    """All WAV files of a pack, looked up by file name plus directory hints."""

    def __init__(self, root: Path):
        self.by_name: dict[str, list[Path]] = {}
        for p in root.rglob("*"):
            if p.suffix.lower() in (".wav", ".aif", ".aiff") and not p.name.startswith("._"):
                self.by_name.setdefault(p.name.lower(), []).append(p)

    def find(self, name: str, hints: list[str]) -> Path | None:
        cands = self.by_name.get(name.lower())
        if not cands:
            return None
        if len(cands) == 1:
            return cands[0]
        hints_l = [h.lower() for h in hints if h]

        def score(p: Path) -> tuple[int, int]:
            parents = [x.lower() for x in p.parent.parts]
            s = 0
            for h, q in zip(reversed(hints_l), reversed(parents)):
                if h != q:
                    break
                s += 1
            # prefer the WAV folder over copies inside Kontakt/Ableton folders
            in_wav = int("wav" in parents)
            return (s, in_wav)

        return max(cands, key=score)


def _v(e: ET.Element | None, path: str, default=None):
    if e is None:
        return default
    x = e.find(path)
    return default if x is None else x.get("Value", default)


def _fv(e, path, default=0.0) -> float:
    try:
        return float(_v(e, path, default))
    except (TypeError, ValueError):
        return default


def _file_of(part: ET.Element) -> tuple[str | None, list[str]]:
    fr = part.find("SampleRef/FileRef")
    if fr is None:
        return None, []
    path = _v(fr, "Path")            # Live 11+
    if path:
        p = Path(path)
        return p.name, list(p.parent.parts)
    name = _v(fr, "Name")
    hints = [e.get("Dir", "") for e in fr.findall("RelativePath/RelativePathElement")]
    if not any(hints):
        hints = [e.get("Dir", "") for e in fr.findall("SearchHint/PathHint/RelativePathElement")]
    return name, hints


def parse_ableton(path: Path, pack: str, category: str, name: str, index: WavIndex) -> Instrument:
    root = ET.fromstring(gzip.open(path).read())
    inst = Instrument(pack=pack, category=category, name=name, source=path, kind="ableton")
    samplers = [e for t in SAMPLER_TAGS for e in root.iter(t)]
    missing = 0
    for s in samplers:
        for part in s.iter("MultiSamplePart"):
            fname, hints = _file_of(part)
            if not fname:
                continue
            wav = index.find(fname, hints)
            if wav is None:
                missing += 1
                continue
            lo, hi = int(_fv(part, "KeyRange/Min", 0)), int(_fv(part, "KeyRange/Max", 127))
            sus = part.find("SustainLoop")
            loop = None
            if sus is not None and _v(sus, "Mode", "0") not in ("0", None):
                ls, le = int(_fv(sus, "Start")), int(_fv(sus, "End"))
                if le > ls:
                    loop = (ls, le)
            vol = _fv(part, "Volume", 1.0)
            inst.regions.append(Region(
                path=wav, lokey=lo, hikey=hi, root=int(_fv(part, "RootKey", lo)),
                lovel=max(0, int(_fv(part, "VelocityRange/Min", 1))),
                hivel=int(_fv(part, "VelocityRange/Max", 127)),
                tune=_fv(part, "Detune", 0.0),
                gain_db=20 * math.log10(vol) if vol > 0 else -96.0,
                pan=_fv(part, "Panorama", 0.0),
                start=int(_fv(part, "SampleStart", 0)),
                end=int(_fv(part, "SampleEnd", 0)) or None,
                loop=loop,
                loop_xfade=int(_fv(sus, "Crossfade", 0)) if loop else 0,
            ))
    if missing:
        inst.missing = missing  # type: ignore[attr-defined]
    if inst.regions:
        base = max(r.gain_db for r in inst.regions)
        for r in inst.regions:
            r.gain_db -= base
        if min(r.lovel for r in inst.regions) == 1:
            for r in inst.regions:
                if r.lovel == 1:
                    r.lovel = 0
    if samplers:
        s = samplers[0]
        env = "VolumeAndPan/Envelope/"
        inst.attack = _fv(s, env + "AttackTime/Manual", 0.1) / 1000.0
        inst.decay = _fv(s, env + "DecayTime/Manual", 600) / 1000.0
        inst.sustain = _fv(s, env + "SustainLevel/Manual", 1.0)
        inst.release = _fv(s, env + "ReleaseTime/Manual", 50) / 1000.0
        inst.vel_track = _fv(s, "VolumeAndPan/VolumeVelScale/Manual", 0.35)
    return inst
