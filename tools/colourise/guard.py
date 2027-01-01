#!/usr/bin/env python3
"""Fidelity guard: a dot keeps the brightness the game gave it.

The model is asked to only give colours, and mostly does. Sometimes it does more: it turns an
inverse-video frame (black text on a lit background) back to light on dark, lights up a menu
line the game shows dimmed, adds a texture in the black, redraws a text that scrolls. All of
these change how lit a dot is, so one rule undoes them all.

The brightness of a coloured dot is its strongest channel: a pure red at full level is as lit
as a white. A dot whose brightness is more than --tolerance away from its shade level (and
more than --black for an unlit dot) is put back at that level, keeping its hue; a dot with no
hue left takes the plain grey of its level.

usage: guard.py WORK EXPORT [--tolerance 96] [--black 48]
Reads WORK/palette, writes WORK/final and WORK/guard.json (share of dots put back, per frame).
"""
import argparse
import json
import os
import statistics

from dmd import Index, grey_of


def main():
    ap = argparse.ArgumentParser(description="Put back the dots whose brightness left their shade level.")
    ap.add_argument("work")
    ap.add_argument("export")
    ap.add_argument("--tolerance", type=int, default=96)
    ap.add_argument("--black", type=int, default=48)
    a = ap.parse_args()
    index = Index(a.work)

    class Fix(dict):                                   # (level, colour) -> (colour kept or put back, changed?)
        def __missing__(self, key):
            level, c = key
            target, v = grey_of(level, index.levels), max(c)
            if abs(v - target) <= (a.black if level == 0 else a.tolerance):
                out = (c, False)
            elif v < 40 or level == 0:                 # no hue to keep, or an unlit dot
                out = (bytes((target, target, target)), True)
            else:
                out = (bytes(min(255, round(x * target / v)) for x in c), True)
            self[key] = out
            return out

    fix, report = Fix(), []
    for scene in index.scenes:
        name = scene["scene"]
        for f in scene["new"]:
            path = f"{a.work}/palette/{name}/{f}.rgb"
            if not os.path.exists(path):
                continue
            levels = index.levels_of(a.export, name, f)
            colour = open(path, "rb").read()
            result = [fix[(level, colour[i:i + 3])] for level, i in zip(levels, range(0, len(colour), 3))]
            os.makedirs(f"{a.work}/final/{name}", exist_ok=True)
            open(f"{a.work}/final/{name}/{f}.rgb", "wb").write(b"".join(r[0] for r in result))
            report.append({"scene": name, "frame": f, "put_back": 100 * sum(1 for r in result if r[1]) / len(result)})
    json.dump(report, open(f"{a.work}/guard.json", "w"))
    share = [r["put_back"] for r in report]
    print(f"{len(report)} frames; dots put back at their level: median {statistics.median(share):.1f} %, "
          f"mean {statistics.mean(share):.1f} %")
    for limit in (5, 20, 50):
        print(f"  frames with more than {limit} % of their dots put back: {sum(1 for s in share if s > limit)}")


if __name__ == "__main__":
    main()
