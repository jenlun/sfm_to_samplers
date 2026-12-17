"""Make the mpc2emu checkout importable (it is not an installable package)."""
from __future__ import annotations

import os
import sys
from pathlib import Path


def install() -> Path:
    cands = [os.environ.get("SFM2SAMP_MPC2EMU"),
             Path(__file__).resolve().parents[2] / "mpc2emu"]
    for c in cands:
        if c and (Path(c) / "writers" / "e4b_writer.py").exists():
            p = str(Path(c).resolve())
            if p not in sys.path:
                sys.path.insert(0, p)
            return Path(p)
    raise RuntimeError("mpc2emu not found: set SFM2SAMP_MPC2EMU to its checkout")
