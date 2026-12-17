"""A printable PDF catalogue: every program grouped by pack, with the pack's
artwork, and where to find it on the E-mu and Akai disk images."""
from __future__ import annotations

import base64
import colorsys
import html
import io
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from .build import load_preset
from .scan import PackInfo

CHROME_CANDIDATES = [
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "google-chrome", "chromium", "chromium-browser",
]


@dataclass
class Row:
    category: str
    name: str
    emu: str
    akai: str
    mb: float
    spacing: int
    layers: int
    slot: int | None = None


@dataclass
class Pack:
    title: str
    folder: str
    abbrev: str
    rows: list[Row] = field(default_factory=list)
    emu: list[tuple[str, str]] = field(default_factory=list)    # (image, folder)
    emu_fat: str | None = None      # folder on the E-mu FAT disk
    akai: list[tuple[str, str]] = field(default_factory=list)
    art: str | None = None          # data: URI
    color: tuple[int, int, int] = (60, 60, 70)


# ── locations on the disk images ────────────────────────────────────────────

def emu_locations(img_dir: Path) -> dict[str, list[tuple[str, str, int]]]:
    """bank name -> [(image stem, folder, slot)] as written on the EMU-fs images."""
    vin = Path(__file__).resolve().parents[2] / "vinsamlib"
    import sys
    if vin.is_dir() and str(vin) not in sys.path:
        sys.path.insert(0, str(vin))
    try:
        from vinsamlib.vfs.emu3 import Emu3Volume
    except ImportError:
        return {}
    out: dict[str, list] = {}
    for img in sorted(img_dir.glob("*.hda")):
        v = Emu3Volume(str(img))
        for f in v.list():
            for e in v.list(f):
                out.setdefault(e.name, []).append((img.stem, f.name, e.ref.get("slot", 0)))
    return out


def akai_locations(img_dir: Path) -> dict[str, tuple[str, str]]:
    """'<pack>/<program>' -> (image stem, pack folder) from the FAT images."""
    from .akai.fatread import list_tree
    out = {}
    for img in sorted(img_dir.glob("*.hda")):
        for rel in list_tree(img):
            parts = rel.split("/")
            if len(parts) == 3 and parts[2].upper().endswith(".AKP"):
                out[f"{parts[0]}/{parts[1]}"] = (img.stem, parts[0])
    return out


# ── artwork ─────────────────────────────────────────────────────────────────

def find_art(pack_dir: Path) -> Path | None:
    imgs = [p for p in (pack_dir / "Docs").glob("*") if p.suffix.lower() in (".jpg", ".jpeg", ".png")]
    if not imgs:
        imgs = [p for p in pack_dir.rglob("*") if p.suffix.lower() in (".jpg", ".jpeg", ".png")
                and re.search(r"art", p.name, re.I)]
    imgs.sort(key=lambda p: (not re.search(r"art", p.name, re.I), len(p.name)))
    return imgs[0] if imgs else None


def accent(im) -> tuple[int, int, int]:
    """A saturated, fairly dark colour from the artwork, for the pack header."""
    small = im.convert("RGB").resize((64, 64))
    pal = small.quantize(colors=8, method=1)
    colors = pal.getpalette()[:24]
    counts = sorted(pal.getcolors(), reverse=True)
    best, score = (60, 60, 70), -1.0
    for n, i in counts:
        r, g, b = colors[3 * i: 3 * i + 3]
        h, l, s = colorsys.rgb_to_hls(r / 255, g / 255, b / 255)
        if not 0.15 < l < 0.85:
            continue
        sc = n ** 0.5 * (0.05 + s) ** 2
        if sc > score:
            best, score = (r, g, b), sc
    h, l, s = colorsys.rgb_to_hls(*(c / 255 for c in best))
    r, g, b = colorsys.hls_to_rgb(h, min(l, 0.34), min(1.0, s * 1.1))
    return int(r * 255), int(g * 255), int(b * 255)


def load_art(path: Path | None, px: int = 640) -> tuple[str | None, tuple[int, int, int]]:
    if path is None:
        return None, (60, 60, 70)
    from PIL import Image
    im = Image.open(path)
    im.thumbnail((px, px))
    col = accent(im)
    buf = io.BytesIO()
    im.convert("RGB").save(buf, "JPEG", quality=82, optimize=True)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode(), col


# ── collect ─────────────────────────────────────────────────────────────────

def collect(out: Path, library: Path, packs: dict[str, PackInfo]) -> list[Pack]:
    from .akai.program import _fname
    from .emu import emu_name
    emu_loc = emu_locations(out / "images" / "emu")
    akai_loc = akai_locations(out / "images" / "akai")
    by_title = {p.title: p for p in packs.values()}
    fat_img = out / "images" / "emu-fat"
    has_fat = any(fat_img.glob("*.hda")) if fat_img.is_dir() else False
    emu_packs = sorted(d.name for d in (out / "emu").iterdir() if d.is_dir()) if (out / "emu").is_dir() else []
    res = []
    for pdir in sorted(d for d in (out / "build").iterdir() if d.is_dir()):
        info = by_title.get(pdir.name)
        pk = Pack(title=pdir.name,
                  folder=re.sub(r"\s+-\s+Samples From Mars$", "", info.folder if info else pdir.name),
                  abbrev=info.abbrev if info else "")
        emu_seen, akai_seen = set(), set()
        for d in sorted(pdir.iterdir()):
            if not (d / "preset.json").exists():
                continue
            p = load_preset(d)
            row = Row(category=re.sub(r"^\d+\.\s*", "", p.category or ""), name=p.name, emu=emu_name(p.short16),
                      akai=p.akai20, mb=p.bytes / 2**20, spacing=p.spacing, layers=p.layers)
            for img, folder, slot in emu_loc.get(row.emu, []):
                if folder.startswith(pk.title[:13]):
                    row.slot = slot
                    emu_seen.add((img, folder))
            loc = akai_loc.get(f"{_fname(p.pack)}/{_fname(p.akai20)}")
            if loc:
                akai_seen.add(loc)
            pk.rows.append(row)
        pk.rows.sort(key=lambda r: (r.slot if r.slot is not None else 999, r.category, r.name))
        pk.emu, pk.akai = sorted(emu_seen), sorted(akai_seen)
        if has_fat and pk.title in emu_packs:
            from .emu import fat_name
            pk.emu_fat = f"B.{emu_packs.index(pk.title):03d}-{fat_name(pk.title)}"
        pk.art, pk.color = load_art(find_art(library / (info.folder if info else pk.folder)))
        res.append(pk)
    return res


# ── render ──────────────────────────────────────────────────────────────────

CSS = """
@page { size: A4; margin: 12mm 12mm 12mm 12mm; }
* { box-sizing: border-box; }
html { -webkit-print-color-adjust: exact; print-color-adjust: exact; }
body { margin: 0; font: 8.2pt/1.35 "Helvetica Neue", Helvetica, Arial, sans-serif; color: #1c1c1f; }
.mono { font-family: "SF Mono", Menlo, Monaco, monospace; font-size: 7.6pt; }
.page { page-break-after: always; break-after: page; }
.page:last-child { page-break-after: auto; }

/* cover */
.cover h1 { font-size: 24pt; letter-spacing: -0.5pt; margin: 2mm 0 0; font-weight: 800; }
.cover .sub { color: #666; font-size: 10pt; margin: 1mm 0 5mm; }
.stats { display: flex; gap: 8mm; margin: 0 0 5mm; }
.stats div { font-size: 7.5pt; color: #666; text-transform: uppercase; letter-spacing: .6pt; }
.stats b { display: block; font-size: 16pt; color: #1c1c1f; letter-spacing: 0; text-transform: none; }
.grid { display: grid; grid-template-columns: repeat(6, 1fr); gap: 2.4mm; }
.tile { border-radius: 2mm; overflow: hidden; background: #f2f2f4; break-inside: avoid; }
.tile .img { aspect-ratio: 1; background-size: cover; background-position: center; display: flex;
             align-items: center; justify-content: center; color: #fff; font-weight: 800; font-size: 15pt; }
.tile .cap { padding: 1.4mm 1.8mm 1.6mm; }
.tile .cap b { display: block; font-size: 8pt; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.tile .cap span { color: #666; font-size: 6.2pt; display: block; }

/* disk map */
.disks { display: grid; grid-template-columns: 1fr 1fr; gap: 6mm; margin-top: 4mm; }
.disks h2, .help h2 { font-size: 11pt; margin: 0 0 2mm; }
.disk { margin-bottom: 2.5mm; break-inside: avoid; }
.disk .hd { font-weight: 700; font-size: 8.5pt; }
.disk .hd span { color: #888; font-weight: 400; }
.chips { display: flex; flex-wrap: wrap; gap: 1mm; margin-top: .8mm; }
.chip { padding: .3mm 1.6mm; border-radius: 1mm; color: #fff; font-size: 7pt; white-space: nowrap; }
.help { margin-top: 5mm; color: #444; font-size: 7.8pt; columns: 2; column-gap: 6mm; }
.help p { margin: 0 0 1.5mm; }

/* pack pages */
.head { display: flex; gap: 5mm; color: #fff; border-radius: 2.5mm; overflow: hidden; margin-bottom: 3mm; }
.head .art { width: 31mm; height: 31mm; flex: none; background-size: cover; background-position: center;
             display: flex; align-items: center; justify-content: center; font-weight: 800; font-size: 20pt; }
.head .txt { padding: 3mm 4mm 2.5mm 0; display: flex; flex-direction: column; flex: 1; }
.head h1 { font-size: 19pt; margin: 0; letter-spacing: -0.3pt; font-weight: 800; }
.head .meta { opacity: .85; font-size: 8pt; margin-top: .5mm; }
.head .where { margin-top: auto; display: flex; gap: 6mm; }
.head .where div { font-size: 6.8pt; text-transform: uppercase; letter-spacing: .6pt; opacity: .8; }
.head .where b { display: block; font-size: 9.5pt; text-transform: none; letter-spacing: 0; opacity: 1;
                 font-family: "SF Mono", Menlo, monospace; }
table { width: 100%; border-collapse: collapse; }
th { text-align: left; font-size: 6.6pt; text-transform: uppercase; letter-spacing: .5pt; color: #777;
     font-weight: 600; padding: 0 1.5mm 1mm; border-bottom: .6pt solid #bbb; }
td { padding: .42mm 1.5mm; border-bottom: .3pt solid #e4e4e8; vertical-align: baseline; }
tr { break-inside: avoid; }
td.n { text-align: right; color: #888; width: 7mm; }
td.num { text-align: right; width: 12mm; }
td.cat { color: #777; width: 30mm; }
td.name { font-weight: 600; }
tr.cat-first td { border-top: .6pt solid #c8c8cf; }
.tag { font-size: 6.4pt; color: #777; }
.foot { margin-top: 2mm; font-size: 6.6pt; color: #999; }
"""


def _rgb(c: tuple[int, int, int]) -> str:
    return "rgb({},{},{})".format(*c)


def _art_div(cls: str, pk: Pack) -> str:
    if pk.art:
        return f'<div class="{cls}" style="background-image:url({pk.art})"></div>'
    return f'<div class="{cls}" style="background:{_rgb(pk.color)}">{html.escape(pk.abbrev)}</div>'


def _loc(locs: list[tuple[str, str]]) -> str:
    if not locs:
        return "—"
    return " + ".join(f"{img.split('_')[0]} › {folder}" for img, folder in locs)


def render(packs: list[Pack]) -> str:
    e = html.escape
    total = sum(len(p.rows) for p in packs)
    mb = sum(r.mb for p in packs for r in p.rows)
    # cover
    tiles = []
    for pk in packs:
        tiles.append(f'<div class="tile">{_art_div("img", pk)}<div class="cap"><b>{e(pk.folder)}</b>'
                     f'<span>{len(pk.rows)} programs</span><span>E-mu {e(_short(pk.emu))} · Akai {e(_short(pk.akai))}'
                     f'</span></div></div>')

    def diskmap(kind: str, attr: str) -> str:
        disks: dict[str, list[Pack]] = {}
        for pk in packs:
            for img, _ in getattr(pk, attr):
                disks.setdefault(img, []).append(pk)
        parts = [f"<div><h2>{kind}</h2>"]
        for img in sorted(disks, key=lambda s: int(re.sub(r"\D", "", s.split("_")[0]) or 0)):
            ps = disks[img]
            n = sum(len(p.rows) for p in ps)
            chips = "".join(f'<span class="chip" style="background:{_rgb(p.color)}">{e(p.title)}</span>'
                            for p in ps)
            parts.append(f'<div class="disk"><div class="hd">{e(img)}.hda <span>· {len(ps)} packs · '
                         f'{n} programs</span></div><div class="chips">{chips}</div></div>')
        return "".join(parts) + "</div>"

    cover = f"""
<section class="page cover">
  <h1>Samples From Mars on hardware</h1>
  <div class="sub">Melodic packs reduced for the E-mu E6400 Ultra and the Akai S6000 · generated {date.today():%Y-%m-%d}</div>
  <div class="stats"><div><b>{len(packs)}</b>packs</div><div><b>{total}</b>programs</div>
    <div><b>{mb / 1024:.1f} GB</b>in total</div><div><b>≤ 10 MB</b>per program</div></div>
  <div class="grid">{''.join(tiles)}</div>
</section>
<section class="page">
  <div class="disks">{diskmap("E-mu E6400 Ultra · EMU-fs disks", "emu")}{diskmap("Akai S6000 · FAT16 disks", "akai")}</div>
  <div class="help">
    <h2>Reading the pages</h2>
    <p><b>#</b> is the bank number inside the pack's folder on the E-mu disk. Each bank holds one preset.
       The E-mu FAT disk (EOS 4.7+) holds the same banks with the same numbers, as
       <span class="mono">B.NNN-name</span> in <span class="mono">B.NNN-Pack</span> folders.</p>
    <p><b>E-mu bank</b> is the 16-character name EOS shows. <b>Akai program</b> is the program name on the S6000;
       each one sits in its own folder of the same name inside the pack folder.</p>
    <p><b>Keys</b> is how many semitones each sample covers: 3 is a sample every minor third, larger
       numbers were needed to keep the program under 10 MB. <b>2 vel</b> marks presets with two velocity layers.</p>
    <p><b>MB</b> is the sample memory the program takes once loaded.</p>
    <p>Disk images go on the ZuluSCSI card as <span class="mono">HD&lt;ID&gt;_512.hda</span>; the disk names here are
       the file names in <span class="mono">out/images</span>.</p>
  </div>
</section>"""

    pages = []
    for pk in packs:
        rows, last = [], None
        for r in pk.rows:
            first = r.category != last
            last = r.category
            tags = []
            if r.spacing != 3:
                tags.append(f"{r.spacing} keys")
            if r.layers > 1:
                tags.append("2 vel")
            rows.append(
                f'<tr class="{"cat-first" if first and rows else ""}">'
                f'<td class="n">{"" if r.slot is None else f"{r.slot:03d}"}</td>'
                f'<td class="cat">{e(r.category) if first else ""}</td>'
                f'<td class="name">{e(r.name)} <span class="tag">{" · ".join(tags)}</span></td>'
                f'<td class="mono">{e(r.emu)}</td><td class="mono">{e(r.akai)}</td>'
                f'<td class="num">{r.mb:.1f}</td></tr>')
        tot = sum(r.mb for r in pk.rows)
        pages.append(f"""
<section class="page">
  <div class="head" style="background:{_rgb(pk.color)}">
    {_art_div("art", pk)}
    <div class="txt"><h1>{e(pk.folder)}</h1>
      <div class="meta">{len(pk.rows)} programs · {tot:.0f} MB · prefix <b>{e(pk.abbrev)}</b></div>
      <div class="where"><div>E-mu disk › folder<b>{e(_loc(pk.emu))}</b></div>
        {f'<div>E-mu FAT disk › folder<b>{e(pk.emu_fat)}</b></div>' if pk.emu_fat else ''}
        <div>Akai disk › folder<b>{e(_loc(pk.akai))}</b></div></div></div>
  </div>
  <table><thead><tr><th>#</th><th>Category</th><th>Preset</th><th>E-mu bank</th><th>Akai program</th>
    <th style="text-align:right">MB</th></tr></thead><tbody>{''.join(rows)}</tbody></table>
</section>""")

    return (f'<!doctype html><html><head><meta charset="utf-8"><title>SFM hardware programs</title>'
            f'<style>{CSS}</style></head><body>{cover}{"".join(pages)}</body></html>')


def _short(locs: list[tuple[str, str]]) -> str:
    return "+".join(img.split("_")[0] for img, _ in locs) or "—"


def find_chrome() -> str | None:
    for c in CHROME_CANDIDATES:
        if Path(c).exists() or shutil.which(c):
            return c if Path(c).exists() else shutil.which(c)
    return None


def to_pdf(html_path: Path, pdf_path: Path) -> None:
    chrome = find_chrome()
    if not chrome:
        raise SystemExit("no Chrome/Chromium found to print the PDF; open the .html and print it")
    with tempfile.TemporaryDirectory() as prof:
        subprocess.run([chrome, "--headless=new", "--disable-gpu", "--no-pdf-header-footer",
                        f"--user-data-dir={prof}", f"--print-to-pdf={pdf_path}",
                        html_path.resolve().as_uri()],
                       check=True, capture_output=True, timeout=180)


def write_sheet(out: Path, library: Path, packs: dict[str, PackInfo], dest: Path) -> Path:
    data = collect(out, library, packs)
    html_path = dest.with_suffix(".html")
    html_path.write_text(render(data), encoding="utf-8")
    to_pdf(html_path, dest)
    return dest
