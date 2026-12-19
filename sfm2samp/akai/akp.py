"""Akai S5000/S6000 program (.AKP) writer and reader.

Layout follows ConvertWithMoss's AKP implementation (LGPL; facts only, no code
copied). Not yet checked against a program saved by a real S6000: the
generation (chunk versions) is configurable for that reason.

    RIFF <size> APRG
      'prg ' 'out ' 'tune' 'lfo ' 'lfo ' 'mods'
      'kgrp' x N  { 'kloc' 'env '(amp) 'env '(filter) 'env '(aux) 'filt' 'zone' x4 }

Root notes and loop points are not in the AKP: they live in each WAV's 'smpl'
chunk. Zones refer to samples by name (no extension), in the same folder."""
from __future__ import annotations

import math
import struct
from dataclasses import dataclass, field

MAX_KEYGROUPS = 99
MIN_KEY = 21

# chunk versions per generation: (prg, tune, lfo, kloc, filt, zone)
_GEN = {1: (1, 1, 1, 1, 1, 1), 2: (1, 1, 2, 2, 2, 2), 3: (2, 2, 2, 2, 2, 3)}

PLAY_NO_LOOP, PLAY_ONE_SHOT, PLAY_LOOP_IN_REL, PLAY_LOOP_UNTIL_REL = 0, 1, 2, 3


@dataclass
class AkpZone:
    sample: str = ""
    lovel: int = 0
    hivel: int = 127
    fine: int = 0          # cents -50..50
    semi: int = 0          # -36..36
    pan: int = 0           # -50..50
    level: int = 0         # -100..100
    playback: int | None = None   # None = 'as sample'


@dataclass
class AkpKeygroup:
    lokey: int
    hikey: int
    zones: list[AkpZone] = field(default_factory=list)
    attack: int = 0        # 0..100 envelope units
    decay: int = 50
    sustain: int = 100
    release: int = 15
    cutoff: int = 100      # 0..100
    resonance: int = 0     # 0..12
    filter_mode: int = 0   # 0 = 2-pole LP, 3 = 2-pole BP, 7 = 2-pole HP
    fenv_attack: int = 0   # filter envelope, 0..100 envelope units
    fenv_decay: int = 50
    fenv_sustain: int = 100
    fenv_release: int = 15
    fenv_depth: int = 0    # -100..100, filter envelope -> cutoff


@dataclass
class AkpProgram:
    keygroups: list[AkpKeygroup]
    loudness: int = 85
    vel_sens: int = 25     # -100..100
    bend_up: int = 2
    bend_down: int = 2


def seconds_to_env(sec: float) -> int:
    """Envelope time in seconds to the 0..100 scale. Log fit through the S1000
    table points CWM uses: 0 -> 2.9 ms, 50 -> 0.39 s, 100 -> 47.5 s."""
    if sec <= 0.0029:
        return 0
    return max(0, min(100, round(math.log(sec / 0.0029) / 0.0971)))


def env_to_seconds(v: int) -> float:
    return 0.0029 * math.exp(0.0971 * v)


def hz_to_cutoff(hz: float) -> int:
    return max(0, min(100, round(100 * math.log2(max(hz, 1.0)) / math.log2(20000))))


def _chunk(cid: bytes, data: bytes) -> bytes:
    assert len(cid) == 4
    return cid + struct.pack("<I", len(data)) + data + (b"\0" if len(data) & 1 else b"")


def _s8(v: int) -> int:
    return int(v) & 0xFF


def _prg(ver: int, n: int) -> bytes:
    return bytes([ver, 0, n, 0, 2 if ver >= 2 else 0, 0])


def _out(p: AkpProgram) -> bytes:
    return bytes([1, p.loudness, 0, 0, 0, 0, 0, _s8(p.vel_sens)])


def _tune(ver: int, p: AkpProgram) -> bytes:
    b = bytearray(24 if ver >= 2 else 22)
    b[0] = ver
    b[0x0F], b[0x10] = p.bend_up, p.bend_down
    if ver >= 2:
        b[0x14] = 1
    return bytes(b)


def _lfo(ver: int, second: bool) -> bytes:
    b = bytearray(14 if ver >= 2 else 12)
    b[0] = ver
    if not second:
        b[1], b[2], b[6], b[7] = 1, 43, 1, 15     # triangle, rate 43, mod wheel 15
    else:
        b[5] = 1
        if ver >= 2:
            b[0x0D] = 5
    return bytes(b)


_MODS = [(2, 6), (2, 3), (1, 8), (1, 6), (1, 1), (4, 6), (5, 6), (3, 6), (7, 0), (8, 0),
         (6, 0), (0, 7), (0, 11), (2, 5), (9, 5), (9, 8), (9, 10)]


def _mods() -> bytes:
    b = bytearray(38)
    b[0], b[2] = 1, 17
    for i, (dest, src) in enumerate(_MODS):
        b[4 + 2 * i], b[5 + 2 * i] = dest, src
    return bytes(b)


def _kloc(ver: int, kg: AkpKeygroup) -> bytes:
    b = bytearray(16)
    b[0:4] = bytes([ver, 3, 1, 4])
    b[4], b[5] = max(MIN_KEY, kg.lokey), max(MIN_KEY, kg.hikey)
    b[0x0A] = 100
    return bytes(b)


def _env_amp(kg: AkpKeygroup) -> bytes:
    b = bytearray(18)
    b[0], b[1], b[3], b[4], b[7] = 1, kg.attack, kg.decay, kg.release, kg.sustain
    return bytes(b)


def _env_filter(kg: AkpKeygroup) -> bytes:
    """Second 'env ' chunk; its byte 9 is the envelope's depth into the cutoff
    (ConvertWithMoss AkpEnvelope: S5000/S6000 keep it here, not in 'filt')."""
    b = bytearray(18)
    b[0], b[1], b[3], b[4], b[7] = 1, kg.fenv_attack, kg.fenv_decay, kg.fenv_release, kg.fenv_sustain
    b[9] = _s8(max(-100, min(100, kg.fenv_depth)))
    return bytes(b)


def _env_aux() -> bytes:
    b = bytearray(18)
    b[0] = 1
    b[1:5] = bytes([0, 50, 50, 15])
    b[5:9] = bytes([100, 100, 100, 0])
    return bytes(b)


def _filt(ver: int, kg: AkpKeygroup) -> bytes:
    b = bytearray(10)
    b[0:4] = bytes([ver, kg.filter_mode, kg.cutoff, kg.resonance])
    if ver >= 2:
        b[9] = 5
    return bytes(b)


def _zone(ver: int, z: AkpZone | None) -> bytes:
    b = bytearray(48 if ver >= 3 else 46)
    b[0] = ver
    as_sample = 6 if ver >= 2 else 4
    if z is None or not z.sample:
        b[0x23], b[0x28], b[0x2B] = 127, as_sample, 1
        return bytes(b)
    name = z.sample.encode("ascii", "replace")[:20]
    b[1] = len(name)
    b[2:2 + len(name)] = name
    b[0x22], b[0x23] = z.lovel, z.hivel
    b[0x24], b[0x25] = _s8(z.fine), _s8(z.semi)
    b[0x27] = _s8(max(-50, min(50, z.pan)))
    b[0x28] = as_sample if z.playback is None else z.playback
    b[0x2A] = _s8(max(-100, min(100, z.level)))
    b[0x2B] = 1
    return bytes(b)


def write_akp(p: AkpProgram, gen: int = 1) -> bytes:
    v_prg, v_tune, v_lfo, v_kloc, v_filt, v_zone = _GEN[gen]
    kgs = p.keygroups[:MAX_KEYGROUPS]
    if len(p.keygroups) > MAX_KEYGROUPS:
        raise ValueError(f"{len(p.keygroups)} keygroups; the S5000/S6000 allows {MAX_KEYGROUPS}")
    body = [_chunk(b"prg ", _prg(v_prg, len(kgs))), _chunk(b"out ", _out(p)),
            _chunk(b"tune", _tune(v_tune, p)), _chunk(b"lfo ", _lfo(v_lfo, False)),
            _chunk(b"lfo ", _lfo(v_lfo, True)), _chunk(b"mods", _mods())]
    for kg in kgs:
        if len(kg.zones) > 4:
            raise ValueError("a keygroup holds at most 4 zones")
        zones = kg.zones + [None] * (4 - len(kg.zones))
        sub = (_chunk(b"kloc", _kloc(v_kloc, kg)) + _chunk(b"env ", _env_amp(kg))
               + _chunk(b"env ", _env_filter(kg)) + _chunk(b"env ", _env_aux())
               + _chunk(b"filt", _filt(v_filt, kg))
               + b"".join(_chunk(b"zone", _zone(v_zone, z)) for z in zones))
        body.append(_chunk(b"kgrp", sub))
    data = b"APRG" + b"".join(body)
    return b"RIFF" + struct.pack("<I", len(data)) + data


# ── reader (round-trip tests, and inspecting programs saved by an S6000) ────

def _chunks(b: bytes, pos: int, end: int):
    while pos + 8 <= end:
        cid = b[pos:pos + 4]
        n = struct.unpack_from("<I", b, pos + 4)[0]
        yield cid, b[pos + 8:pos + 8 + n]
        pos += 8 + n + (n & 1)


def read_akp(b: bytes) -> dict:
    assert b[:4] == b"RIFF" and b[8:12] == b"APRG", "not an AKP"
    out: dict = {"keygroups": [], "chunks": []}
    for cid, d in _chunks(b, 12, len(b)):
        out["chunks"].append((cid.decode(), len(d), d[0] if d else None))
        if cid == b"prg ":
            out["n_keygroups"] = d[2]
        elif cid == b"out ":
            out["loudness"], out["vel_sens"] = d[1], struct.unpack("b", d[7:8])[0]
        elif cid == b"tune":
            out["bend"] = (d[0x0F], d[0x10])
        elif cid == b"kgrp":
            kg: dict = {"zones": [], "envs": []}
            for sid, sd in _chunks(d, 0, len(d)):
                if sid == b"kloc":
                    kg["lokey"], kg["hikey"] = sd[4], sd[5]
                elif sid == b"env ":
                    kg["envs"].append(sd)
                elif sid == b"filt":
                    kg["filter"] = (sd[1], sd[2], sd[3])
                elif sid == b"zone":
                    n = sd[1]
                    if n:
                        kg["zones"].append({
                            "sample": sd[2:2 + n].decode("ascii"),
                            "lovel": sd[0x22], "hivel": sd[0x23],
                            "fine": struct.unpack("b", sd[0x24:0x25])[0],
                            "semi": struct.unpack("b", sd[0x25:0x26])[0],
                            "pan": struct.unpack("b", sd[0x27:0x28])[0],
                            "playback": sd[0x28],
                            "level": struct.unpack("b", sd[0x2A:0x2B])[0]})
            amp = kg["envs"][0]
            kg["amp"] = {"attack": amp[1], "decay": amp[3], "release": amp[4], "sustain": amp[7]}
            out["keygroups"].append(kg)
    return out
