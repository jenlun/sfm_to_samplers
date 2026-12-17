"""Akai S5000/S6000 output: a folder per program holding <program>.AKP and its
WAVs, packed into FAT16 hard-disk images with a folder per pack."""
from __future__ import annotations

import re
import shutil
from pathlib import Path

from ..build import PresetOut, load_preset
from .akp import (PLAY_LOOP_IN_REL, PLAY_NO_LOOP, AkpKeygroup, AkpProgram, AkpZone, MIN_KEY,
                  hz_to_cutoff, seconds_to_env, write_akp)
from .fat import build_image

FAT16_MAX_MB = 2047


def _fname(s: str) -> str:
    return re.sub(r'[/\\:*?"<>|]', "_", s).strip()


def preset_to_program(p: PresetOut) -> AkpProgram:
    looped = {s.name: bool(s.loop) for s in p.samples}
    groups: dict[tuple[int, int], list] = {}
    for z in p.zones:
        if z.hikey < MIN_KEY:
            continue
        groups.setdefault((max(MIN_KEY, z.lokey), z.hikey), []).append(z)
    kgs = []
    cutoff = hz_to_cutoff(p.cutoff_hz) if p.cutoff_hz and p.cutoff_hz < 12000 else 100
    for (lo, hi), zs in sorted(groups.items()):
        zs = sorted(zs, key=lambda z: z.lovel)[:4]
        azs = []
        for z in zs:
            semi = int(round(z.tune / 100))
            azs.append(AkpZone(sample=z.sample, lovel=z.lovel, hivel=z.hivel, semi=semi,
                               fine=int(round(z.tune - 100 * semi)),
                               pan=int(round(z.pan * 50)), level=int(round(z.gain_db)),
                               playback=PLAY_LOOP_IN_REL if looped[z.sample] else PLAY_NO_LOOP))
        kgs.append(AkpKeygroup(lokey=lo, hikey=hi, zones=azs,
                               attack=seconds_to_env(p.attack), decay=seconds_to_env(p.decay),
                               sustain=int(round(100 * min(max(p.sustain, 0), 1))),
                               release=seconds_to_env(p.release), cutoff=cutoff))
    return AkpProgram(keygroups=kgs, vel_sens=int(round(100 * min(max(p.vel_track, 0), 1))),
                      bend_up=min(24, p.bend), bend_down=min(24, p.bend))


def write_program(folder: Path, out_root: Path, gen: int = 1) -> Path:
    """Write <out_root>/<Pack>/<Program>/{<Program>.AKP, <sample>.WAV...}."""
    p = load_preset(folder)
    dest = out_root / _fname(p.pack) / _fname(p.akai20)
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    for s in p.samples:
        shutil.copyfile(folder / s.file, dest / f"{s.name}.WAV")
    (dest / f"{p.akai20}.AKP").write_bytes(write_akp(preset_to_program(p), gen))
    return dest


def build_images(out_root: Path, img_dir: Path, label: str = "SFM",
                 max_mb: int = FAT16_MAX_MB) -> list[Path]:
    """Pack the program tree under out_root into FAT16 images, whole packs per image."""
    packs = sorted(d for d in out_root.iterdir() if d.is_dir())
    images: list[dict[str, Path]] = [{}]
    used = [0]
    clus = 32768             # FAT16 clusters at the largest image size
    for pack in packs:
        files = {f"{pack.name}/{f.relative_to(pack).as_posix()}": f
                 for f in sorted(pack.rglob("*")) if f.is_file()}
        n_dirs = 1 + len({f.parent for f in files.values()})
        size = (sum(-(-f.stat().st_size // clus) for f in files.values()) + n_dirs) * clus / 2**20
        if images[-1] and used[-1] + size > max_mb * 0.98:
            images.append({})
            used.append(0)
        images[-1].update(files)
        used[-1] += size
    img_dir.mkdir(parents=True, exist_ok=True)
    out = []
    for i, files in enumerate(images, 1):
        mb = min(max_mb, max(64, int(used[i - 1] * 1.02) + 16))
        path = img_dir / f"HD{i}_{label}.hda"
        build_image(path, files, mb, label=f"{label}{i}")
        out.append(path)
    return out
