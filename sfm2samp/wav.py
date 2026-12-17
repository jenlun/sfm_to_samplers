"""16-bit WAV writer/reader with a 'smpl' chunk (root note and one forward loop)."""
from __future__ import annotations

import struct
from pathlib import Path

import numpy as np


def write_wav(path: Path, pcm: np.ndarray, rate: int, root: int,
              loop: tuple[int, int] | None = None) -> None:
    """pcm: int16, shape (frames, channels). loop end is exclusive here and is
    written inclusive, as the smpl chunk wants."""
    frames, ch = pcm.shape
    data = pcm.astype("<i2").tobytes()
    fmt = struct.pack("<HHIIHH", 1, ch, rate, rate * ch * 2, ch * 2, 16)
    loops = b""
    if loop:
        loops = struct.pack("<IIIIII", 0, 0, loop[0], loop[1] - 1, 0, 0)
    smpl = struct.pack("<IIIIIIIII", 0, 0, round(1e9 / rate), root, 0, 0, 0,
                       1 if loop else 0, 0) + loops
    chunks = [(b"fmt ", fmt), (b"smpl", smpl), (b"data", data)]
    body = b"WAVE" + b"".join(cid + struct.pack("<I", len(c)) + c + (b"\0" if len(c) % 2 else b"")
                               for cid, c in chunks)
    path.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)


def read_wav(path: Path) -> tuple[np.ndarray, int, int, tuple[int, int] | None]:
    """Returns (int16 pcm (frames, ch), rate, root, loop with exclusive end)."""
    b = path.read_bytes()
    assert b[:4] == b"RIFF" and b[8:12] == b"WAVE", path
    pos, rate, ch, root, loop, pcm = 12, 44100, 1, 60, None, None
    while pos + 8 <= len(b):
        cid, n = b[pos:pos + 4], struct.unpack_from("<I", b, pos + 4)[0]
        c = b[pos + 8:pos + 8 + n]
        if cid == b"fmt ":
            _, ch, rate = struct.unpack_from("<HHI", c)
        elif cid == b"smpl":
            root = struct.unpack_from("<I", c, 12)[0]
            if struct.unpack_from("<I", c, 28)[0]:
                ls, le = struct.unpack_from("<II", c, 36 + 8)
                loop = (ls, le + 1)
        elif cid == b"data":
            pcm = np.frombuffer(c, dtype="<i2").reshape(-1, ch)
        pos += 8 + n + (n & 1)
    return pcm, rate, root, loop
