# sfm2samp

Turns the melodic **Samples From Mars** packs (synths, keys, sampler packs) into small, fast-loading programs for two 128 MB hardware samplers:

- **E-mu EOS** (E6400 Ultra, E4XT and the rest of the EOS 4 family): one `.E4B` bank per preset, on EMU-fs SCSI hard-disk images (any EOS), or on one FAT disk (EOS 4.7 and later).
- **Akai S5000/S6000**: one `.AKP` program plus its WAVs per preset, on FAT16 SCSI hard-disk images.

The images are made for ZuluSCSI / SCSI2SD.

SFM samples their instruments on every semitone at 24-bit. A preset is typically 40–200 MB and some are over 300 MB. sfm2samp keeps a root every minor third, shortens and loops long notes, and keeps every preset under **10 MB**.

It is built for SFM's own folder layouts only. It is not a general multisample converter.

> **No audio is included.** You need your own SFM packs. This is an unofficial tool, not affiliated with Samples From Mars, E-mu or Akai. Back up your media before using images on hardware.

## Hardware status

| | Status |
|---|---|
| E4B banks | Written by [mpc2emu](https://github.com/lentferj/mpc2emu)'s writer. That writer is hardware-verified on an **E4XT**, but its output has **not yet been tested on an E6400 Ultra**. |
| EMU-fs `.hda` | Also built by mpc2emu, which has verified the layout on an E4XT. Here, the files read back byte-identical through vinsamlib. |
| AKP programs | A **new writer**. Its layout follows ConvertWithMoss's AKP implementation. It has **not yet been loaded on an S6000**. |
| E-mu FAT `.hda` | mpc2emu's FAT writers in the layout EOS 4.7 formats (FAT16 up to 1 GB, FAT32 above), with a `B.NNN-<Pack>` folder per pack. `fsck_msdos` finds it clean and the mounted banks are byte-identical. EOS's FAT16 layout was copied from a disk an E4XT formatted, but FAT32 has not been checked against one, and no FAT disk has been loaded on an E-mu yet. |
| Akai FAT16 `.hda` | A new one-pass builder. macOS `fsck_msdos` finds the image clean and the mounted contents are byte-identical. It has **not yet been tested on an S6000**. |

## Install

```
python3 -m venv .venv && .venv/bin/pip install -e '.[dev,sheet]'
```

You also need a checkout of [mpc2emu](https://github.com/lentferj/mpc2emu) next to this folder, or set `SFM2SAMP_MPC2EMU=/path/to/mpc2emu`:

```
git clone https://github.com/lentferj/mpc2emu ../mpc2emu
```

## Use

```
sfm2samp scan                       # what will be converted (add -v for every preset)
sfm2samp build                      # all packs -> out/build + out/report.csv
sfm2samp build --pack OB --pack Junos --preset "Halen"
sfm2samp emu                        # out/emu/<Pack>/*.E4B + out/images/emu/HDn_SFM.hda (EMU-fs, 4 GB max)
sfm2samp emu --fs fat               # ... + out/images/emu-fat/HD1_SFM.hda (one FAT disk, EOS 4.7+)
sfm2samp akai                       # out/akai/<Pack>/<Program>/ + out/images/akai/HDn_SFM.hda
sfm2samp sheet                      # out/SFM programs.pdf: printable catalogue with pack artwork
```

`sheet` reads the finished disk images, so run it after `emu` and `akai`. For each pack it prints the pack's cover art, which E-mu and Akai disk and folder the pack is on, and every program with its E-mu bank number and name and its Akai program name. Printing the PDF needs Pillow (the `sheet` extra) and Google Chrome or Chromium. The HTML it prints from is saved next to the PDF. The E-mu locations are read with [VinSamLib](https://github.com/lentferj/VinSamLib) checked out as `../vinsamlib`; without it the bank numbers are left blank.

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
| `--no-octave-fix` | off | Keep the pack's roots even where samples sound whole octaves off (see step 2) |
| `-j` | CPU count | Packs processed in parallel |

## How a preset is reduced

1. **Source.**
   - Packs that ship SFZ files are read from the SFZ. That gives key and velocity maps, loops, sample end, release and velocity tracking.
   - Packs without SFZ are read from SFM's Ableton presets (`.adg`/`.adv`, gzipped XML). These carry the exact mapping and the sustain loops too.
   - Analog Tape Synths ships neither, so its mapping comes from the note names in the file names.
   - Drum kits, percussion, loops and one-shot folders are skipped. The allowlist is in [`sfm2samp/packs.toml`](sfm2samp/packs.toml).
2. **Octave check.** Some packs were sampled from instruments that fold notes outside their range back by octaves. Emulator From Mars "1990 Bass" is one: the files named C#2–C5 play C#0–C2, so its pitch keeps dropping as you play up the keyboard.
   - Every sample labelled between MIDI 21 and 100 is tested against its labelled root and the roots one to three octaves away. The shortest period at which the waveform repeats gives its real octave.
   - A preset is corrected only when it shows the folding pattern: a few long blocks whose octave steps *down* going up the keyboard. Roots move so every sample matches the octave of the largest block, and the duplicate recordings this creates are dropped. Anything else, such as a whole preset in one octave, alternating octaves or rising octaves, is left alone.
   - 41 presets are corrected, most of them in Emulator, Mini and Sid. The `pitch_fix` column of `out/report.csv` names them.
3. **Roots.**
   - Roots are kept on a grid every `spacing` semitones, anchored on C. Each grid point takes the nearest root the pack sampled.
   - Each kept sample covers the keys halfway to its neighbours. The outer zones keep the range the pack's own preset gave.
4. **Shortening.**
   - The sample end from the preset is applied and leading silence is trimmed.
   - **The pack's own loop is kept** when it ends within the loop cap.
   - **A sound that is still sustaining** at the loop cap gets an automatic loop: a correlation search picks the start, an 80 ms equal-power crossfade smooths the join, and the sample is cut at the cap.
   - **A decaying sound** is cut where it falls 60 dB below its peak, or at the decay cap with a fade-out.
   - The result is converted to 16-bit with TPDF dither. Stereo and 44.1 kHz are kept.
5. **Budget.** If a preset is still over the cap, the spacing widens through 3 → 4 → 6 → 8 → 12 semitones. Then the length caps shrink to 2 s/3 s and 1.5 s/2 s. Last, the preset drops to one velocity layer.

`out/report.csv` lists, for each preset:
- source and result size
- spacing and number of layers
- stereo sample count
- how each sample ended: kept loop, auto loop, cut or whole
- any octave correction (`pitch_fix`)

## On the samplers

**E-mu.** Put `HD1_SFM.hda` on the ZuluSCSI card as `HD<ID>_512.hda`, for example `HD20_512.hda`. Each pack is a folder and each preset is a bank. EMU-fs disks are at most 4 GB (`--image-mb`), the largest size mpc2emu has verified on hardware. EMU-fs allows only 1023 clusters per disk, so a 4 GB disk uses 4 MB clusters and every bank is rounded up to them; the library needs two disks. With EOS 4.7 or later, `--fs fat` puts the whole library on one 4.7 GB FAT disk instead: folders are `B.NNN-<Pack>` and banks are `B.NNN-<name>.E4B`, numbered as in the EMU-fs folders.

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
  pitchfix.py           octave-folding check and root correction
  reduce.py             roots and velocity layers -> zones
  shorten.py            trim, loop (own or auto), cut, dither
  build.py              budget loop; writes out/build/<pack>/<preset>/
  wav.py                16-bit WAV with smpl chunk
  emu.py                -> mpc2emu Bank -> .E4B, EMU-fs or FAT images
  akai/akp.py           AKP writer/reader
  akai/program.py       program folders and images
  akai/fat.py, fatread.py   FAT16 image builder / checker
  sheet.py              PDF catalogue (pack art, disk/folder, bank numbers)
```

## Licence

GPL-2.0-or-later. It imports [mpc2emu](https://github.com/lentferj/mpc2emu), which is GPL-2.0-or-later.
