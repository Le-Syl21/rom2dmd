#!/usr/bin/env python3
"""Colours every distinct frame with an image model (Gemini "Nano Banana").

The frames are laid out on sheets, several dozen a sheet, each dot drawn as a block of
ZOOM x ZOOM pixels. A sheet is sent with a strict instruction (keep every pixel where it is,
only give colours) and the colour notes you wrote for the game. The answer is brought back to
one colour per dot.

What makes the result hold together:
- a scene that fits on one sheet is never cut: all its frames are coloured by the same call,
  which is what keeps the colours steady along an animation;
- a longer scene gets sheets of its own: the first holds frames taken evenly along the scene
  and is sent again, coloured, as the reference of the others.

usage: sheets.py WORK EXPORT --game "NAME (MAKER, YEAR)" --colours FILE [options]
  --model NAME      image model (default gemini-nano-banana-3)
  --size 1K|2K|4K   size of the image asked for (default 2K)
  --zoom N          pixels per dot (default 2: fewer smears the colours, more brings nothing)
  --per-sheet N     at most N frames a sheet (default: as many as fit)
  --jobs N          calls made at the same time (default 4)
  --only-plan       write plan.json and stop: nothing is sent

The key of the Gemini API is read from $GEMINI_API_KEY, else from ~/.config/gemini/api_key.
A sheet already answered is not sent again (its answer is kept in WORK/sheets, under a name
made from the frames it holds): after a failure, or after adding frames to the index, run the
same command again. The sheets of an earlier run stay as they are; only the frames that are on
none of them are laid out on new sheets.
"""
import argparse
import base64
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from dmd import Index, ffmpeg, grey_of

HERE = os.path.dirname(os.path.abspath(__file__))
SIDE = {"1K": 1024, "2K": 2048, "4K": 4096}
REFERENCE = ("The FIRST image is a reference: a sheet of frames of the same game, already colourised. "
             "Use exactly its colours for the same things.\n\n"
             "The SECOND image is the sheet to colourise. Output only the second sheet, colourised.\n\n")


def name_of(cells, zoom, size):
    """The name a sheet's files are kept under: it changes when the sheet holds other frames."""
    return hashlib.sha1(json.dumps([cells, zoom, size]).encode()).hexdigest()[:12]


def make_plan(index, capacity, kept):
    """The sheets of an earlier run are kept as they are; only frames on none of them are laid out."""
    known = {(scene["scene"], f) for scene in index.scenes for f in scene["new"]}
    plan = [p for p in kept if all(tuple(c) in known for c in p["cells"])]
    for n, p in enumerate(plan):                     # a reference sheet may have gone: renumber
        p["old"] = p["n"]
    renumber = {p["old"]: n for n, p in enumerate(plan)}
    for n, p in enumerate(plan):
        p["n"], p["follows"] = n, renumber.get(p["follows"]) if p["follows"] is not None else None
        del p["old"]
    placed = {tuple(c) for p in plan for c in p["cells"]}
    todo = [{"scene": s["scene"], "new": [f for f in s["new"] if (s["scene"], f) not in placed]} for s in index.scenes]
    bins = []
    small = sorted((s for s in todo if 0 < len(s["new"]) <= capacity), key=lambda s: -len(s["new"]))
    for scene in small:                              # first fit, the biggest first
        cells = [[scene["scene"], f] for f in scene["new"]]
        for b in bins:
            if len(b) + len(cells) <= capacity:
                b.extend(cells)
                break
        else:
            bins.append(cells)
    for b in bins:
        plan.append({"n": len(plan), "cells": b, "follows": None})
    for scene in todo:
        frames = scene["new"]
        if len(frames) <= capacity:
            continue
        step = len(frames) / capacity
        first = sorted({int(i * step) for i in range(capacity)})
        rest = [i for i in range(len(frames)) if i not in set(first)]
        head = len(plan)
        plan.append({"n": head, "cells": [[scene["scene"], frames[i]] for i in first], "follows": None})
        for i in range(0, len(rest), capacity):
            plan.append({"n": len(plan), "cells": [[scene["scene"], frames[j]] for j in rest[i:i + capacity]], "follows": head})
    return plan


def main():
    ap = argparse.ArgumentParser(description="Colour the distinct frames of a game with an image model.")
    ap.add_argument("work")
    ap.add_argument("export")
    ap.add_argument("--game", default="")
    ap.add_argument("--colours")
    ap.add_argument("--model", default="gemini-nano-banana-3")
    ap.add_argument("--size", choices=sorted(SIDE), default="2K")
    ap.add_argument("--zoom", type=int, default=2)
    ap.add_argument("--per-sheet", type=int, default=0)
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--only-plan", action="store_true")
    a = ap.parse_args()
    index = Index(a.work)
    W, H = index.width, index.height
    side = SIDE[a.size] // a.zoom                     # side of the sheet, in dots
    cols, rows = side // W, side // H
    if not cols or not rows:
        sys.exit(f"a {W}x{H} frame does not fit a {a.size} image at {a.zoom} pixels per dot")
    capacity = min(cols * rows, a.per_sheet or cols * rows)
    kept = json.load(open(f"{a.work}/plan.json")) if os.path.exists(f"{a.work}/plan.json") else []
    plan = make_plan(index, capacity, kept)
    for p in plan:
        p.setdefault("name", name_of(p["cells"], a.zoom, a.size))
    json.dump(plan, open(f"{a.work}/plan.json", "w"))
    print(f"{sum(len(p['cells']) for p in plan)} frames on {len(plan)} sheets of at most {capacity} "
          f"({cols} columns), {sum(1 for p in plan if p['follows'] is not None)} with a reference sheet", flush=True)
    if a.only_plan:
        return
    if not a.game or not a.colours:
        sys.exit("--game and --colours are needed to send the sheets")
    key = os.environ.get("GEMINI_API_KEY") or open(os.path.expanduser("~/.config/gemini/api_key")).read().strip()
    template = open(f"{HERE}/prompt.txt").read()
    colours = open(a.colours).read().strip()
    os.makedirs(f"{a.work}/sheets", exist_ok=True)
    grey = bytes(grey_of(v, index.levels) if v < index.levels else 0 for v in range(256))

    def build(p):
        sheet = bytearray(side * side)
        for k, (scene, f) in enumerate(p["cells"]):
            dots = index.levels_of(a.export, scene, f).translate(grey)
            cx, cy = (k % cols) * W, (k // cols) * H
            for y in range(H):
                sheet[(cy + y) * side + cx:(cy + y) * side + cx + W] = dots[y * W:(y + 1) * W]
        path = f"{a.work}/sheets/{p['name']}-in.png"
        ffmpeg(["-f", "rawvideo", "-pix_fmt", "gray", "-s", f"{side}x{side}", "-i", "-",
                "-vf", f"scale=iw*{a.zoom}:ih*{a.zoom}:flags=neighbor", path], bytes(sheet))
        return path

    def call(p, reference):
        out = f"{a.work}/sheets/{p['name']}-out.bin"
        if os.path.exists(out):
            return out, None
        text = template.format(N=len(p["cells"]), GAME=a.game, COLS=cols, ROWS=rows, W=W, H=H,
                               ZOOM=a.zoom, LEVELS=index.levels, COLOURS=colours)
        parts = [{"text": (REFERENCE if reference else "") + text}]
        for image in ([reference] if reference else []) + [build(p)]:
            data = open(image, "rb").read()
            mime = "image/png" if data[:4] == b"\x89PNG" else "image/jpeg"
            parts.append({"inline_data": {"mime_type": mime, "data": base64.b64encode(data).decode()}})
        config = {"responseModalities": ["IMAGE"], "imageConfig": {"aspectRatio": "1:1", "imageSize": a.size},
                  "thinkingConfig": {"thinkingLevel": "minimal"}}
        request = urllib.request.Request(
            f"https://generativelanguage.googleapis.com/v1beta/models/{a.model}:generateContent",
            data=json.dumps({"contents": [{"parts": parts}], "generationConfig": config}).encode(),
            headers={"Content-Type": "application/json", "x-goog-api-key": key})
        last = ""
        for attempt in range(6):
            try:
                answer = json.load(urllib.request.urlopen(request, timeout=600))
                raw = None
                for candidate in answer.get("candidates", []):
                    for part in candidate.get("content", {}).get("parts", []):
                        if "inlineData" in part:
                            raw = base64.b64decode(part["inlineData"]["data"])
                if raw:
                    open(out + ".tmp", "wb").write(raw)
                    os.replace(out + ".tmp", out)
                    return out, answer.get("usageMetadata", {})
                last = "no image in the answer: " + json.dumps(answer)[:300]
            except urllib.error.HTTPError as error:
                last = f"HTTP {error.code}: {error.read().decode()[:300]}"
                if error.code not in (429, 500, 503):
                    break
            except Exception as error:               # a network hiccup
                last = repr(error)[:300]
            time.sleep(8 * (attempt + 1))
        return None, last

    def dots(p, out):
        got = ffmpeg(["-i", out, "-vf", f"scale={side}:{side}:flags=area", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"])
        for k, (scene, f) in enumerate(p["cells"]):
            cx, cy = (k % cols) * W, (k // cols) * H
            one = bytearray()
            for y in range(H):
                one += got[3 * ((cy + y) * side + cx):3 * ((cy + y) * side + cx + W)]
            os.makedirs(f"{a.work}/dots/{scene}", exist_ok=True)
            open(f"{a.work}/dots/{scene}/{f}.rgb", "wb").write(one)

    done = {}

    def work(p):
        reference = None
        if p["follows"] is not None:
            for _ in range(1800):                     # its reference sheet, for half an hour at most
                if p["follows"] in done:
                    break
                time.sleep(1)
            reference = done.get(p["follows"])
        start = time.time()
        try:
            out, info = call(p, reference)
        except Exception as error:                    # never leave the sheets that follow waiting
            out, info = None, repr(error)[:300]
        done[p["n"]] = out
        if out is None:
            return f"sheet {p['n']:03d} FAILED: {info}"
        dots(p, out)
        use = info or {}
        return (f"sheet {p['n']:03d} ok, {len(p['cells'])} frames{' (with reference)' if reference else ''}, tokens in "
                f"{use.get('promptTokenCount', '-')} image {use.get('candidatesTokenCount', '-')} "
                f"thinking {use.get('thoughtsTokenCount', '-')}, {time.time() - start:.0f} s")

    failed = 0
    with ThreadPoolExecutor(a.jobs) as pool:
        for line in pool.map(work, plan):
            failed += "FAILED" in line
            print(line, flush=True)
    print(f"{len(plan) - failed} sheets done, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
