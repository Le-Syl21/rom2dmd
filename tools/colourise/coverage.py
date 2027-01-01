#!/usr/bin/env python3
"""How much of what the real game shows is among the coloured frames?

A Serum file made here colours a frame only when the game shows exactly that frame. rom2dmd
plays each scene alone; the running game also draws things no scene holds: credits, scores,
names, a replay value, two animations laid over each other. This tool measures it.

usage: coverage.py WORK EXPORT DUMP.txt [--missing OUT.png]
  DUMP.txt   a DMD dump recorded while the game runs, in the text format of PinMAME's
             -dmd_dump_dir / VPinMAME's DmdDump (a "0x%08x" time stamp in milliseconds, one
             line per row with one hex digit per dot, an empty line)
  --missing  a contact sheet of the frames that were not found, longest on screen first
"""
import argparse

from dmd import Index, ffmpeg, to_rgb


def read_dump(path):
    """[(milliseconds, levels)] of a PinMAME text dump."""
    out, stamp, rows = [], None, []
    for line in list(open(path)) + [""]:
        line = line.strip()
        if line.startswith("0x"):
            stamp, rows = int(line, 16), []
        elif line:
            rows.append(line)
        elif stamp is not None and rows:
            out.append((stamp, bytes(int(c, 16) for c in "".join(rows))))
            stamp, rows = None, []
    return out


def main():
    ap = argparse.ArgumentParser(description="Share of a real game's display covered by the coloured frames.")
    ap.add_argument("work")
    ap.add_argument("export")
    ap.add_argument("dump")
    ap.add_argument("--missing")
    a = ap.parse_args()
    index = Index(a.work)
    ours = {index.levels_of(a.export, scene, f) for scene, f in index.owner.values()}
    dump = read_dump(a.dump)
    size = index.width * index.height
    if not dump or any(len(levels) != size for _, levels in dump):
        raise SystemExit(f"{a.dump}: no frame, or frames that are not {index.width}x{index.height}")
    shown = {}                                         # frame -> milliseconds on screen
    for (stamp, levels), (after, _) in zip(dump, dump[1:]):
        shown[levels] = shown.get(levels, 0) + max(0, after - stamp)
    shown.setdefault(dump[-1][1], 0)
    total = sum(shown.values()) or 1
    found = [f for f in shown if f in ours]
    print(f"{len(dump)} frames in the dump, {len(shown)} distinct, {total / 1000:.0f} s")
    print(f"found among the extracted frames: {len(found)} of {len(shown)} distinct frames, "
          f"{100 * sum(shown[f] for f in found) / total:.1f} % of the time on screen")
    missing = sorted((f for f in shown if f not in ours), key=lambda f: -shown[f])
    if missing:
        print("not found, longest on screen first (seconds):", " ".join(f"{shown[f] / 1000:.1f}" for f in missing[:12]))
    if a.missing and missing:
        pick = missing[:24]
        data = b"".join(to_rgb(f, index.levels) for f in pick)
        ffmpeg(["-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{index.width}x{index.height}", "-i", "-", "-frames:v", "1",
                "-vf", f"scale=iw*2:ih*2:flags=neighbor,tile=4x{-(-len(pick) // 4)}:padding=4:color=0x303030", a.missing], data)


if __name__ == "__main__":
    main()
