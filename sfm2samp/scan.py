"""Find the instrument presets of the allowlisted SFM packs."""
from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from .ableton import WavIndex, parse_ableton
from .files import parse_folder
from .model import Instrument
from .sfz import parse_sfz

DEFAULT_LIBRARY = Path("/Volumes/Media/Sounds/Samples/Samples From Mars")
MIN_ROOTS = 4          # fewer distinct roots than this must also span an octave to count
MIN_SPAN = 12


@dataclass
class PackInfo:
    folder: str
    abbrev: str
    exclude: list[re.Pattern]
    files: str | None = None      # folder whose sub-folders are instruments (no presets)

    @property
    def title(self) -> str:
        """'Junos From Mars' -> 'Junos'."""
        t = re.sub(r"\s*-\s*Samples From Mars$", "", self.folder)
        return re.sub(r"\s+From Mars$", "", t).strip()


def load_packs(config: Path | None = None) -> dict[str, PackInfo]:
    raw = (config.read_text() if config else
           resources.files("sfm2samp").joinpath("packs.toml").read_text())
    cfg = tomllib.loads(raw)
    default_ex = cfg.get("defaults", {}).get("exclude", [])
    out = {}
    for folder, p in cfg["packs"].items():
        ex = [re.compile(x, re.I) for x in default_ex + p.get("exclude", [])]
        out[folder] = PackInfo(folder=folder, abbrev=p.get("abbrev", folder[:4]), exclude=ex,
                               files=p.get("files"))
    return out


def _preset_name(stem: str, pack: PackInfo) -> str:
    """'Halen Strings - OB From Mars' -> 'Halen Strings'."""
    s = re.sub(r"\s+-\s+.*From Mars.*$", "", stem)
    return s.strip() or stem


def _category(f: Path, presets_root: Path) -> str:
    rel = f.relative_to(presets_root).parent.parts
    # drop format/pack/'Presets' scaffolding folders
    keep = [p for p in rel if not re.search(r"from mars|^presets$|^sfz$|ableton|project", p, re.I)]
    return "/".join(keep)


def _preset_files(pack_dir: Path, exts: tuple[str, ...]) -> list[Path]:
    return sorted(p for p in pack_dir.rglob("*")
                  if p.suffix.lower() in exts and "Mars Racks" not in p.parts
                  and not p.name.startswith("._"))


def scan_pack(library: Path, pack: PackInfo) -> tuple[list[Instrument], list[str]]:
    """Return (instruments, skipped-reasons)."""
    pack_dir = library / pack.folder
    skipped: list[str] = []
    chosen: dict[str, tuple[Path, str, str]] = {}   # name.lower() -> (file, kind, category)
    for kind, exts in (("sfz", (".sfz",)), ("ableton", (".adg", ".adv"))):
        for f in _preset_files(pack_dir, exts):
            name = _preset_name(f.stem, pack)
            cat = _category(f, pack_dir)
            if any(rx.search(f"{cat}/{name}") for rx in pack.exclude):
                skipped.append(f"excluded: {cat}/{name}")
                continue
            chosen.setdefault(name.lower(), (f, kind, cat))

    index: WavIndex | None = None
    instruments = []
    if pack.files:
        for d in sorted(p for p in (pack_dir / pack.files).iterdir() if p.is_dir()):
            instruments.append(parse_folder(d, pack.title, "", d.name))
    for f, kind, cat in chosen.values():
        name = _preset_name(f.stem, pack)
        try:
            if kind == "sfz":
                inst = parse_sfz(f, pack.title, cat, name)
            else:
                index = index or WavIndex(pack_dir)
                inst = parse_ableton(f, pack.title, cat, name, index)
        except Exception as e:  # noqa: BLE001 - report and continue with the rest
            skipped.append(f"error: {cat}/{name}: {e}")
            continue
        inst.regions = [r for r in inst.regions if r.path.exists()]
        instruments.append(inst)
    kept = []
    for inst in instruments:
        roots = {r.root for r in inst.regions}
        span = (max(r.hikey for r in inst.regions) - min(r.lokey for r in inst.regions)
                if inst.regions else 0)
        if len(roots) < MIN_ROOTS and span < MIN_SPAN:
            skipped.append(f"not an instrument ({len(roots)} roots, {span} keys): "
                           f"{inst.category}/{inst.name}")
            continue
        kept.append(inst)
    instruments = kept
    instruments.sort(key=lambda i: (i.category.lower(), i.name.lower()))
    return instruments, skipped
