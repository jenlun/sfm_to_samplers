"""Minimal FAT16 reader, used to check the images this package writes."""
from __future__ import annotations

import mmap
import struct
from pathlib import Path


def read_tree(path: Path) -> dict[str, bytes]:
    """Every file in the image with its contents."""
    return _walk(path, True)


def list_tree(path: Path) -> dict[str, int]:
    """Every file in the image with its size, without reading the data."""
    return _walk(path, False)


def _walk(path: Path, with_data: bool) -> dict:
    with open(path, "rb") as fh, mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as b:
        return _walk_mapped(b, with_data)


def _walk_mapped(b, with_data: bool) -> dict:
    part = 0
    if b[510:512] == b"\x55\xaa" and b[0] != 0xEB and b[450] in (0x04, 0x06, 0x0E):
        part = struct.unpack_from("<I", b, 454)[0] * 512
    bps, spc, rsvd, nfats, root_ents = struct.unpack_from("<HBHBH", b, part + 11)
    fatsz = struct.unpack_from("<H", b, part + 22)[0]
    fat_off = part + rsvd * bps
    fat = struct.unpack_from(f"<{fatsz * bps // 2}H", b, fat_off)
    root_off = fat_off + nfats * fatsz * bps
    data_off = root_off + root_ents * 32
    cb = spc * bps

    def chain(c: int) -> bytes:
        out = []
        while 2 <= c < 0xFFF8:
            o = data_off + (c - 2) * cb
            out.append(b[o:o + cb])
            c = fat[c]
        return b"".join(out)

    files: dict = {}

    def walk(data: bytes, prefix: str) -> None:
        lfn: list[tuple[int, bytes]] = []
        for o in range(0, len(data), 32):
            e = data[o:o + 32]
            if e[0] == 0:
                break
            if e[0] == 0xE5:
                lfn = []
                continue
            if e[11] == 0x0F:
                lfn.append((e[0] & 0x1F, e[1:11] + e[14:26] + e[28:32]))
                continue
            if e[11] & 0x08:
                lfn = []
                continue
            if lfn:
                name = b"".join(p for _, p in sorted(lfn)).decode("utf-16-le").split("\0")[0]
            else:
                base, ext = e[0:8].decode().rstrip(), e[8:11].decode().rstrip()
                name = base + ("." + ext if ext else "")
            lfn = []
            if name in (".", ".."):
                continue
            cl, size = struct.unpack_from("<H", e, 26)[0], struct.unpack_from("<I", e, 28)[0]
            if e[11] & 0x10:
                walk(chain(cl), f"{prefix}{name}/")
            else:
                if not with_data:
                    files[prefix + name] = size
                else:
                    files[prefix + name] = chain(cl)[:size] if size else b""

    walk(b[root_off:data_off], "")
    return files
