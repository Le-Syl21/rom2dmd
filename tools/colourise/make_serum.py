#!/usr/bin/env python3
"""Writes the Serum file Visual Pinball X 10.9 loads.

usage: make_serum.py WORK EXPORT ROM SERUM [--unknown grey|keep] [--crom2cromc PROGRAM]
  ROM        the PinMAME name of the set the table runs (e.g. baywatch)
  SERUM      the "serum" folder next to the table's .vpx; SERUM/ROM/ROM.cROMc is written
  --unknown  what the display shows for a frame that is not in the file: the frame itself in
             greys (default), or "keep": the last coloured picture stays, which freezes a
             page the game keeps changing, a score for instance

Two stages. The coloured frames are first written as a Serum source file,
WORK/source/ROM/ROM.cRZ: each frame with the CRC-32 of its shade levels and one colour per
dot. Then crom2cromc, a small program linked to libserum, turns that source into the .cROMc
that libserum 3 loads, through the library's own authoring call. Build it once as
serum/FORMAT.md says; without it this script stops after the first stage and prints the
command to run.

A frame dump for the check program (serum/serum_check.cpp) is written as WORK/frames.dmdf.
"""
import argparse
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "serum"))
from dmd import Index  # noqa: E402
from serum_write import Frame, write_colorization, write_frame_dump  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description="Write the Serum file of the coloured frames.")
    ap.add_argument("work")
    ap.add_argument("export")
    ap.add_argument("rom")
    ap.add_argument("serum")
    ap.add_argument("--crom2cromc", default=os.path.join(HERE, "serum", "crom2cromc"))
    ap.add_argument("--unknown", choices=("grey", "keep"), default="grey")
    a = ap.parse_args()
    index = Index(a.work)
    if index.height not in (32, 64):
        sys.exit(f"a Serum file holds frames of 32 or 64 rows, not {index.height}")
    frames, left_out = [], 0
    for scene in index.scenes:
        for f in scene["new"]:
            path = f"{a.work}/final/{scene['scene']}/{f}.rgb"
            if not os.path.exists(path):
                left_out += 1
                continue
            frames.append(Frame(index.width, index.height, index.levels_of(a.export, scene["scene"], f),
                                open(path, "rb").read()))
    source = write_colorization(f"{a.work}/source", a.rom, frames, nocolors=index.levels, unknown_frames=a.unknown)
    write_frame_dump(f"{a.work}/frames.dmdf", frames)
    print(f"{len(frames)} frames, {left_out} without colour left out: {source} ({os.path.getsize(source) / 1e6:.1f} MB)")
    command = [a.crom2cromc, source, a.serum]
    if not os.path.exists(a.crom2cromc):
        print("crom2cromc is not built (see serum/FORMAT.md). When it is, run:\n  " + " ".join(command))
        return
    os.makedirs(a.serum, exist_ok=True)
    subprocess.run(command, check=True)


if __name__ == "__main__":
    main()
