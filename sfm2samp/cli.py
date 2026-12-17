"""sfm2samp: Samples From Mars melodic packs -> E-mu EOS banks and Akai S5000/S6000 programs."""
from __future__ import annotations

import argparse
import csv
import os
import shutil
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

from .scan import DEFAULT_LIBRARY, PackInfo, load_packs, scan_pack
from .shorten import Caps


def _select(packs: dict[str, PackInfo], wanted: list[str] | None) -> list[PackInfo]:
    if not wanted:
        return list(packs.values())
    out = []
    for w in wanted:
        hits = [p for f, p in packs.items() if w.lower() in f.lower() or w.lower() == p.abbrev.lower()]
        if not hits:
            sys.exit(f"no pack matches {w!r}")
        out += [h for h in hits if h not in out]
    return out


# ── scan ────────────────────────────────────────────────────────────────────

def cmd_scan(a) -> None:
    packs = _select(load_packs(a.packs_config), a.pack)
    total = 0
    for p in packs:
        insts, skipped = scan_pack(a.library, p)
        total += len(insts)
        mb = sum(r.path.stat().st_size for i in insts for r in i.regions) / 2**20
        print(f"{p.title:22} {len(insts):4} presets  {mb:8.0f} MB source")
        if a.verbose:
            for i in insts:
                print(f"    [{i.kind:7}] {i.category}/{i.name}  ({len(i.regions)} regions)")
            for s in skipped:
                print(f"    skip: {s}")
    print(f"{'total':22} {total:4} presets")


# ── build ───────────────────────────────────────────────────────────────────

def _build_pack(library: str, pack: PackInfo, out: str, st, preset_filter: list[str] | None):
    from .build import build_instrument
    insts, skipped = scan_pack(Path(library), pack)
    if preset_filter:
        insts = [i for i in insts if any(f.lower() in i.name.lower() for f in preset_filter)]
    names: set[str] = set()
    programs: set[str] = set()
    rows, errors = [], []
    for inst in insts:
        try:
            p = build_instrument(inst, pack.abbrev, Path(out) / "build", st, names, programs)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{pack.title}/{inst.category}/{inst.name}: {type(e).__name__}: {e}")
            continue
        hows: dict[str, int] = {}
        for s in p.samples:
            hows[s.how] = hows.get(s.how, 0) + 1
        rows.append({
            "pack": p.pack, "category": p.category, "preset": p.name, "source": p.kind,
            "emu_name": p.short16, "akai_name": p.akai20,
            "src_mb": round(p.src_bytes / 2**20, 1), "mb": round(p.bytes / 2**20, 2),
            "spacing": p.spacing, "layers": p.layers, "samples": len(p.samples),
            "caps": f"{p.caps[0]:g}/{p.caps[1]:g}",
            "stereo": sum(1 for s in p.samples if s.channels == 2),
            "source_loops": hows.get("source-loop", 0), "auto_loops": hows.get("auto-loop", 0),
            "cut": hows.get("cut", 0), "whole": hows.get("whole", 0),
            "pitch_fix": p.pitch_fix})
    return pack.title, rows, errors


def cmd_build(a) -> None:
    from .build import Settings
    packs = _select(load_packs(a.packs_config), a.pack)
    st = Settings(max_mb=a.max_mb, spacing=a.spacing, max_layers=a.layers,
                  caps=Caps(a.loop_seconds, a.decay_seconds), fix_octaves=not a.no_octave_fix)
    out = Path(a.out)
    (out / "build").mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    all_rows, all_err = [], []
    jobs = max(1, a.jobs)
    with ProcessPoolExecutor(max_workers=jobs) as ex:
        futs = [ex.submit(_build_pack, str(a.library), p, str(out), st, a.preset) for p in packs]
        for f in as_completed(futs):
            title, rows, errs = f.result()
            all_rows += rows
            all_err += errs
            mb = sum(r["mb"] for r in rows)
            print(f"  {title:22} {len(rows):4} presets  {mb:8.1f} MB   ({time.time() - t0:5.0f}s)",
                  flush=True)
            for e in errs:
                print(f"    ERROR {e}")
    _write_report(out, all_rows)
    print(f"built {len(all_rows)} presets, {sum(r['mb'] for r in all_rows):.0f} MB, "
          f"{len(all_err)} errors -> {out / 'build'}; report: {out / 'report.csv'}")


def _write_report(out: Path, rows: list[dict]) -> None:
    path = out / "report.csv"
    old = []
    if path.exists():
        keys = {(r["pack"], r["category"], r["preset"]) for r in rows}
        with open(path) as f:
            old = [r for r in csv.DictReader(f) if (r["pack"], r["category"], r["preset"]) not in keys]
    rows = sorted(old + rows, key=lambda r: (r["pack"], r["category"], r["preset"]))
    if rows:
        with open(path, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)


def _preset_dirs(out: Path, packs: list[PackInfo] | None) -> dict[str, list[Path]]:
    titles = {p.title for p in packs} if packs else None
    res: dict[str, list[Path]] = {}
    for d in sorted((out / "build").glob("*/*")):
        if (d / "preset.json").exists() and (titles is None or d.parent.name in titles):
            res.setdefault(d.parent.name, []).append(d)
    return res


# ── E-mu ────────────────────────────────────────────────────────────────────

def cmd_emu(a) -> None:
    from . import emu
    out = Path(a.out)
    packs = _select(load_packs(a.packs_config), a.pack) if a.pack else None
    banks: dict[str, list[Path]] = {}
    for pack, dirs in _preset_dirs(out, packs).items():
        dest = out / "emu" / pack
        if dest.exists():
            shutil.rmtree(dest)
        for d in dirs:
            banks.setdefault(pack, []).append(emu.write_bank(d, dest))
        print(f"  {pack:22} {len(banks[pack]):4} banks")
    if a.no_image:
        return
    if a.fs == "fat":
        dest = out / "images" / "emu-fat"
        dest.mkdir(parents=True, exist_ok=True)
        img = emu.build_fat_image(banks, dest / f"HD1_{a.label}.hda", a.label)
        print(f"image {img}  ({img.stat().st_size >> 20} MB, FAT)")
        return
    if a.image_mb > emu.EMUFS_VERIFIED_MB:
        print(f"note: EMU-fs disks above {emu.EMUFS_VERIFIED_MB} MB are not verified on hardware")
    imgs = emu.build_images(banks, out / "images" / "emu", a.label, a.image_mb)
    for i in imgs:
        print(f"image {i}  ({i.stat().st_size >> 20} MB)")


# ── Akai ────────────────────────────────────────────────────────────────────

def cmd_akai(a) -> None:
    from .akai.program import build_images, write_program
    out = Path(a.out)
    packs = _select(load_packs(a.packs_config), a.pack) if a.pack else None
    root = out / "akai"
    for pack, dirs in _preset_dirs(out, packs).items():
        if (root / pack).exists():
            shutil.rmtree(root / pack)
        for d in dirs:
            write_program(d, root, a.gen)
        print(f"  {pack:22} {len(dirs):4} programs")
    if a.no_image:
        return
    imgs = build_images(root, out / "images" / "akai", a.label, a.image_mb)
    for i in imgs:
        print(f"image {i}  ({i.stat().st_size >> 20} MB)")


# ── catalogue ───────────────────────────────────────────────────────────────

def cmd_sheet(a) -> None:
    from .sheet import write_sheet
    out = Path(a.out)
    dest = Path(a.pdf) if a.pdf else out / "SFM programs.pdf"
    write_sheet(out, a.library, load_packs(a.packs_config), dest)
    print(f"sheet {dest}")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="sfm2samp", description=__doc__)
    ap.add_argument("--library", type=Path, default=DEFAULT_LIBRARY,
                    help="folder holding the SFM packs (default: %(default)s)")
    ap.add_argument("--out", default="out", help="output folder (default: %(default)s)")
    ap.add_argument("--packs-config", type=Path, default=None,
                    help="alternative packs.toml (default: the built-in allowlist)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("scan", help="list the instrument presets found")
    s.add_argument("--pack", action="append", help="pack name or abbreviation (repeatable)")
    s.add_argument("-v", "--verbose", action="store_true")
    s.set_defaults(fn=cmd_scan)

    b = sub.add_parser("build", help="reduce presets into <out>/build (format-neutral)")
    b.add_argument("--pack", action="append")
    b.add_argument("--preset", action="append", help="only presets whose name contains this")
    b.add_argument("--max-mb", type=float, default=10.0, help="size cap per preset (default 10)")
    b.add_argument("--spacing", type=int, default=3, help="semitones between roots (default 3)")
    b.add_argument("--layers", type=int, default=2, help="max velocity layers (default 2)")
    b.add_argument("--loop-seconds", type=float, default=3.0, help="length cap for looped samples")
    b.add_argument("--decay-seconds", type=float, default=4.0, help="length cap for unlooped samples")
    b.add_argument("--no-octave-fix", action="store_true",
                   help="keep the pack's roots even where samples sound octaves off")
    b.add_argument("-j", "--jobs", type=int, default=os.cpu_count() or 4)
    b.set_defaults(fn=cmd_build)

    e = sub.add_parser("emu", help="write E4B banks and .hda images (EMU-fs or FAT)")
    e.add_argument("--pack", action="append")
    e.add_argument("--fs", choices=("emu", "fat"), default="emu",
                   help="emu: EMU-fs disks, any EOS (default); fat: one FAT disk, EOS 4.7+")
    e.add_argument("--image-mb", type=int, default=4096,
                   help="EMU-fs disk size cap (default 4096, the largest verified)")
    e.add_argument("--label", default="SFM")
    e.add_argument("--no-image", action="store_true")
    e.set_defaults(fn=cmd_emu)

    k = sub.add_parser("akai", help="write AKP programs and FAT16 .hda images")
    k.add_argument("--pack", action="append")
    k.add_argument("--gen", type=int, choices=(1, 2, 3), default=1,
                   help="AKP chunk generation (default 1, oldest S5000/S6000 OS layout)")
    k.add_argument("--image-mb", type=int, default=2047)
    k.add_argument("--label", default="SFM")
    k.add_argument("--no-image", action="store_true")
    k.set_defaults(fn=cmd_akai)

    c = sub.add_parser("sheet", help="PDF catalogue of the programs with pack artwork")
    c.add_argument("--pdf", help="output file (default: <out>/SFM programs.pdf)")
    c.set_defaults(fn=cmd_sheet)

    a = ap.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
