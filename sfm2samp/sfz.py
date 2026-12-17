"""SFZ reader for the files Samples From Mars ships.

Handles their quirks: header tags after a comment on the same line, backslash
paths relative to the .sfz, `loopmode=` typos, `0pitchlfo_freq`, and
loopstart/loopend without a loop_mode (which SFM's own players loop)."""
from __future__ import annotations

import re
from pathlib import Path

from .model import Instrument, Region
from .notes import name_to_midi

_HEADER_RE = re.compile(r"<(\w+)>")
_OPCODE_RE = re.compile(r"(?:(?<=\s)|^)([A-Za-z_][A-Za-z0-9_]*)=")
_COMMENT_RE = re.compile(r"//[^<\n]*")


def _fix_typos(text: str) -> str:
    text = re.sub(r"\bloopmode=", "loop_mode=", text)
    text = re.sub(r"\b0pitchlfo_freq=", "pitchlfo_freq=", text)
    return text


def _parse_opcodes(body: str) -> dict[str, str]:
    """`a=1 sample=dir\\with spaces\\x.wav b=2` -> dict. A value runs until the
    next opcode, so sample paths may contain spaces."""
    out: dict[str, str] = {}
    hits = list(_OPCODE_RE.finditer(body))
    for i, m in enumerate(hits):
        end = hits[i + 1].start() if i + 1 < len(hits) else len(body)
        out[m.group(1)] = body[m.end():end].strip()
    return out


def parse_sections(text: str) -> list[tuple[str, dict[str, str]]]:
    text = _COMMENT_RE.sub(" ", _fix_typos(text))
    parts = _HEADER_RE.split(text)
    # parts = [pre, hdr1, body1, hdr2, body2, ...]
    return [(parts[i], _parse_opcodes(parts[i + 1])) for i in range(1, len(parts) - 1, 2)]


def _key(v: str) -> int:
    v = v.strip()
    try:
        return int(v)
    except ValueError:
        return name_to_midi(v)


def _f(d: dict, k: str, default: float) -> float:
    try:
        return float(d[k])
    except (KeyError, ValueError):
        return default


def parse_sfz(path: Path, pack: str, category: str, name: str) -> Instrument:
    text = path.read_text(encoding="latin-1")
    global_: dict[str, str] = {}
    master: dict[str, str] = {}
    group: dict[str, str] = {}
    default_path = ""
    regions: list[Region] = []
    merged_first: dict[str, str] | None = None

    for hdr, ops in parse_sections(text):
        if hdr == "control":
            default_path = ops.get("default_path", default_path)
        elif hdr == "global":
            global_, master, group = ops, {}, {}
        elif hdr == "master":
            master, group = ops, {}
        elif hdr == "group":
            group = ops
        elif hdr == "region":
            d = {**global_, **master, **group, **ops}
            if "sample" not in d:
                continue
            rel = (default_path + d["sample"]).replace("\\", "/")
            wav = (path.parent / rel).resolve()
            if "key" in d:
                lo = hi = root = _key(d["key"])
            else:
                lo = _key(d.get("lokey", "0"))
                hi = _key(d.get("hikey", "127"))
                root = _key(d.get("pitch_keycenter", str(lo)))
            mode = d.get("loop_mode", "")
            loop = None
            if "loopstart" in d and "loopend" in d and mode not in ("no_loop", "one_shot"):
                ls, le = int(float(d["loopstart"])), int(float(d["loopend"]))
                if le > ls:
                    loop = (ls, le + 1)          # SFZ loopend is inclusive
            end = int(float(d["end"])) + 1 if "end" in d else None
            regions.append(Region(
                path=wav, lokey=lo, hikey=hi, root=root,
                lovel=int(_f(d, "lovel", 0)), hivel=int(_f(d, "hivel", 127)),
                tune=_f(d, "tune", 0.0) + 100 * _f(d, "transpose", 0.0),
                gain_db=_f(d, "volume", 0.0) - _f(global_, "volume", 0.0),
                pan=_f(d, "pan", 0.0) / 100.0,
                start=int(_f(d, "offset", 0)), end=end, loop=loop,
            ))
            if merged_first is None:
                merged_first = d

    d = merged_first or {}
    inst = Instrument(pack=pack, category=category, name=name, source=path, kind="sfz",
                      regions=regions)
    inst.attack = _f(d, "ampeg_attack", 0.0)
    inst.decay = _f(d, "ampeg_decay", 10.0)
    inst.sustain = _f(d, "ampeg_sustain", 100.0) / 100.0
    inst.release = _f(d, "ampeg_release", 0.3)
    inst.vel_track = _f(d, "amp_veltrack", 100.0) / 100.0
    inst.bend = round(abs(_f(d, "bend_up", 200.0)) / 100)
    if d.get("filtype", "lpf_2p").startswith("lpf") and "cutoff" in d:
        inst.cutoff_hz = _f(d, "cutoff", 20000.0)
    inst.volume_db = _f(d, "volume", 0.0)
    # region gain_db was computed relative to the global volume; make it relative
    # to the first region so it carries only per-region differences.
    base = regions[0].gain_db if regions else 0.0
    for r in regions:
        r.gain_db -= base
    return inst
