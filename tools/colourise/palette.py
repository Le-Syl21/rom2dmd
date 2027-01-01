#!/usr/bin/env python3
"""One palette per scene.

The model does not give exactly the same blue to the same sky from one frame to the next. For
each scene and each shade level, the colours it used over all the frames of the scene are
gathered into a few representative ones (k-means), and every dot takes the nearest of them.
A thing then keeps one colour along the whole animation.

usage: palette.py WORK EXPORT [--colours N]
  --colours N   colours kept per shade level and per scene (default 12, and 24 for a scene of
                more than 80 distinct frames)
Reads WORK/dots, writes WORK/palette.
"""
import argparse
import os
from collections import Counter

from dmd import Index

T3 = bytes(v >> 3 for v in range(256))
T2 = bytes(v >> 2 for v in range(256))


def palette_of(count, level, size):
    points = sorted((((k[1] * 8 + 4, k[2] * 8 + 4, k[3] * 8 + 4), n) for k, n in count.items() if k[0] == level),
                    key=lambda p: -p[1])
    centres = []
    for c, _ in points:                                # frequent colours, far from each other
        if all((c[0] - o[0]) ** 2 + (c[1] - o[1]) ** 2 + (c[2] - o[2]) ** 2 > 36 ** 2 for o in centres):
            centres.append(c)
        if len(centres) == size:
            break
    for _ in range(8):
        acc = [[0, 0, 0, 0] for _ in centres]
        for c, n in points:
            j = min(range(len(centres)), key=lambda j: (c[0] - centres[j][0]) ** 2 + (c[1] - centres[j][1]) ** 2
                    + (c[2] - centres[j][2]) ** 2)
            a = acc[j]
            a[0] += c[0] * n
            a[1] += c[1] * n
            a[2] += c[2] * n
            a[3] += n
        centres = [(a[0] / a[3], a[1] / a[3], a[2] / a[3]) if a[3] else centres[j] for j, a in enumerate(acc)]
    return [bytes(round(x) for x in c) for c in centres]


class Nearest(dict):
    """(level, r, g, b on 6 bits) -> the nearest colour of that level's palette."""

    def __init__(self, palettes):
        super().__init__()
        self.palettes = palettes

    def __missing__(self, key):
        level, r, g, b = key
        r, g, b = r * 4 + 2, g * 4 + 2, b * 4 + 2
        best = min(self.palettes[level], key=lambda p: (p[0] - r) ** 2 + (p[1] - g) ** 2 + (p[2] - b) ** 2)
        self[key] = best
        return best


def main():
    ap = argparse.ArgumentParser(description="One palette per scene.")
    ap.add_argument("work")
    ap.add_argument("export")
    ap.add_argument("--colours", type=int, default=0)
    a = ap.parse_args()
    index = Index(a.work)
    done = 0
    for scene in index.scenes:
        name = scene["scene"]
        new = [f for f in scene["new"] if os.path.exists(f"{a.work}/dots/{name}/{f}.rgb")]
        if not new:
            continue
        size = a.colours or (12 if len(new) <= 80 else 24)
        count, data = Counter(), {}
        for f in new:
            levels = index.levels_of(a.export, name, f)
            colour = open(f"{a.work}/dots/{name}/{f}.rgb", "rb").read()
            q = colour.translate(T3)
            count.update(zip(levels, q[0::3], q[1::3], q[2::3]))
            data[f] = (levels, colour)
        palettes = {level: palette_of(count, level, size) for level in {k[0] for k in count}}
        near = Nearest(palettes)
        os.makedirs(f"{a.work}/palette/{name}", exist_ok=True)
        for f in new:
            levels, colour = data[f]
            q = colour.translate(T2)
            open(f"{a.work}/palette/{name}/{f}.rgb", "wb").write(
                b"".join(near[k] for k in zip(levels, q[0::3], q[1::3], q[2::3])))
        done += len(new)
        print(f"{name}: {len(new)} frames, {sum(len(p) for p in palettes.values())} colours", flush=True)
    print(f"{done} frames")


if __name__ == "__main__":
    main()
