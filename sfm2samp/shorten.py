"""Load a source region and make it short: trim, keep or find a loop, cut the tail."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import soundfile as sf

from .model import Region

SILENCE_DB = -60.0


@dataclass
class Shortened:
    audio: np.ndarray          # float32, shape (frames, channels)
    rate: int
    loop: tuple[int, int] | None   # (start, end exclusive), frames
    how: str                   # 'source-loop' | 'auto-loop' | 'cut' | 'whole'
    src_seconds: float


@dataclass(frozen=True)
class Caps:
    loop_s: float = 3.0        # longest sample kept when it loops
    decay_s: float = 4.0       # longest sample kept when it decays without a loop


def load_region(r: Region) -> tuple[np.ndarray, int]:
    x, sr = sf.read(str(r.path), dtype="float32", always_2d=True)
    if r.path_r is not None:
        y, _ = sf.read(str(r.path_r), dtype="float32", always_2d=True)
        n = min(len(x), len(y))
        x = np.concatenate([x[:n, :1], y[:n, :1]], axis=1)
    if x.shape[1] == 2 and np.allclose(x[:, 0], x[:, 1], atol=1e-4):
        x = x[:, :1]                      # dual-mono files are mono
    return x, sr


def _rms_env(mono: np.ndarray, win: int) -> np.ndarray:
    n = len(mono) // win
    if n == 0:
        return np.array([np.sqrt(np.mean(mono ** 2))]) if len(mono) else np.zeros(1)
    return np.sqrt(np.mean(mono[: n * win].reshape(n, win) ** 2, axis=1))


def _db(x: float) -> float:
    return 20 * np.log10(max(x, 1e-9))


def find_loop(mono: np.ndarray, sr: int, end: int, min_len: int, max_len: int,
              win: int) -> int | None:
    """Best loop start for a loop ending at `end`: the point whose preceding
    `win` frames correlate best with the `win` frames before `end`."""
    lo = max(win, end - max_len)
    hi = end - min_len
    if hi <= lo:
        return None
    tmpl = mono[end - win:end].astype(np.float64)
    seg = mono[lo - win:hi].astype(np.float64)
    nfft = 1 << int(np.ceil(np.log2(len(seg) + win)))
    corr = np.fft.irfft(np.fft.rfft(seg, nfft) * np.conj(np.fft.rfft(tmpl, nfft)), nfft)
    corr = corr[: len(seg) - win + 1]
    c2 = np.concatenate([[0.0], np.cumsum(seg ** 2)])
    energy = np.sqrt((c2[win:] - c2[:-win]) * np.sum(tmpl ** 2)) + 1e-12
    ncc = corr / energy[: len(corr)]
    # small bias toward longer loops: they sound less static
    bias = 0.02 * np.linspace(1, 0, len(ncc))
    i = int(np.argmax(ncc + bias))
    return lo + i


def crossfade_loop(x: np.ndarray, start: int, end: int, xf: int) -> None:
    """Blend the frames before `end` with those before `start`, in place, so the
    jump from end back to start is seamless."""
    xf = min(xf, start, (end - start) // 2)
    if xf < 16:
        return
    t = np.linspace(0, 1, xf, dtype=np.float32)[:, None]
    a = x[end - xf:end].copy()
    b = x[start - xf:start]
    x[end - xf:end] = a * np.sqrt(1 - t) + b * np.sqrt(t)


SEAM_LIMIT = 0.05


def seam_score(x: np.ndarray, start: int, end: int) -> float:
    """How badly the jump from end-1 back to start breaks the waveform: the
    change in slope across the seam, relative to the level before it."""
    if start < 1 or end - start < 2:
        return 0.0
    m = x.mean(axis=1) if x.ndim == 2 else x
    rms = float(np.sqrt(np.mean(m[max(0, end - 4000):end] ** 2))) + 1e-9
    return abs(float(m[start] - m[end - 1]) - float(m[start] - m[start - 1])) / rms


def _fade_out(x: np.ndarray, n: int) -> None:
    n = min(n, len(x))
    if n > 0:
        x[-n:] *= np.linspace(1, 0, n, dtype=np.float32)[:, None]


def shorten(r: Region, caps: Caps) -> Shortened:
    x, sr = load_region(r)
    src_s = len(x) / sr
    end = min(r.end or len(x), len(x))
    x = x[r.start:end].copy()
    loop = None
    if r.loop:
        ls, le = r.loop[0] - r.start, min(r.loop[1] - r.start, len(x))
        if 0 <= ls < le:
            loop = (ls, le)

    mono = x.mean(axis=1)
    peak = float(np.max(np.abs(mono))) if len(mono) else 0.0
    if peak == 0:
        return Shortened(x[:1], sr, None, "whole", src_s)

    # drop leading silence (keep 2 ms before the onset)
    thr = peak * 10 ** (-70 / 20)
    onset = int(np.argmax(np.abs(mono) > thr))
    onset = max(0, onset - int(0.002 * sr))
    if loop and onset > loop[0]:
        onset = 0
    if onset:
        x, mono = x[onset:], mono[onset:]
        if loop:
            loop = (loop[0] - onset, loop[1] - onset)

    loop_cap = int(caps.loop_s * sr)
    if loop and loop[1] <= loop_cap:
        x = x[: loop[1]].copy()
        xf = r.loop_xfade
        if not xf and seam_score(x, *loop) > SEAM_LIMIT:
            xf = int(min(0.05 * sr, (loop[1] - loop[0]) / 4))
        if xf:
            crossfade_loop(x, loop[0], loop[1], xf)
        return Shortened(x, sr, loop, "source-loop", src_s)

    # where does the sound end?
    win = max(1, int(0.02 * sr))
    env = _rms_env(mono, win)
    body = float(env.max())
    audible = np.nonzero(env > body * 10 ** (SILENCE_DB / 20))[0]
    tail_end = min(len(x), (int(audible[-1]) + 1) * win) if len(audible) else len(x)
    decay_cap = int(caps.decay_s * sr)

    if tail_end <= decay_cap and not loop:
        x = x[:tail_end].copy()
        _fade_out(x, int(0.01 * sr))
        return Shortened(x, sr, None, "whole", src_s)

    # a sustaining sound keeps most of its level until well past the loop cap
    at_cap = env[min(len(env) - 1, loop_cap // win - 1): min(len(env), loop_cap // win + 5)]
    sustaining = len(at_cap) and _db(float(at_cap.mean())) - _db(body) > -12.0
    if sustaining and len(x) >= loop_cap:
        end = loop_cap
        start = find_loop(mono, sr, end, min_len=int(0.15 * sr), max_len=int(min(1.5, caps.loop_s * 0.6) * sr),
                          win=int(0.03 * sr))
        if start is not None:
            x = x[:end].copy()
            crossfade_loop(x, start, end, int(0.08 * sr))
            return Shortened(x, sr, (start, end), "auto-loop", src_s)

    cut = min(tail_end, decay_cap)
    x = x[:cut].copy()
    _fade_out(x, int(min(0.2, 0.05 * cut / sr) * sr) if cut == decay_cap else int(0.01 * sr))
    return Shortened(x, sr, None, "cut", src_s)


def to_int16(x: np.ndarray, gain_db: float = 0.0, seed: int = 0) -> np.ndarray:
    """Float to 16-bit with TPDF dither."""
    rng = np.random.default_rng(seed)
    g = 10 ** (gain_db / 20)
    y = x * (32767.0 * g) + (rng.random(x.shape) - rng.random(x.shape))
    return np.clip(np.round(y), -32768, 32767).astype(np.int16)
