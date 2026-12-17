"""Build a FAT16 hard-disk image from a directory tree in one pass.

Nested folders, multi-cluster directories and VFAT long names. The image is
MBR-partitioned (one FAT16 partition at LBA 63), the way a PC formats a SCSI
disk, or a bare "superfloppy" volume with `mbr=False`."""
from __future__ import annotations

import os
import re
import struct
from dataclasses import dataclass, field
from pathlib import Path

SECTOR = 512
ATTR_DIR, ATTR_ARCHIVE, ATTR_LFN, ATTR_VOLUME = 0x10, 0x20, 0x0F, 0x08
EOC = 0xFFFF
_DOS_TIME = (12 << 11) | (0 << 5)                       # 12:00:00
_DOS_DATE = ((2026 - 1980) << 9) | (12 << 5) | 17       # 2026-12-17
_SHORT_OK = re.compile(r"[A-Z0-9!#$%&'()\-@^_`{}~]")


@dataclass
class Node:
    name: str
    src: Path | None = None              # file source; None for a directory
    children: list["Node"] = field(default_factory=list)
    size: int = 0
    first: int = 0                        # first cluster
    n_clusters: int = 0
    short: bytes = b""
    entries: list[bytes] = field(default_factory=list)   # directory contents (dirs)

    @property
    def is_dir(self) -> bool:
        return self.src is None

    def child_dir(self, name: str) -> "Node":
        for c in self.children:
            if c.is_dir and c.name.lower() == name.lower():
                return c
        n = Node(name)
        self.children.append(n)
        return n


def tree_from_paths(files: dict[str, Path]) -> Node:
    """{'SFM/OB/prog.AKP': Path(...)} -> tree."""
    root = Node("")
    for rel, src in sorted(files.items()):
        parts = rel.split("/")
        d = root
        for p in parts[:-1]:
            d = d.child_dir(p)
        d.children.append(Node(parts[-1], src=src, size=os.path.getsize(src)))
    return root


def _valid_83(name: str) -> bytes | None:
    if name in (".", ".."):
        return None
    base, dot, ext = name.partition(".")
    if "." in ext or not (1 <= len(base) <= 8) or len(ext) > 3:
        return None
    if name != name.upper() or not all(_SHORT_OK.match(c) for c in base + ext):
        return None
    return base.ljust(8).encode() + ext.ljust(3).encode()


def _short_name(name: str, used: set[bytes]) -> bytes:
    base, _, ext = name.rpartition(".") if "." in name else (name, "", "")
    clean = lambda s: "".join(c if _SHORT_OK.match(c) else "_" for c in s.upper().replace(" ", ""))
    b, e = clean(base) or "_", clean(ext)[:3]
    for n in range(1, 1_000_000):
        tail = f"~{n}"
        cand = (b[: 8 - len(tail)] + tail).ljust(8).encode() + e.ljust(3).encode()
        if cand not in used:
            return cand
    raise ValueError("no short name left")


def _checksum(short: bytes) -> int:
    s = 0
    for c in short:
        s = (((s & 1) << 7) + (s >> 1) + c) & 0xFF
    return s


def _lfn(name: str, short: bytes) -> list[bytes]:
    u = name.encode("utf-16-le") + b"\0\0"
    while len(u) % 26:
        u += b"\xff"
    parts = [u[i:i + 26] for i in range(0, len(u), 26)]
    ck = _checksum(short)
    out = []
    for i, p in enumerate(parts):
        e = bytearray(32)
        e[0] = (i + 1) | (0x40 if i == len(parts) - 1 else 0)
        e[1:11], e[11], e[13] = p[0:10], ATTR_LFN, ck
        e[14:26], e[28:32] = p[10:22], p[22:26]
        out.append(bytes(e))
    return out[::-1]


def _entry(short: bytes, attr: int, cluster: int, size: int) -> bytes:
    e = bytearray(32)
    e[0:11], e[11] = short, attr
    struct.pack_into("<HHHHHHHI", e, 14, _DOS_TIME, _DOS_DATE, _DOS_DATE, 0,
                     _DOS_TIME, _DOS_DATE, cluster & 0xFFFF, size)
    return bytes(e)


@dataclass
class Geometry:
    part_lba: int
    part_sectors: int
    spc: int
    rsvd: int
    fatsz: int
    root_ents: int
    n_clusters: int

    @property
    def cluster_bytes(self) -> int:
        return self.spc * SECTOR

    @property
    def root_start(self) -> int:              # sectors, relative to partition
        return self.rsvd + 2 * self.fatsz

    @property
    def data_start(self) -> int:
        return self.root_start + self.root_ents * 32 // SECTOR

    def cluster_offset(self, c: int) -> int:
        return (self.part_lba + self.data_start + (c - 2) * self.spc) * SECTOR


def geometry(size_mb: int, mbr: bool = True, spc: int | None = None) -> Geometry:
    disk = size_mb * 1024 * 1024 // SECTOR
    part_lba = 63 if mbr else 0
    part = disk - part_lba
    if spc is None:
        spc = next(s for s in (4, 8, 16, 32, 64) if part // s < 65_524)
    rsvd, root_ents = 1, 512
    root_sectors = root_ents * 32 // SECTOR
    fatsz = 1
    while True:
        data = part - rsvd - 2 * fatsz - root_sectors
        n = data // spc
        need = ((n + 2) * 2 + SECTOR - 1) // SECTOR
        if need <= fatsz:
            break
        fatsz = need
    if not (4085 <= n <= 65524):
        raise ValueError(f"{size_mb} MB does not make a FAT16 volume (clusters={n})")
    return Geometry(part_lba, part, spc, rsvd, fatsz, root_ents, n)


def _assign_shorts(d: Node) -> None:
    used: set[bytes] = set()
    for c in d.children:
        s = _valid_83(c.name)
        c.short = s if s and s not in used else _short_name(c.name, used)
        used.add(c.short)
        if c.is_dir:
            _assign_shorts(c)


def _layout_dir(d: Node, g: Geometry, alloc) -> None:
    """Allocate clusters for `d`'s children and build d.entries."""
    # directories first need their own sizes: entry count is known now
    for c in d.children:
        if c.is_dir:
            n_entries = 2 + sum(1 + (0 if _valid_83(x.name) == x.short else len(_lfn(x.name, x.short)))
                                for x in c.children)
            c.n_clusters = max(1, -(-n_entries * 32 // g.cluster_bytes))
        else:
            c.n_clusters = -(-c.size // g.cluster_bytes) if c.size else 0
        c.first = alloc(c.n_clusters) if c.n_clusters else 0
    entries = []
    for c in d.children:
        lfn = [] if _valid_83(c.name) == c.short else _lfn(c.name, c.short)
        entries += lfn + [_entry(c.short, ATTR_DIR if c.is_dir else ATTR_ARCHIVE,
                                 c.first, 0 if c.is_dir else c.size)]
    d.entries = entries
    for c in d.children:
        if c.is_dir:
            _layout_dir(c, g, alloc)
            c.entries = [_entry(b".          ", ATTR_DIR, c.first, 0),
                         _entry(b"..         ", ATTR_DIR, d.first, 0)] + c.entries


def build_image(path: Path, files: dict[str, Path], size_mb: int, label: str = "SFM",
                mbr: bool = True) -> Geometry:
    g = geometry(size_mb, mbr)
    root = tree_from_paths(files)
    fat = [0] * (g.n_clusters + 2)
    fat[0], fat[1] = 0xFFF8, 0xFFFF
    nxt = [2]

    def alloc(n: int) -> int:
        first = nxt[0]
        if first + n > g.n_clusters + 2:
            raise ValueError(f"image of {size_mb} MB is full")
        for i in range(first, first + n - 1):
            fat[i] = i + 1
        fat[first + n - 1] = EOC
        nxt[0] += n
        return first

    root.first = 0
    _assign_shorts(root)
    _layout_dir(root, g, alloc)
    if len(root.entries) + 1 > g.root_ents:
        raise ValueError("too many entries in the root directory")

    with open(path, "wb") as f:
        f.truncate(size_mb * 1024 * 1024)
        if mbr:
            f.seek(0)
            f.write(_mbr(g))
        f.seek(g.part_lba * SECTOR)
        f.write(_boot(g, label))
        raw = struct.pack(f"<{len(fat)}H", *fat).ljust(g.fatsz * SECTOR, b"\0")
        for i in range(2):
            f.seek((g.part_lba + g.rsvd + i * g.fatsz) * SECTOR)
            f.write(raw)
        vol = _entry(label.upper()[:11].ljust(11).encode(), ATTR_VOLUME, 0, 0)
        f.seek((g.part_lba + g.root_start) * SECTOR)
        f.write(vol + b"".join(root.entries))

        def write_tree(d: Node):
            for c in d.children:
                if c.is_dir:
                    f.seek(g.cluster_offset(c.first))
                    f.write(b"".join(c.entries).ljust(c.n_clusters * g.cluster_bytes, b"\0"))
                    write_tree(c)
                elif c.size:
                    f.seek(g.cluster_offset(c.first))
                    f.write(c.src.read_bytes())
        write_tree(root)
    return g


def _chs(lba: int) -> bytes:
    spt, heads = 63, 255
    c = lba // (spt * heads)
    if c > 1023:
        return b"\xfe\xff\xff"
    h = (lba // spt) % heads
    s = lba % spt + 1
    return bytes([h, ((c >> 2) & 0xC0) | s, c & 0xFF])


def _mbr(g: Geometry) -> bytes:
    m = bytearray(SECTOR)
    last = g.part_lba + g.part_sectors - 1
    ptype = 0x06 if g.part_sectors >= 65536 else 0x04
    m[446:462] = (bytes([0x00]) + _chs(g.part_lba) + bytes([ptype]) + _chs(last)
                  + struct.pack("<II", g.part_lba, g.part_sectors))
    m[510:512] = b"\x55\xaa"
    return bytes(m)


def _boot(g: Geometry, label: str) -> bytes:
    b = bytearray(SECTOR)
    b[0:3] = b"\xeb\x3c\x90"
    b[3:11] = b"MSDOS5.0"
    small = g.part_sectors if g.part_sectors < 65536 else 0
    struct.pack_into("<HBHBHHBHHHII", b, 11, SECTOR, g.spc, g.rsvd, 2, g.root_ents, small,
                     0xF8, g.fatsz, 63, 255, g.part_lba, 0 if small else g.part_sectors)
    struct.pack_into("<BBBI", b, 36, 0x80, 0, 0x29, 0x5F3D2026)
    b[43:54] = label.upper()[:11].ljust(11).encode()
    b[54:62] = b"FAT16   "
    b[510:512] = b"\x55\xaa"
    return bytes(b)
