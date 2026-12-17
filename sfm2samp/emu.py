"""E-mu EOS output: one .E4B bank per preset, EMU-fs hard-disk images with a
folder per pack. Bank and image writing is mpc2emu's."""
from __future__ import annotations

import contextlib
import io
import math
import re
from pathlib import Path

from .build import PresetOut, load_preset
from .mpc2emu_path import install
from .notes import midi_to_name
from .wav import read_wav

install()
from models.common import (Bank, Envelope, LoopType, Preset, SampleData,  # noqa: E402
                           VoiceLayer, ZoneMapping, e4xt_max_transpose_semitones)
from writers.e4b_writer import write_e4b  # noqa: E402

LP_BELOW_HZ = 12000.0      # SFZ cutoffs above this are left as "filter off"


def _quiet(fn, *a, **kw):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        return fn(*a, **kw), buf.getvalue()


def emu_name(s: str) -> str:
    return re.sub(r"[^ -~]", "_", s)[:16]


def vel_swing_db(vel_track: float) -> float:
    """SFZ-style amp_veltrack (0..1) as the dB difference between the hardest
    and the softest note."""
    vt = min(max(vel_track, 0.0), 1.0)
    return -20 * math.log10(max(1.0 - vt * (1 - (1 / 127) ** 2), 10 ** (-40 / 20)))


def preset_to_bank(folder: Path, p: PresetOut) -> Bank:
    samples, names = [], {}
    for s in p.samples:
        pcm, rate, root, loop = read_wav(folder / s.file)
        # mpc2emu appends "_<note><octave>" to the name it writes, keeping the
        # first 16-len(suffix) characters; the zone lookup uses the full name,
        # so the full name carries the root to stay unique.
        layer = s.name[-1] if s.name[-1] in "SL" and p.layers > 1 else ""
        keep = 16 - len(f"_{midi_to_name(s.root)}")
        base = emu_name(re.sub(r"\s\S+$", "", s.name))[: keep - len(layer)] + layer
        name = f"{base:<{keep}}#{s.root}"
        names[s.name] = name
        samples.append(SampleData(
            name=name, data=pcm.astype("<i2").tobytes(), sample_rate=rate,
            channels=pcm.shape[1], bit_depth=16,
            loop_type=LoopType.FORWARD if loop else LoopType.NO_LOOP,
            loop_start=loop[0] if loop else 0,
            loop_end=loop[1] - 1 if loop else 0,     # mpc2emu: inclusive last loop frame
            root_note=root))

    rates = {s.name: s.rate for s in p.samples}
    layers: dict[tuple[int, int], list] = {}
    for z in p.zones:
        coarse = int(math.trunc(z.tune / 100))
        # above the playback-rate ceiling the E4 voice runs off its sample:
        # leave those keys silent rather than playing garbage
        top = z.root - z.tune / 100 + e4xt_max_transpose_semitones(rates[z.sample])
        hi = min(z.hikey, int(math.ceil(top)) - 1)
        if hi < z.lokey:
            continue
        layers.setdefault((z.lovel, z.hivel), []).append(ZoneMapping(
            sample_name=names[z.sample], lo_key=z.lokey, hi_key=hi,
            lo_vel=z.lovel, hi_vel=z.hivel, root_key=z.root,
            coarse_tune=coarse, fine_tune=int(round(z.tune - 100 * coarse)),
            volume=z.gain_db, pan=max(-1.0, min(1.0, z.pan))))

    voices = []
    for (_lo, _hi), zones in sorted(layers.items()):
        v = VoiceLayer(zones=zones,
                       amp_env=Envelope(attack=max(p.attack, 0.001), decay=p.decay,
                                        sustain=p.sustain, release=max(p.release, 0.01)))
        v.velocity_to_volume_db = vel_swing_db(p.vel_track)
        v.velocity_to_volume_pivot = 127
        if p.cutoff_hz and p.cutoff_hz < LP_BELOW_HZ:
            v.filter_type, v.filter_cutoff = 2, float(p.cutoff_hz)
        voices.append(v)
    preset = Preset(name=emu_name(p.short16), voices=voices)
    return Bank(name=emu_name(p.short16), presets=[preset], samples=samples)


def write_bank(folder: Path, out_dir: Path) -> Path:
    p = load_preset(folder)
    bank = preset_to_bank(folder, p)
    out_dir.mkdir(parents=True, exist_ok=True)
    dest = out_dir / f"{re.sub(r'[^A-Za-z0-9 _#-]', '_', p.short16).strip()}.E4B"
    _, log = _quiet(write_e4b, bank, str(dest))
    warn = [l for l in log.splitlines() if "WARN" in l.upper() or "⚠" in l]
    if warn:
        (out_dir / (dest.stem + ".log")).write_text("\n".join(warn))
    return dest


EMUFS_VERIFIED_MB = 4096     # largest EMU-fs disk mpc2emu has checked on hardware


def emufs_cluster_mb(disk_mb: int) -> float:
    """Cluster size EOS uses on an EMU-fs disk of this size (mpc2emu's rule)."""
    blocks = disk_mb * 2048
    cse = 4
    while (blocks - 182) // (1 << (15 + cse - 9)) > 1023:
        cse += 1
    return (1 << (15 + cse)) / 2**20


def fat_name(s: str) -> str:
    return re.sub(r'[\\/:*?"<>|]', "_", s).strip()


def build_fat_image(pack_banks: dict[str, list[Path]], path: Path, label: str) -> Path:
    """One FAT disk in EOS 4.7's own layout (FAT16 up to 1 GB, FAT32 above):
    a B.NNN-<Pack> folder per pack holding B.NNN-<bank>.E4B files."""
    from writers.fat16 import format_new as fat16
    from writers.fat32 import format_new as fat32
    clus = 32 * 1024
    need = sum(-(-f.stat().st_size // clus) * clus for bs in pack_banks.values() for f in bs)
    need += (len(pack_banks) + 64) * clus
    size_mb = max(512, -(-int(need * 1.03 / 2**20) // 128) * 128)
    if path.exists():
        path.unlink()
    fs = (fat32 if size_mb > 1024 else fat16)(str(path), size_mb, label)
    try:
        for i, (pack, banks) in enumerate(pack_banks.items()):
            folder = fs.makedir(f"B.{i:03d}-{fat_name(pack)}")
            for j, b in enumerate(banks):
                fs.add_file(str(b), f"B.{j:03d}-{fat_name(b.stem)}.E4B", folder)
    finally:
        fs.close()
    if size_mb > 1024:
        _fix_fsinfo(path)
    return path


def _fix_fsinfo(path: Path) -> None:
    """mpc2emu's FAT32 writer leaves the FSInfo free-cluster count at its
    freshly formatted value; recount it from the FAT (primary and backup)."""
    import array
    import struct
    with open(path, "r+b") as f:
        f.seek(0x1BE + 8)
        part = struct.unpack("<I", f.read(4))[0] * 512
        f.seek(part)
        bs = f.read(512)
        spc, rsvd, nfats = bs[13], *struct.unpack_from("<HB", bs, 14)
        tot, fatsz = struct.unpack_from("<I", bs, 32)[0], struct.unpack_from("<I", bs, 36)[0]
        info = struct.unpack_from("<H", bs, 48)[0]
        n = (tot - rsvd - nfats * fatsz) // spc
        f.seek(part + rsvd * 512)
        fat = array.array("I", f.read((n + 2) * 4))
        free = [i for i in range(2, n + 2) if fat[i] & 0x0FFFFFFF == 0]
        rec = struct.pack("<II", len(free), free[0] if free else 0xFFFFFFFF)
        for sec in (info, info + 6):
            f.seek(part + sec * 512)
            blk = f.read(512)
            if blk[:4] == b"RRaA" and blk[484:488] == b"rrAa":
                f.seek(part + sec * 512 + 488)
                f.write(rec)


def build_images(pack_banks: dict[str, list[Path]], out_dir: Path, label: str,
                 max_mb: int = 2048) -> list[Path]:
    """Bin-pack packs into EMU-fs images of at most `max_mb`, one folder per pack
    (packs with more than 100 banks are split across folders)."""
    from writers.hda_builder import auto_hda_size_mb
    from writers.iso_builder import build_emu_hdd, emu_hdd_append

    folders: list[tuple[str, list[Path]]] = []
    for pack, banks in pack_banks.items():
        chunks = [banks[i:i + 100] for i in range(0, len(banks), 100)]
        for n, c in enumerate(chunks, 1):
            name = pack if len(chunks) == 1 else f"{pack[:13]} {n}"
            folders.append((name[:16], c))

    # EMU-fs caps a disk at 1023 clusters, so the cluster grows with the disk
    # (1 MB at 1 GB, 4 MB at 4 GB): count every bank rounded up to whole clusters.
    clus = emufs_cluster_mb(max_mb)

    def mb(files):
        return sum(math.ceil(f.stat().st_size / 2**20 / clus) * clus for f in files)

    images: list[list[tuple[str, list[Path]]]] = [[]]
    for f in folders:
        if images[-1] and mb([b for _, bs in images[-1] for b in bs]) + mb(f[1]) > max_mb * 0.95:
            images.append([])
        images[-1].append(f)

    out = []
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob(f"HD*_{label}.hda"):
        old.unlink()
    for i, img in enumerate(images, 1):
        files = [b for _, bs in img for b in bs]
        size = max(256, auto_hda_size_mb([str(f) for f in files], fs="emu"))
        size = min(size, max_mb) if size <= max_mb else size
        path = out_dir / f"HD{i}_{label}.hda"
        if path.exists():
            path.unlink()
        _quiet(build_emu_hdd, [], str(path), f"{label}{i}"[:16], size)
        for name, banks in img:
            _quiet(emu_hdd_append, str(path), [str(b) for b in banks], folder=name,
                   on_duplicate="rename")
        out.append(path)
    return out
