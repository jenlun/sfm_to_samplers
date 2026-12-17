# sfm2samp

Turns the melodic **Samples From Mars** packs (synths, keys, sampler packs) into small, fast-loading programs for two 128 MB hardware samplers:

- **E-mu EOS** (E6400 Ultra, E4XT and the rest of the EOS 4 family): one `.E4B` bank per preset, on EMU-fs SCSI hard-disk images.
- **Akai S5000/S6000**: one `.AKP` program plus its WAVs per preset, on FAT16 SCSI hard-disk images.

The images are made for ZuluSCSI / SCSI2SD.

SFM samples their instruments on every semitone at 24-bit. A preset is typically 40–200 MB and some are over 300 MB. sfm2samp keeps a root every minor third, shortens and loops long notes, and keeps every preset under **10 MB**.

It is built for SFM's own folder layouts only. It is not a general multisample converter.

> **No audio is included.** You need your own SFM packs. This is an unofficial tool, not affiliated with Samples From Mars, E-mu or Akai. Back up your media before using images on hardware.

## Hardware status

| | Status |
|---|---|
| E4B banks | Written by [mpc2emu](../mpc2emu)'s writer. That writer is hardware-verified on an **E4XT**, but its output has **not yet been tested on an E6400 Ultra**. |
| EMU-fs `.hda` | Also built by mpc2emu, which has verified the layout on an E4XT. Here, the files read back byte-identical through vinsamlib. |
| AKP programs | A **new writer**. Its layout follows ConvertWithMoss's AKP implementation. It has **not yet been loaded on an S6000**. |
| FAT16 `.hda` | A new one-pass builder. macOS `fsck_msdos` finds the image clean and the mounted contents are byte-identical. It has **not yet been tested on an S6000**. |

## Install

```
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
```

You also need a checkout of `mpc2emu` next to this folder (`../mpc2emu`), or set `SFM2SAMP_MPC2EMU=/path/to/mpc2emu`.

## Use

```
sfm2samp scan                       # what will be converted (add -v for every preset)
sfm2samp build                      # all packs -> out/build + out/report.csv
sfm2samp build --pack OB --pack Junos --preset "Halen"
sfm2samp emu                        # out/emu/<Pack>/*.E4B + out/images/emu/HDn_SFM.hda
sfm2samp akai                       # out/akai/<Pack>/<Program>/ + out/images/akai/HDn_SFM.hda
```

The library location defaults to `/Volumes/Media/Sounds/Samples/Samples From Mars`; change it with `--library`.

`build` writes a format-neutral folder for each preset: `out/build/<Pack>/<Category Preset>/`. It holds `preset.json` and 16-bit WAVs, each with a `smpl` chunk for the root note and loop. `emu` and `akai` both read these folders, so you can rebuild one format without redoing the audio.

### Build options

| Option | Default | Meaning |
|---|---|---|
| `--max-mb` | 10 | Size cap per preset (MiB of sample data) |
| `--spacing` | 3 | Semitones between kept roots. 3 is a minor third, which is 4 samples per octave. |
| `--layers` | 2 | Maximum velocity layers. When there are more, the softest and the loudest are kept. |
| `--loop-seconds` | 3 | Longest a looped sample is kept |
| `--decay-seconds` | 4 | Longest an unlooped, decaying sample is kept |
| `-j` | CPU count | Packs processed in parallel |

## How a preset is reduced

1. **Source.**
   - Packs that ship SFZ files are read from the SFZ. That gives key and velocity maps, loops, sample end, release and velocity tracking.
   - Packs without SFZ are read from SFM's Ableton presets (`.adg`/`.adv`, gzipped XML). These carry the exact mapping and the sustain loops too.
   - Analog Tape Synths ships neither, so its mapping comes from the note names in the file names.
   - Drum kits, percussion, loops and one-shot folders are skipped. The allowlist is in [`sfm2samp/packs.toml`](sfm2samp/packs.toml).
2. **Roots.**
   - Roots are kept on a grid every `spacing` semitones, anchored on C. Each grid point takes the nearest root the pack sampled.
   - Each kept sample covers the keys halfway to its neighbours. The outer zones keep the range the pack's own preset gave.
3. **Shortening.**
   - The sample end from the preset is applied and leading silence is trimmed.
   - **The pack's own loop is kept** when it ends within the loop cap.
   - **A sound that is still sustaining** at the loop cap gets an automatic loop: a correlation search picks the start, an 80 ms equal-power crossfade smooths the join, and the sample is cut at the cap.
   - **A decaying sound** is cut where it falls 60 dB below its peak, or at the decay cap with a fade-out.
   - The result is converted to 16-bit with TPDF dither. Stereo and 44.1 kHz are kept.
4. **Budget.** If a preset is still over the cap, the spacing widens through 3 → 4 → 6 → 8 → 12 semitones. Then the length caps shrink to 2 s/3 s and 1.5 s/2 s. Last, the preset drops to one velocity layer.

`out/report.csv` lists, for each preset:
- source and result size
- spacing and number of layers
- stereo sample count
- how each sample ended: kept loop, auto loop, cut or whole

## On the samplers

**E-mu.** Put `HD1_SFM.hda` on the ZuluSCSI card as `HD<ID>_512.hda`, for example `HD20_512.hda`. Each pack is a folder and each preset is a bank. Images are at most 2 GB; the library spans several.

**Akai S5000/S6000.** Put the image on the card the same way.
- Each pack is a folder holding one folder per program, which contains `<program>.AKP` and its WAVs.
- Sample names are unique across the whole library, so several programs can be in memory together.
- The S6000's lowest key is 21, so zones below it are clamped.
- `--gen 1` (the default) writes the oldest AKP chunk versions. Try `--gen 3` if your OS rejects them.

## Layout

```
sfm2samp/
  scan.py, packs.toml   find presets of the allowlisted packs
  sfz.py, ableton.py, files.py   SFZ / Ableton / filename readers -> model.Instrument
  reduce.py             roots and velocity layers -> zones
  shorten.py            trim, loop (own or auto), cut, dither
  build.py              budget loop; writes out/build/<pack>/<preset>/
  wav.py                16-bit WAV with smpl chunk
  emu.py                -> mpc2emu Bank -> .E4B, EMU-fs images
  akai/akp.py           AKP writer/reader
  akai/program.py       program folders and images
  akai/fat.py, fatread.py   FAT16 image builder / checker
```

## Licence

GPL-2.0-or-later. It imports mpc2emu, which is GPL-2.0-or-later.
