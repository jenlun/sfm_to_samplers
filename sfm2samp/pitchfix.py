"""Find and correct samples that sound whole octaves away from their mapped root.

Some SFM presets were sampled from instruments that fold notes outside their
range back by octaves (e.g. Emulator From Mars "1990 Bass": the files named
C#2..C5 play C#0..C2). The mapping then runs down in pitch as you play up.

Each source sample is tested against octave hypotheses of its labelled root:
the true period is the shortest candidate period (root, root ±1/2/3 octaves) at
which the waveform repeats. Presets whose samples all agree are left alone;
where the octave changes across the keyboard, roots are moved so every sample
sits on the octave of the largest block, and the duplicates this creates are
dropped. Only a folding pattern is acted on: a few long blocks whose octave
steps down going up the keyboard (out-of-range notes folding back).
"""
from __future__ import annotations

from collections import Counter
from dataclasses import replace

import numpy as np
import soundfile as sf

from .model import Instrument, Region

OCTAVES = (-3, -2, -1, 0, 1, 2)
TRUST_KEYS = (21, 100)     # outside this the period is too long/short to judge reliably
THRESH = 0.2


def _cmnd(x: np.ndarray, w: int, maxlag: int) -> np.ndarray:
    """YIN cumulative-mean-normalised difference for lags 0..maxlag over a
    window of w frames."""
    a = x[:w]
    n = 1 << int(np.ceil(np.log2(len(x) + w)))
    r = np.fft.irfft(np.conj(np.fft.rfft(a, n)) * np.fft.rfft(x, n), n)[: maxlag + 1]
    cs = np.concatenate([[0.0], np.cumsum(x * x)])
    taus = np.arange(maxlag + 1)
    d = (cs[w] - cs[0]) + (cs[w + taus] - cs[taus]) - 2 * r
    d[0] = 0.0
    out = np.ones_like(d)
    csum = np.cumsum(d[1:])
    out[1:] = d[1:] * taus[1:] / np.maximum(csum, 1e-12)
    return out


def octave_of(mono: np.ndarray, sr: int, root: int, tune_cents: float = 0.0) -> int | None:
    """How many octaves the sound sits from `root` (0 = as labelled), or None
    when no candidate period is clearly periodic."""
    hz = 440.0 * 2 ** ((root + tune_cents / 100 - 69) / 12)
    taus = {k: sr / (hz * 2 ** k) for k in OCTAVES}
    taus = {k: t for k, t in taus.items() if 8 <= t <= sr / 15}
    if not taus:
        return None
    maxlag = int(max(taus.values()) * 1.05) + 2
    w = max(2048, int(2.5 * max(taus.values())))
    votes = []
    for pos in (0.15, 0.4, 0.8):
        s = int(pos * sr)
        x = mono[s: s + w + maxlag].astype(np.float64)
        if len(x) < w + maxlag or np.sqrt(np.mean(x[:w] ** 2)) < 1e-3:
            continue
        c = _cmnd(x, w, maxlag)
        score = {}
        for k, t in taus.items():
            lo, hi = int(t * 0.97), int(np.ceil(t * 1.03)) + 1
            score[k] = float(c[lo:hi].min())
        best = min(score.values())
        if best > THRESH:
            continue
        # the shortest period that repeats about as well as the best one
        ok = [k for k, v in score.items() if v <= max(THRESH, 1.6 * best)]
        votes.append(max(ok))
    if not votes:
        return None
    k, n = Counter(votes).most_common(1)[0]
    return k if n * 2 > len(votes) else None


def _load(r: Region, seconds: float = 1.3) -> tuple[np.ndarray, int]:
    info = sf.info(str(r.path))
    stop = min(info.frames, r.start + int(seconds * info.samplerate))
    x, sr = sf.read(str(r.path), start=r.start, stop=stop, dtype="float32", always_2d=True)
    return x.mean(axis=1), sr


def measure(inst: Instrument) -> dict[int, int | None]:
    """Octave offset per region index."""
    out = {}
    for i, r in enumerate(inst.regions):
        if not TRUST_KEYS[0] <= r.root <= TRUST_KEYS[1]:
            out[i] = None
            continue
        try:
            mono, sr = _load(r)
            out[i] = octave_of(mono, sr, r.root, r.tune)
        except (RuntimeError, ValueError):
            out[i] = None
    return out


def folded_blocks(seq: list[int | None]) -> list[int] | None:
    """Octave per sample (in keyboard order) when `seq` looks like folding:
    a few long blocks whose octave only steps down going up the keyboard.
    None when the pattern is anything else (or too unsure to act on)."""
    known = [k for k in seq if k is not None]
    if len(known) < 8 or len(known) < 0.75 * len(seq) or len(set(known)) < 2:
        return None
    # clean single outliers (a sample that disagrees with both neighbours)
    clean = list(known)
    slips = 0
    for i in range(1, len(clean) - 1):
        if clean[i - 1] == clean[i + 1] != clean[i]:
            clean[i] = clean[i - 1]
            slips += 1
    if slips > 0.1 * len(clean):
        return None
    runs: list[list[int]] = []
    for k in clean:
        if runs and runs[-1][0] == k:
            runs[-1][1] += 1
        else:
            runs.append([k, 1])
    if len(runs) > 5 or any(n < 3 for _, n in runs):
        return None
    if any(b[0] >= a[0] for a, b in zip(runs, runs[1:])):
        return None                     # pitch must fold down going up
    # spread back over the unmeasured samples: they take the block they sit in
    out, it = [], iter(clean)
    last = clean[0]
    for k in seq:
        if k is not None:
            last = next(it)
            out.append(last)
        else:
            out.append(None)
    for i, k in enumerate(out):
        if k is None:
            nxt = next((x for x in out[i:] if x is not None), last)
            prev = next((x for x in reversed(out[:i]) if x is not None), nxt)
            out[i] = prev if prev == nxt else None
    return out if None not in out else None


def fix_octaves(inst: Instrument) -> tuple[Instrument, str]:
    """Return the instrument with octave-folded roots corrected, and a short
    note for the report ('' when nothing changed)."""
    if len(inst.regions) < 8:
        return inst, ""
    ks = measure(inst)
    shifts = {i: 0 for i in ks}
    # judge each velocity band on its own, along the keyboard
    bands: dict[tuple[int, int], list[int]] = {}
    for i, r in enumerate(inst.regions):
        bands.setdefault((r.lovel, r.hivel), []).append(i)
    for idx in bands.values():
        idx.sort(key=lambda i: inst.regions[i].root)
        folded = folded_blocks([ks[i] for i in idx])
        if folded is None:
            continue
        # the octave most samples sit on stays put (0 wins a tie), so the
        # fewest samples move
        counts = Counter(folded)
        ref = max(counts, key=lambda k: (counts[k], k == 0))
        for i, k in zip(idx, folded):
            shifts[i] = 12 * (k - ref)
    if not any(shifts.values()):
        return inst, ""
    # move roots, then keep one region per (root, velocity band): the one
    # needing the smallest correction
    regs: dict[tuple, tuple[int, Region]] = {}
    for i, r in enumerate(inst.regions):
        nr = replace(r, root=r.root + shifts[i])
        key = (nr.root, nr.lovel, nr.hivel)
        if key not in regs or abs(shifts[i]) < regs[key][0]:
            regs[key] = (abs(shifts[i]), nr)
    kept = [r for _, r in regs.values()]
    lo = min(r.lokey for r in inst.regions)
    hi = max(r.hikey for r in inst.regions)
    if kept:
        # keep the playable key range of the original preset
        kept.sort(key=lambda r: r.root)
        kept[0] = replace(kept[0], lokey=min(kept[0].lokey, lo))
        kept[-1] = replace(kept[-1], hikey=max(kept[-1].hikey, hi))
    moved = sum(1 for s in shifts.values() if s)
    note = (f"octave-fixed {moved}/{len(shifts)} samples "
            f"(roots now {min(r.root for r in kept)}-{max(r.root for r in kept)})")
    return replace(inst, regions=kept), note
