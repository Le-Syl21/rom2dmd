#!/usr/bin/env python3
"""Adds the frames of a real game's DMD dump to a rom2dmd export.

rom2dmd plays each scene alone. The running game also composes pages no scene holds: the
high scores, the credits, the replay value, messages written by the main board. Record a
dump while the game runs (attract mode, then a game), add it here, and run index.py and the
following steps again: those pages get coloured as well.

A page whose content changes all the time (a score in play, a random pattern) is a new frame
at every change: it can be added, it will seldom be shown again. See the limits in
docs/colourising.md.

usage: adddump.py EXPORT DUMP.txt [--name live]
  writes EXPORT/scene_<name>/frames/fNNNN.png: the distinct frames of the dump, in the order
  they first appear (frames rom2dmd already extracted are skipped by index.py, not here)
"""
import argparse
import glob
import os

from coverage import read_dump
from dmd import ffmpeg, grey_of, read_gray


def main():
    ap = argparse.ArgumentParser(description="Add the frames of a PinMAME DMD dump to a rom2dmd export.")
    ap.add_argument("export")
    ap.add_argument("dump")
    ap.add_argument("--name", default="live")
    a = ap.parse_args()
    first = sorted(glob.glob(f"{a.export}/*/frames/*.png"))
    if not first:
        raise SystemExit(f"no frame found under {a.export}")
    width, height, grey = read_gray(first[0])
    levels = 4 if all(set(read_gray(p)[2]) <= {0, 85, 170, 255} for p in first[:200]) else 16
    seen, frames = set(), []
    for _, dots in read_dump(a.dump):
        if len(dots) != width * height:
            raise SystemExit(f"{a.dump}: a frame is not {width}x{height}")
        if dots not in seen:
            seen.add(dots)
            frames.append(dots)
    table = bytes(grey_of(v, levels) if v < levels else 255 for v in range(256))
    folder = f"{a.export}/scene_{a.name}/frames"
    os.makedirs(folder, exist_ok=True)
    ffmpeg(["-f", "rawvideo", "-pix_fmt", "gray", "-s", f"{width}x{height}", "-i", "-", "-start_number", "0",
            f"{folder}/f%04d.png"], b"".join(f.translate(table) for f in frames))
    print(f"{len(frames)} distinct frames written in {folder}")


if __name__ == "__main__":
    main()
