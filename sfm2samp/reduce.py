"""Pick which source regions to keep and give them new key/velocity spans."""
from __future__ import annotations

from dataclasses import dataclass

from .model import Instrument, Region


@dataclass
class Zone:
    region: Region
    lokey: int
    hikey: int
    lovel: int
    hivel: int


def velocity_layers(inst: Instrument) -> list[list[Region]]:
    """Group regions into velocity layers, softest first.

    Packs split velocity per key, so a layer is identified by its rank among the
    velocity bands found on the same root note, not by identical ranges."""
    by_root: dict[int, list[Region]] = {}
    for r in inst.regions:
        by_root.setdefault(r.root, []).append(r)
    n = max(len({(r.lovel, r.hivel) for r in rs}) for rs in by_root.values())
    layers: list[list[Region]] = [[] for _ in range(n)]
    for rs in by_root.values():
        bands = sorted({(r.lovel, r.hivel) for r in rs})
        for r in rs:
            # align the loudest band of every key with the loudest layer
            layers[n - len(bands) + bands.index((r.lovel, r.hivel))].append(r)
    return [l for l in layers if l]


def pick_layers(layers: list[list[Region]], max_layers: int) -> list[tuple[list[Region], int, int]]:
    """Keep at most `max_layers` layers (softest and loudest) and give each a
    velocity range. Returns [(regions, lovel, hivel)]."""
    if len(layers) == 1 or max_layers == 1:
        return [(layers[-1], 0, 127)]
    soft, loud = layers[0], layers[-1]
    if len(layers) == 2:
        split = min(r.lovel for r in loud)
    else:
        soft_top = max(r.hivel for r in soft)
        loud_bot = min(r.lovel for r in loud)
        split = (soft_top + loud_bot + 1) // 2
    split = max(1, min(127, split))
    return [(soft, 0, split - 1), (loud, split, 127)]


def pick_roots(available: list[int], spacing: int) -> list[int]:
    """Choose roots every `spacing` semitones, anchored on C, from the roots the
    pack sampled. Each grid point takes the nearest sampled root."""
    avail = sorted(set(available))
    if spacing <= 1 or len(avail) <= 2:
        return avail
    lo, hi = avail[0], avail[-1]
    grid = list(range(lo - lo % spacing if 12 % spacing == 0 else lo, hi + 1, spacing))
    if grid[0] < lo:
        grid[0] = lo
    chosen: list[int] = []
    for g in grid:
        best = min(avail, key=lambda a: (abs(a - g), a))
        if best not in chosen:
            chosen.append(best)
    if hi not in chosen and hi - chosen[-1] > spacing // 2:
        chosen.append(hi)
    return sorted(chosen)


def zones_for_layer(regions: list[Region], spacing: int, lovel: int, hivel: int) -> list[Zone]:
    by_root: dict[int, Region] = {}
    for r in regions:
        by_root.setdefault(r.root, r)
    roots = pick_roots(list(by_root), spacing)
    lo_all = min(r.lokey for r in regions)
    hi_all = max(r.hikey for r in regions)
    zones = []
    for i, root in enumerate(roots):
        lo = lo_all if i == 0 else (roots[i - 1] + root) // 2 + 1
        hi = hi_all if i == len(roots) - 1 else (root + roots[i + 1]) // 2
        lo, hi = min(lo, root), max(hi, root)
        zones.append(Zone(by_root[root], lo, hi, lovel, hivel))
    return zones


def plan_zones(inst: Instrument, spacing: int, max_layers: int) -> list[Zone]:
    zones: list[Zone] = []
    for regions, lovel, hivel in pick_layers(velocity_layers(inst), max_layers):
        zones += zones_for_layer(regions, spacing, lovel, hivel)
    return zones
