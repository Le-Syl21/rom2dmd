#!/usr/bin/env python3
"""Look at the result: the original next to its coloured version.

usage: review.py sheet WORK EXPORT OUT.png [--stage final] [--columns 2] SCENE/FRAME...
       review.py film  WORK EXPORT OUT.mp4 [--stage final] [--fps 8] [--most 56] SCENE...
  sheet  a contact sheet: each frame, original on the left, coloured on the right
  film   the scenes played in order, original above, coloured below; a scene longer than
         --most frames is cut to its middle
  --stage dots | palette | final   which step's colours to show (default final)
The pictures made here show the game's artwork: they are for you, not for publishing.
"""
import argparse
import os
import subprocess

from dmd import Index, ffmpeg, to_rgb


def main():
    ap = argparse.ArgumentParser(description="Original and coloured frames side by side.")
    ap.add_argument("what", choices=("sheet", "film"))
    ap.add_argument("work")
    ap.add_argument("export")
    ap.add_argument("out")
    ap.add_argument("items", nargs="+")
    ap.add_argument("--stage", default="final")
    ap.add_argument("--columns", type=int, default=2)
    ap.add_argument("--fps", default="8")
    ap.add_argument("--most", type=int, default=56)
    a = ap.parse_args()
    index = Index(a.work)
    W, H = index.width, index.height

    def pair(scene, f):
        levels = index.levels_of(a.export, scene, f)
        grey = to_rgb(levels, index.levels)
        path = f"{a.work}/{a.stage}/{scene}/{f}.rgb"
        return grey, (open(path, "rb").read() if os.path.exists(path) else grey)

    if a.what == "sheet":
        data = bytearray()
        for item in a.items:
            grey, colour = pair(*item.split("/"))
            for y in range(H):
                data += grey[3 * y * W:3 * (y + 1) * W] + colour[3 * y * W:3 * (y + 1) * W]
        rows = -(-len(a.items) // a.columns)
        ffmpeg(["-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{2 * W}x{H}", "-i", "-", "-frames:v", "1",
                "-vf", f"scale=iw*2:ih*2:flags=neighbor,tile={a.columns}x{rows}:padding=4:color=0x303030", a.out], bytes(data))
        return
    film = subprocess.Popen(["ffmpeg", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
                             "-s", f"{W}x{2 * H + 2}", "-r", a.fps, "-i", "-", "-vf", "scale=iw*4:ih*4:flags=neighbor",
                             "-c:v", "libx264", "-crf", "20", "-pix_fmt", "yuv420p", "-movflags", "+faststart", a.out],
                            stdin=subprocess.PIPE)
    count = 0
    for scene in index.scenes:
        if scene["scene"] not in a.items:
            continue
        order = scene["order"]
        if len(order) > a.most:
            start = (len(order) - a.most) // 2
            order = order[start:start + a.most]
        for key in order:
            grey, colour = pair(*index.owner[key])
            film.stdin.write(grey + bytes(W * 2 * 3) + colour)
            count += 1
    film.stdin.close()
    film.wait()
    print(f"{count} frames")


if __name__ == "__main__":
    main()
