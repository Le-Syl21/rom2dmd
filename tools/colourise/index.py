#!/usr/bin/env python3
"""Lists the distinct frames of a rom2dmd export.

A game shows the same picture in several scenes and many times in one scene. Each distinct
picture is coloured once: it belongs to the first scene that shows it.

usage: index.py EXPORT WORK
  EXPORT  the folder rom2dmd wrote (scene_NNN/ or effect_NNN/ folders with frames/)
  WORK    a new folder for the colourising work; index.json is written there
"""
import glob
import hashlib
import json
import os
import sys

from dmd import level_table, read_gray


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    export, work = sys.argv[1], sys.argv[2]
    folders = sorted(glob.glob(f"{export}/scene_*") + glob.glob(f"{export}/effect_*"))
    greys, size, frames = set(), None, {}
    for folder in folders:                       # a first pass: the size and the number of shade levels
        for path in sorted(glob.glob(f"{folder}/frames/*.png")):
            width, height, grey = read_gray(path)
            if size is None:
                size = (width, height)
            if (width, height) != size:
                sys.exit(f"{path}: {width}x{height}, the other frames are {size[0]}x{size[1]}")
            greys.update(set(grey))
            frames[path] = grey
    if not frames:
        sys.exit(f"no frame found under {export}")
    levels = 4 if greys <= {0, 85, 170, 255} else 16
    if levels == 16 and any(v % 17 for v in greys):
        sys.exit("the frames use greys that are neither 4 nor 16 shade levels")
    table = level_table(levels)
    scenes, owner = [], {}
    for folder in folders:
        scene = os.path.basename(folder)
        order, new = [], []
        for path in sorted(glob.glob(f"{folder}/frames/*.png")):
            key = hashlib.sha1(frames[path].translate(table)).hexdigest()
            if key not in owner:
                owner[key] = [scene, os.path.basename(path)]
                new.append(os.path.basename(path))
            order.append(key)
        scenes.append({"scene": scene, "frames": len(order), "new": new, "order": order})
    os.makedirs(work, exist_ok=True)
    json.dump({"width": size[0], "height": size[1], "levels": levels, "scenes": scenes, "owner": owner},
              open(f"{work}/index.json", "w"))
    print(f"{size[0]}x{size[1]}, {levels} shade levels, {len(scenes)} scenes, {len(frames)} frames, {len(owner)} distinct")


if __name__ == "__main__":
    main()
