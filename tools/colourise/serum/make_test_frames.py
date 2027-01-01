#!/usr/bin/env python3
"""Synthetic frames for the proof. Nothing here comes from a real game or from
an existing colourisation: levels and colours are pseudo-random (fixed seeds).

    python3 make_test_frames.py <output folder>

Writes, for a 128x32 and a 192x64 display:
    frames<W>.dmdf    the frames stored in the colourisation
    unknown<W>.dmdf   frames that are NOT stored
and one source colourisation per test case:
    <case>/source/<rom>/<rom>.cRZ       (the input of crom2cromc)
run_proof.sh then makes <case>/serum/<rom>/<rom>.cROMc from it, <case>
standing for the folder of the table.
"""

import os
import random
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from serum_write import Frame, write_colorization, write_frame_dump  # noqa: E402

FRAME_COUNT = 24


def random_bytes(rnd, count, below):
    return bytes(rnd.randrange(below) for _ in range(count))


def synthetic_frames(width, height, count, seed):
    """`count` stored frames and 2 frames that are not stored."""
    rnd = random.Random(seed)
    pixels = width * height
    frames = []
    # 0: every dot off, painted black: the blank display.
    frames.append(Frame(width, height, bytes(pixels), bytes(3 * pixels)))
    # 1: every dot fully lit, random colours.
    frames.append(Frame(width, height, bytes([3]) * pixels, random_bytes(rnd, 3 * pixels, 256)))
    # Random levels and random colours.
    while len(frames) < count - 3:
        frames.append(Frame(width, height, random_bytes(rnd, pixels, 4), random_bytes(rnd, 3 * pixels, 256)))
    # Frame 2 with ONE dot one level different, and other colours: an exact
    # match has to tell the two apart.
    levels = bytearray(frames[2].levels)
    dot = rnd.randrange(pixels)
    levels[dot] = (levels[dot] + 1) % 4
    frames.append(Frame(width, height, bytes(levels), random_bytes(rnd, 3 * pixels, 256)))
    # Two different frames painted with the same colours: libserum reports the
    # second as "same picture" when it follows the first.
    shared = random_bytes(rnd, 3 * pixels, 256)
    frames.append(Frame(width, height, random_bytes(rnd, pixels, 4), shared))
    frames.append(Frame(width, height, random_bytes(rnd, pixels, 4), shared))
    assert len(frames) == count

    # Not stored: frame 2 with another single dot changed (what a score digit
    # does to a frame), and an unrelated random frame.
    levels = bytearray(frames[2].levels)
    other = (dot + 1 + rnd.randrange(pixels - 1)) % pixels
    levels[other] = (levels[other] + 2) % 4
    unknown = [
        Frame(width, height, bytes(levels), bytes(3 * pixels)),
        Frame(width, height, random_bytes(rnd, pixels, 4), bytes(3 * pixels)),
    ]
    return frames, unknown


TEXT = "Synthetic test colourisation\nNo rights reserved\n"

# case name, width, height, options of serum_write
CASES = [
    ("vpx128", 128, 32, {}),  # the default output: cRZ, header revision 14, no extra plane
    ("vpx192", 192, 64, {}),
    ("rev20_128", 128, 32, {"header_revision": 20}),  # the newest header this writer knows
    ("rev20_192", 192, 64, {"header_revision": 20}),
    ("extra128", 128, 32, {"extra_plane": True}),  # other-resolution plane declared, unused
    ("extra192", 192, 64, {"extra_plane": True}),
    ("crom128", 128, 32, {"container": "crom"}),  # bare cROM instead of a cRZ
    ("double128", 128, 32, {"scaling": "line-doubling"}),  # settings block: plain dot doubling
    ("scale2x128", 128, 32, {"scaling": "scale2x", "text": TEXT}),  # settings block: both parts
    ("grey128", 128, 32, {"unknown_frames": "grey"}),  # unknown frames shown in greys
    ("grey192", 192, 64, {"unknown_frames": "grey", "text": TEXT}),
    ("bare128", 128, 32, {"full_frame_mask": False}),  # no comparison mask at all
    ("bare192", 192, 64, {"full_frame_mask": False, "unknown_frames": "grey"}),
]


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    out = sys.argv[1]
    os.makedirs(out, exist_ok=True)
    stored = {}
    for width, height, seed in ((128, 32, 20270101), (192, 64, 20270102)):
        frames, unknown = synthetic_frames(width, height, FRAME_COUNT, seed)
        write_frame_dump(os.path.join(out, "frames%d.dmdf" % width), frames)
        write_frame_dump(os.path.join(out, "unknown%d.dmdf" % width), unknown)
        stored[(width, height)] = frames
    for name, width, height, options in CASES:
        rom = "synth%d" % width
        path = write_colorization(os.path.join(out, name, "source"), rom, stored[(width, height)], **options)
        print("%-10s %s (%d bytes)" % (name, path, os.path.getsize(path)))


if __name__ == "__main__":
    main()
