from pathlib import Path

import numpy as np
import pytest

from sfm2samp.akai.akp import (AkpKeygroup, AkpProgram, AkpZone, env_to_seconds, read_akp,
                               seconds_to_env, write_akp)
from sfm2samp.akai.fat import _valid_83, build_image, geometry
from sfm2samp.model import Instrument, Region
from sfm2samp.notes import midi_to_name, name_to_midi, note_in_filename, velocity_tag
from sfm2samp.reduce import pick_roots, plan_zones
from sfm2samp.sfz import parse_sections
from sfm2samp.shorten import crossfade_loop, find_loop, to_int16
from sfm2samp.wav import read_wav, write_wav


@pytest.mark.parametrize("stem,note", [
    ("60 Halen Strings OB C3", 60),
    ("024 Buzzard Junos C0", 24),
    ("60PhatSquare_SH5_C3", 60),
    ("Mini_3StackBass_A#-1_0001", 22),
    ("36_Hover_SH101_C1", 36),
    ("100_Timpaniz_ARP2600_E6", 100),
    ("Voyetra_Screach&Hiss_A#1", 46),
    ("33 Ataka Bass FORMANTA POLIVOKS A0", 33),
    ("60 Horizon Pads Polaris E6 V1", 100),
    ("Dreamy Moog Saw-A#1", 46),
    ("0 Bell Air Kawaii C-2", 0),
])
def test_note_in_filename(stem, note):
    assert note_in_filename(stem) == note


def test_note_names_roundtrip():
    for n in range(128):
        assert name_to_midi(midi_to_name(n)) == n
    assert name_to_midi("C3") == 60


def test_velocity_tag():
    assert velocity_tag("Mini_3StackBass_C3") == 0
    assert velocity_tag("Mini_3StackBass_C3_0002") == 2
    assert velocity_tag("Horizon Pads Polaris C3 V3") == 2


def test_sfz_header_after_comment_and_spaces_in_paths():
    text = ("//// Samples From Mars (c) 2026 ////   <group> volume=-6 loopmode=loop_continuous\n"
            "<region> sample=..\\WAV\\My Pad\\60 My Pad C3.wav lokey=59 hikey=61 pitch_keycenter=60\n")
    secs = parse_sections(text)
    assert secs[0] == ("group", {"volume": "-6", "loop_mode": "loop_continuous"})
    assert secs[1][1]["sample"] == "..\\WAV\\My Pad\\60 My Pad C3.wav"
    assert secs[1][1]["lokey"] == "59"


def test_pick_roots_minor_thirds_anchored_on_c():
    assert pick_roots(list(range(24, 97)), 3) == list(range(24, 97, 3))
    assert pick_roots(list(range(24, 97)), 12) == list(range(24, 97, 12))
    # sparse source: nearest sampled root wins, no duplicates
    assert pick_roots([12, 16, 19, 24, 28, 31, 36], 3) == [12, 16, 19, 24, 28, 31, 36]


def _inst(layers=1, lo=24, hi=96):
    inst = Instrument("P", "C", "N", Path("x"), "sfz")
    bands = [(0, 63), (64, 127)] if layers == 2 else [(0, 49), (50, 89), (90, 127)][:layers] \
        if layers > 1 else [(0, 127)]
    for lv, hv in bands:
        for n in range(lo, hi + 1):
            inst.regions.append(Region(Path(f"{n}.wav"), n, n, n, lv, hv))
    return inst


@pytest.mark.parametrize("layers,spacing", [(1, 3), (2, 3), (3, 4), (1, 12)])
def test_zones_cover_range_without_gaps(layers, spacing):
    zones = plan_zones(_inst(layers), spacing, 2)
    by_vel: dict = {}
    for z in zones:
        by_vel.setdefault((z.lovel, z.hivel), []).append(z)
    assert len(by_vel) == min(layers, 2)
    vel_cover = sorted(by_vel)
    assert vel_cover[0][0] == 0 and vel_cover[-1][1] == 127
    for zs in by_vel.values():
        zs.sort(key=lambda z: z.lokey)
        assert zs[0].lokey == 24 and zs[-1].hikey == 96
        for a, b in zip(zs, zs[1:]):
            assert b.lokey == a.hikey + 1
        for z in zs:
            assert z.lokey <= z.region.root <= z.hikey
            assert z.hikey - z.lokey < spacing + 1 or z is zs[-1]


def test_auto_loop_finds_period():
    sr = 44100
    t = np.arange(sr * 3) / sr
    x = (np.sin(2 * np.pi * 110 * t) * 0.5).astype(np.float32)
    end = len(x)
    start = find_loop(x, sr, end, int(0.15 * sr), int(1.0 * sr), int(0.03 * sr))
    period = sr / 110
    k = (end - start) / period
    assert abs(k - round(k)) * period < 2       # loop length is a whole number of periods
    y = x[:, None].copy()
    crossfade_loop(y, start, end, 2000)
    assert abs(float(y[end - 1, 0]) - float(y[start - 1, 0])) < 0.02


def test_wav_smpl_roundtrip(tmp_path):
    pcm = to_int16(np.random.default_rng(1).uniform(-0.5, 0.5, (1000, 2)).astype(np.float32))
    write_wav(tmp_path / "a.wav", pcm, 44100, 61, (100, 900))
    got, rate, root, loop = read_wav(tmp_path / "a.wav")
    assert rate == 44100 and root == 61 and loop == (100, 900)
    assert np.array_equal(got, pcm)


def test_akp_roundtrip():
    kgs = [AkpKeygroup(10, 30, [AkpZone("A C1", 0, 63, fine=-7, pan=-20, playback=2),
                                AkpZone("A C1L", 64, 127)]),
           AkpKeygroup(31, 127, [AkpZone("A F#2", semi=1)], attack=3, release=40)]
    for gen, zlen in ((1, 46), (3, 48)):
        r = read_akp(write_akp(AkpProgram(kgs, vel_sens=33), gen))
        assert r["n_keygroups"] == 2 and r["vel_sens"] == 33
        assert r["keygroups"][0]["lokey"] == 21          # clamped to the S6000's lowest key
        z = r["keygroups"][0]["zones"]
        assert [x["sample"] for x in z] == ["A C1", "A C1L"]
        assert z[0]["fine"] == -7 and z[0]["pan"] == -20 and z[0]["playback"] == 2
        assert r["keygroups"][1]["amp"]["release"] == 40
        assert dict((c, n) for c, n, _ in r["chunks"])["kgrp"] == 24 + 78 + 18 + 4 * (8 + zlen)


def test_env_scale():
    assert seconds_to_env(0) == 0
    assert seconds_to_env(env_to_seconds(50)) == 50
    assert abs(env_to_seconds(50) - 0.39) < 0.03


def test_fat_image(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    files = {}
    for i in range(400):                      # forces multi-cluster directories
        p = src / f"f{i}.wav"
        p.write_bytes(bytes([i % 256]) * (i * 37 + 1))
        files[f"Pack With Long Name/Program {i % 3}/Sample Name {i} C#3.WAV"] = p
    g = build_image(tmp_path / "x.hda", files, 64)
    assert geometry(64).n_clusters == g.n_clusters
    # read back with a tiny FAT walker
    from sfm2samp.akai.fatread import read_tree
    tree = read_tree(tmp_path / "x.hda")
    for rel, p in files.items():
        assert tree[rel] == p.read_bytes()


def test_valid_83():
    assert _valid_83("README.TXT")
    assert not _valid_83("readme.txt")
    assert not _valid_83("LONGFILENAME.WAV")


def test_emufs_cluster_size():
    from sfm2samp.emu import emufs_cluster_mb
    assert emufs_cluster_mb(1024) == 1
    assert emufs_cluster_mb(2048) == 2
    assert emufs_cluster_mb(4096) == 4


def test_folded_blocks():
    from sfm2samp.pitchfix import folded_blocks
    # 1990 Bass: right, then two and three octaves low going up
    seq = [0] * 10 + [-2] * 8 + [-3] * 6
    assert folded_blocks(seq) == seq
    # a slip and an unmeasured sample inside a block are absorbed
    seq2 = [0] * 10 + [-2, -2, 0, -2, None, -2, -2] + [-3] * 6
    assert folded_blocks(seq2) == [0] * 10 + [-2] * 7 + [-3] * 6
    # steady presets, rising octaves and alternation are left alone
    assert folded_blocks([0] * 20) is None
    assert folded_blocks([0] * 8 + [1] * 8) is None
    assert folded_blocks(([0] * 4 + [-1] * 4) * 3) is None


def test_octave_of_detects_folded_sample():
    import numpy as np
    from sfm2samp.pitchfix import octave_of
    sr = 44100
    t = np.arange(int(1.2 * sr)) / sr
    def saw(hz):
        return sum(np.sin(2 * np.pi * hz * n * t) / n for n in range(1, 12)).astype(np.float32) * 0.3
    c2 = 130.81                                   # MIDI 48 (C2 when C3 = 60)
    assert octave_of(saw(c2), sr, 48) == 0          # C2 labelled C2
    assert octave_of(saw(c2), sr, 72) == -2         # C2 labelled C4
    assert octave_of(saw(c2 * 2), sr, 48) == 1      # C3 labelled C2
