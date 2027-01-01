#!/usr/bin/env python3
"""Write a minimal Serum v2 colourisation as a raw cROM (or a cRZ holding one).

The cROM is the source format. libserum 3.x, the one VPX 10.9 ships, no longer
loads it: it loads a .cROMc only, and crom2cromc (next to this file) makes
that .cROMc from the cROM through libserum's own authoring API:

    frames -> serum_write.py -> <rom>.cRZ or <rom>.cROM -> crom2cromc -> <rom>.cROMc

Scope, on purpose: exact-match frames only. No sprites, no backgrounds, no
dynamic zones, no colour rotations, no extra-resolution plane, and one
comparison mask that hides nothing (see iter_crom). See FORMAT.md (next to this file) for the layout and the libserum
file:line reference behind every field.

Python 3 standard library only.

Library use
-----------
    from serum_write import Frame, write_colorization

    frames = [Frame(128, 32, levels, rgb), ...]
    #   levels: bytes, width*height values 0..3, row by row, one byte per dot
    #   rgb:    bytes, width*height*3 values, R,G,B per dot, same order
    path = write_colorization("out", "mb_106b", frames)
    # -> out/mb_106b/mb_106b.cRZ, then:
    #    ./crom2cromc out/mb_106b/mb_106b.cRZ <table folder>/serum/mb_106b/mb_106b.cROMc

Command line use (reads the simple "DMDF" frame dump described below)
---------------------------------------------------------------------
    python3 serum_write.py --rom mb_106b --out out frames.dmdf

What VPX 10.9 needs on disk (plugins/serum/serum.cpp, GetColorization):
    <folder of the .vpx>/serum/<rom>/<rom>.cROMc
"""

import argparse
import os
import struct
import sys
import zipfile
import zlib
from typing import Iterable, Iterator, List, NamedTuple, Optional, Sequence

__all__ = [
    "Frame",
    "rgb888_to_rgb565",
    "rgb565_to_rgb888",
    "frame_hash",
    "crom_size",
    "iter_crom",
    "write_crom",
    "write_crz",
    "write_colorization",
    "read_frame_dump",
    "write_frame_dump",
]

# Constants of the cROM layout (libserum src/serum.h: MAX_DYNA_SETS_PER_FRAME_V2,
# LEGACY_SPRITES_PER_FRAME, MAX_COLOR_ROTATION_V2, MAX_LENGTH_COLOR_ROTATION).
MAX_DYNA_SETS_PER_FRAME_V2 = 32
SPRITES_PER_FRAME = 32
MAX_COLOR_ROTATION_V2 = 4
MAX_LENGTH_COLOR_ROTATION = 64

# Limits libserum checks (ValidateLoadedGeometry in src/serum-decode.cpp).
MAX_FRAME_WIDTH = 256
ALLOWED_HEIGHTS = (32, 64)

# The header revisions of a v2 cROM this writer knows. The value stored is
# revision * 4; each later revision appends arrays or, for 20, a header word.
HEADER_REVISIONS = (14, 15, 18, 19, 20)
# 14 is the first v2 header: the fewest arrays, and nothing this writer stores
# needs a later one.
DEFAULT_HEADER_REVISION = 14

# Settings block that may follow the last array ("SCX1", see FORMAT.md).
SETTINGS_MAGIC = b"SCX1"
SETTINGS_SCALING = 2
SETTINGS_TEXT = 1024
# How libserum derives the 64-row picture of a 32-row game: value of the
# algorithm byte (SERUM_SCALING_* in src/serum.h).
SCALING_ALGORITHMS = {"line-doubling": 1, "scale2x": 2}
MAX_TEXT_BYTES = 1 << 20  # SerumData::kMaxColorizationTextBytes (src/SerumData.h)

NO_TRIGGER = 0xFFFFFFFF
# A frame with this trigger switches libserum's "monochrome" mode on: until a
# frame without it is identified, frames it does not know are shown in greys
# instead of being ignored (MONOCHROME_TRIGGER_ID in src/serum-decode.cpp).
MONOCHROME_TRIGGER = 65432
NO_BACKGROUND = 0xFFFF
NO_MASK = 255
NO_SPRITE = 255
NOT_DYNAMIC = 255

UNKNOWN_FRAMES = ("keep", "grey")


class Frame(NamedTuple):
    """One original frame and its colours."""

    width: int
    height: int
    levels: bytes  # width*height bytes, each 0..3 (0..15 for a 16-level ROM)
    rgb: bytes  # width*height*3 bytes, R,G,B per dot


def rgb888_to_rgb565(r: int, g: int, b: int) -> int:
    """Nearest RGB565 value: R in bits 15..11, G in 10..5, B in 4..0."""
    return (((r * 31 + 127) // 255) << 11) | (((g * 63 + 127) // 255) << 5) | ((b * 31 + 127) // 255)


def rgb565_to_rgb888(value: int):
    """The 8-bit colour a RGB565 value stands for (rounded, as VPX expands it)."""
    r5, g6, b5 = (value >> 11) & 0x1F, (value >> 5) & 0x3F, value & 0x1F
    return ((r5 * 255 + 15) // 31, (g6 * 255 + 31) // 63, (b5 * 255 + 15) // 31)


def frame_hash(levels: bytes) -> int:
    """The identifier libserum computes for a frame without shape mode, with no
    mask or with a mask that hides no dot: the standard CRC-32 of the
    width*height level bytes (Crc32 and Crc32Masked in src/serum-accel-ref.cpp)."""
    return zlib.crc32(levels) & 0xFFFFFFFF


def _rgb_to_565_bytes(rgb: bytes) -> bytes:
    """width*height*3 RGB bytes -> width*height little-endian uint16."""
    r5 = bytes((v * 31 + 127) // 255 for v in range(256))
    g6 = bytes((v * 63 + 127) // 255 for v in range(256))
    r = rgb[0::3].translate(r5)
    g = rgb[1::3].translate(g6)
    b = rgb[2::3].translate(r5)
    out = bytearray(2 * len(r))
    # low byte: gggbbbbb, high byte: rrrrrggg
    out[0::2] = bytes(((gv & 0x07) << 5) | bv for gv, bv in zip(g, b))
    out[1::2] = bytes((rv << 3) | (gv >> 3) for rv, gv in zip(r, g))
    return bytes(out)


def _check_frames(frames: Sequence[Frame], nocolors: int, on_duplicate: str) -> List[Frame]:
    if not frames:
        raise ValueError("at least one frame is needed (libserum refuses a colourisation without frames)")
    if nocolors not in (4, 16):
        raise ValueError("nocolors must be 4 (2-bit ROM) or 16 (4-bit ROM)")
    if on_duplicate not in ("error", "first"):
        raise ValueError("on_duplicate must be 'error' or 'first'")
    width, height = frames[0].width, frames[0].height
    if height not in ALLOWED_HEIGHTS:
        raise ValueError("frame height must be 32 or 64, got %d" % height)
    if not 0 < width <= MAX_FRAME_WIDTH:
        raise ValueError("frame width must be 1..%d, got %d" % (MAX_FRAME_WIDTH, width))
    pixels = width * height
    allowed = bytes(range(nocolors))
    kept: List[Frame] = []
    seen = {}
    for number, frame in enumerate(frames):
        if (frame.width, frame.height) != (width, height):
            raise ValueError(
                "frame %d is %dx%d, the file is %dx%d: one file holds one geometry"
                % (number, frame.width, frame.height, width, height)
            )
        if len(frame.levels) != pixels:
            raise ValueError("frame %d: %d level bytes, expected %d" % (number, len(frame.levels), pixels))
        if len(frame.rgb) != 3 * pixels:
            raise ValueError("frame %d: %d RGB bytes, expected %d" % (number, len(frame.rgb), 3 * pixels))
        if frame.levels.translate(None, allowed):
            raise ValueError("frame %d: a level is outside 0..%d" % (number, nocolors - 1))
        levels = bytes(frame.levels)
        first = seen.get(levels)
        if first is not None:
            # Two entries with the same original frame have the same hash; libserum
            # then picks one by position relative to the last frame it matched
            # (SelectFrameIdInWrapOrder), which is not what an exact-match
            # colourisation wants.
            same_colours = _rgb_to_565_bytes(kept[first].rgb) == _rgb_to_565_bytes(frame.rgb)
            if on_duplicate == "first" or same_colours:
                continue
            raise ValueError(
                "frame %d has the same levels as frame %d but other colours; "
                "libserum cannot tell them apart (pass on_duplicate='first' to keep the first)" % (number, first)
            )
        seen[levels] = len(kept)
        kept.append(Frame(width, height, levels, bytes(frame.rgb)))
    return kept


def _extra_plane_size(width: int, height: int, header_revision: int, extra_plane: bool):
    if header_revision not in HEADER_REVISIONS:
        raise ValueError("header_revision must be one of %r" % (HEADER_REVISIONS,))
    if not extra_plane:
        return 0, 0
    # The geometry a colourisation editor declares for the other resolution:
    # twice the size for a 32-row ROM, half of it for a 64-row one.
    extra_w, extra_h = (width * 2, 64) if height == 32 else (width // 2, 32)
    if extra_w > MAX_FRAME_WIDTH:
        raise ValueError("a %dx%d frame has no valid extra plane (%d wide)" % (width, height, extra_w))
    return extra_w, extra_h


def _settings_block(scaling: Optional[str], text: Optional[str]) -> bytes:
    """The optional block after the last array: magic, payload size, payload.

    The payload starts with a uint32 saying which parts follow, in the order of
    their bits. Only two are written here: the scaling settings (bit 2) and the
    colourisation's text (bit 1024)."""
    if scaling is not None and scaling not in SCALING_ALGORITHMS:
        raise ValueError("scaling must be None or one of %r" % (sorted(SCALING_ALGORITHMS),))
    contents = 0
    parts = []
    if scaling is not None:
        contents |= SETTINGS_SCALING
        # uint8 algorithm, uint8 shadow offset mode (0 = native; shadows belong
        # to dynamic zones, which this writer does not produce)
        parts.append(struct.pack("<BB", SCALING_ALGORITHMS[scaling], 0))
    if text:
        encoded = text.encode("utf-8")
        if len(encoded) > MAX_TEXT_BYTES:
            raise ValueError("text is %d bytes, libserum accepts %d" % (len(encoded), MAX_TEXT_BYTES))
        contents |= SETTINGS_TEXT
        parts.append(struct.pack("<I", len(encoded)) + encoded)
    if not contents:
        return b""
    payload = struct.pack("<I", contents) + b"".join(parts)
    return SETTINGS_MAGIC + struct.pack("<I", len(payload)) + payload


def crom_size(width: int, height: int, nframes: int, nocolors: int = 4,
              header_revision: int = DEFAULT_HEADER_REVISION, extra_plane: bool = False,
              scaling: Optional[str] = None, text: Optional[str] = None,
              full_frame_mask: bool = True) -> int:
    """Exact size in bytes of the cROM iter_crom() produces."""
    extra_w, extra_h = _extra_plane_size(width, height, header_revision, extra_plane)
    px, pxx = width * height, extra_w * extra_h
    header = 64 + 4 + 4 * 4 + 4 + 4 + 4 + 4 + 2 + (4 if header_revision >= 20 else 0)
    per_frame = (
        4 + 1 + 1  # hashcodes, shapecompmode, compmaskID
        + 1  # isextraframe
        + 2 * px + 2 * pxx  # cframes_v2, cframes_v2_extra
        + px + pxx  # dynamasks, dynamasks_extra
        + 2 * 2 * MAX_DYNA_SETS_PER_FRAME_V2 * nocolors  # dyna4cols_v2, _extra
        + SPRITES_PER_FRAME  # framesprites
        + 1  # activeframes
        + 2 * 2 * MAX_LENGTH_COLOR_ROTATION * MAX_COLOR_ROTATION_V2  # colorrotations_v2, _extra
        + 4  # triggerIDs
        + 2 * SPRITES_PER_FRAME * 4  # framespriteBB
        + 2  # backgroundIDs
        + px + pxx  # backgroundmask, backgroundmask_extra
    )
    if header_revision >= 15:
        per_frame += 2 * (MAX_DYNA_SETS_PER_FRAME_V2 + 2 * MAX_DYNA_SETS_PER_FRAME_V2)  # dynashadows*
    masks = px if full_frame_mask else 0  # compmasks: one mask of px bytes
    return header + nframes * per_frame + masks + len(_settings_block(scaling, text))


def _repeat(value: bytes, count: int, chunk: int = 1 << 20) -> Iterator[bytes]:
    """`count` copies of `value`, a bounded number of bytes at a time."""
    total = len(value) * count
    if total == 0:
        return
    per_block = max(1, chunk // len(value))
    block = value * min(count, per_block)
    full, rest = divmod(total, len(block))
    for _ in range(full):
        yield block
    if rest:
        yield block[:rest]


def iter_crom(frames: Sequence[Frame], rom_name: str, *, nocolors: int = 4,
              header_revision: int = DEFAULT_HEADER_REVISION, extra_plane: bool = False,
              on_duplicate: str = "error", unknown_frames: str = "keep",
              scaling: Optional[str] = None, text: Optional[str] = None,
              full_frame_mask: bool = True) -> Iterator[bytes]:
    """Yield the bytes of a raw Serum v2 cROM, block after block, in file order.

    Every integer is little-endian.

    unknown_frames: what the display shows while the ROM sends frames that are
        not in the file. "keep" (libserum's default): nothing is returned for
        them, so the last coloured picture stays. "grey": every frame carries
        the monochrome trigger, and unknown frames come back in four greys.
    scaling: "line-doubling" or "scale2x" (libserum's default when None): how
        libserum derives the 64-row picture of a 32-row game.
    text: the colourisation's author, licence and terms of use; libserum keeps
        it readable at the start of the .cROMc and logs it at load.
    full_frame_mask: every frame is compared through one comparison mask that
        hides no dot. The frames identified are the same as without a mask.
        What it changes: libserum paints a stored frame again when the ROM
        comes back to it after frames it showed in greys. Without a mask it
        answers "same frame as the last one identified" and the grey picture
        stays (observed with libserum 2.8.2 and 3.0.0, see FORMAT.md).
    """
    frames = _check_frames(frames, nocolors, on_duplicate)
    if unknown_frames not in UNKNOWN_FRAMES:
        raise ValueError("unknown_frames must be one of %r" % (UNKNOWN_FRAMES,))
    name = rom_name.encode("ascii")
    if not name or len(name) > 63 or b"/" in name or b"\\" in name:
        raise ValueError("rom_name must be 1..63 ASCII characters without a path separator")
    width, height, nframes = frames[0].width, frames[0].height, len(frames)
    extra_w, extra_h = _extra_plane_size(width, height, header_revision, extra_plane)
    px, pxx = width * height, extra_w * extra_h
    settings = _settings_block(scaling, text)
    trigger = MONOCHROME_TRIGGER if unknown_frames == "grey" else NO_TRIGGER

    # --- header ---
    yield name.ljust(64, b"\0")  # char rname[64]
    yield struct.pack("<I", header_revision * 4)  # sizeheader: >= 56 means a v2 cROM
    yield struct.pack("<IIII", width, height, extra_w, extra_h)  # fwidth, fheight, fwidth_extra, fheight_extra
    yield struct.pack("<II", nframes, nocolors)  # nframes, nocolors
    yield struct.pack("<IIH", 1 if full_frame_mask else 0, 0, 0)  # ncompmasks, nsprites, nbackgrounds (uint16!)
    if header_revision >= 20:
        yield struct.pack("<i", 0)  # is256x64: only for a 256x64 ROM frame

    # --- per-frame and per-element arrays, in file order (the order of
    #     Serum_Block in src/serum.h) ---
    yield b"".join(struct.pack("<I", frame_hash(f.levels)) for f in frames)  # hashcodes
    yield from _repeat(b"\0", nframes)  # shapecompmode: 0 = compare levels, not shapes
    if full_frame_mask:
        yield from _repeat(b"\0", nframes)  # compmaskID: every frame uses mask 0
        yield from _repeat(b"\0", px)  # compmasks: mask 0, a dot is compared when its byte is 0
    else:
        yield from _repeat(bytes([NO_MASK]), nframes)  # compmaskID: 255 = no mask
        # compmasks: ncompmasks * px bytes -> none
    yield from _repeat(b"\0", nframes)  # isextraframe: 0 = no extra-resolution version
    for f in frames:  # cframes_v2: RGB565 per dot
        yield _rgb_to_565_bytes(f.rgb)
    yield from _repeat(b"\0\0", nframes * pxx)  # cframes_v2_extra (unused: isextraframe is 0)
    yield from _repeat(bytes([NOT_DYNAMIC]), nframes * px)  # dynamasks: 255 = static dot
    yield from _repeat(bytes([NOT_DYNAMIC]), nframes * pxx)  # dynamasks_extra
    yield from _repeat(b"\0\0", nframes * MAX_DYNA_SETS_PER_FRAME_V2 * nocolors)  # dyna4cols_v2
    yield from _repeat(b"\0\0", nframes * MAX_DYNA_SETS_PER_FRAME_V2 * nocolors)  # dyna4cols_v2_extra
    # isextrasprite: nsprites bytes -> none
    yield from _repeat(bytes([NO_SPRITE]), nframes * SPRITES_PER_FRAME)  # framesprites: 255 = no sprite
    # spriteoriginal, spritecolored, spritemask_extra, spritecolored_extra: nsprites elements -> none
    yield from _repeat(b"\1", nframes)  # activeframes: 1 = this frame is colourised
    yield from _repeat(b"\0\0", nframes * MAX_LENGTH_COLOR_ROTATION * MAX_COLOR_ROTATION_V2)  # colorrotations_v2
    yield from _repeat(b"\0\0", nframes * MAX_LENGTH_COLOR_ROTATION * MAX_COLOR_ROTATION_V2)  # colorrotations_v2_extra
    # spritedetdwords, spritedetdwordpos, spritedetareas: nsprites elements -> none
    yield from _repeat(struct.pack("<I", trigger), nframes)  # triggerIDs: 0xffffffff = none
    yield from _repeat(b"\0\0", nframes * SPRITES_PER_FRAME * 4)  # framespriteBB
    # isextrabackground, backgroundframes_v2, backgroundframes_v2_extra: nbackgrounds elements -> none
    yield from _repeat(struct.pack("<H", NO_BACKGROUND), nframes)  # backgroundIDs: 0xffff = none
    yield from _repeat(b"\0", nframes * px)  # backgroundmask
    yield from _repeat(b"\0", nframes * pxx)  # backgroundmask_extra
    if header_revision >= 15:
        yield from _repeat(b"\0", nframes * MAX_DYNA_SETS_PER_FRAME_V2)  # dynashadowsdir
        yield from _repeat(b"\0\0", nframes * MAX_DYNA_SETS_PER_FRAME_V2)  # dynashadowscol
        yield from _repeat(b"\0", nframes * MAX_DYNA_SETS_PER_FRAME_V2)  # dynashadowsdir_extra
        yield from _repeat(b"\0\0", nframes * MAX_DYNA_SETS_PER_FRAME_V2)  # dynashadowscol_extra
    # header_revision >= 18: dynasprite4cols, dynasprite4cols_extra, dynaspritemasks,
    #                        dynaspritemasks_extra: nsprites elements -> none
    # header_revision >= 19: sprshapemode: nsprites bytes -> none
    if settings:
        yield settings  # "SCX1" block: scaling and/or text


_CROM_OPTIONS = ("nocolors", "header_revision", "extra_plane", "scaling", "text", "full_frame_mask")


def _expected_size(frames: Sequence[Frame], options: dict) -> int:
    kept = _check_frames(frames, options.get("nocolors", 4), options.get("on_duplicate", "error"))
    sized = {key: options[key] for key in _CROM_OPTIONS if key in options}
    return crom_size(kept[0].width, kept[0].height, len(kept), **sized)


def write_crom(path: str, frames: Sequence[Frame], rom_name: str, **options) -> int:
    """Write a raw, uncompressed cROM. Returns the number of bytes written."""
    size = _expected_size(frames, options)
    written = 0
    with open(path, "wb") as out:
        for block in iter_crom(frames, rom_name, **options):
            out.write(block)
            written += len(block)
    if written != size:
        raise AssertionError("cROM size %d differs from the computed %d" % (written, size))
    return written


def write_crz(path: str, frames: Sequence[Frame], rom_name: str, **options) -> int:
    """Write a cRZ: a zip archive whose first regular entry is the cROM.
    Returns the uncompressed cROM size."""
    size = _expected_size(frames, options)
    written = 0
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        # By convention the entry is "<romname>.cRom"; readers take the first
        # regular entry whatever its name.
        with archive.open(rom_name + ".cROM", "w", force_zip64=size >= 0x7FFFFFFF) as entry:
            for block in iter_crom(frames, rom_name, **options):
                entry.write(block)
                written += len(block)
    if written != size:
        raise AssertionError("cROM size %d differs from the computed %d" % (written, size))
    return written


def write_colorization(serum_dir: str, rom_name: str, frames: Sequence[Frame], *,
                       container: str = "crz", **options) -> str:
    """Create <serum_dir>/<rom_name>/<rom_name>.cRZ (or .cROM) and return its path.

    The options are those of iter_crom(). The result is the input of
    crom2cromc; libserum 3.x itself loads neither a .cRZ nor a .cROM.

    An existing <rom_name>.cROMc in that folder is removed: it was made from an
    earlier version of the source, and a libserum that still reads a .cRZ
    (2.8.x) prefers the .cROMc to it.
    """
    if container not in ("crz", "crom"):
        raise ValueError("container must be 'crz' or 'crom'")
    folder = os.path.join(serum_dir, rom_name)
    os.makedirs(folder, exist_ok=True)
    stale = os.path.join(folder, rom_name + ".cROMc")
    if os.path.exists(stale):
        os.remove(stale)
    if container == "crz":
        path = os.path.join(folder, rom_name + ".cRZ")
        write_crz(path, frames, rom_name, **options)
    else:
        path = os.path.join(folder, rom_name + ".cROM")
        write_crom(path, frames, rom_name, **options)
    return path


# ---------------------------------------------------------------------------
# "DMDF" frame dump: a trivial container to hand frames to the command line
# and to serum_check. Not a Serum format.
#   char[4] "DMDF", uint32 version (1), uint32 width, uint32 height, uint32 nframes
#   then per frame: width*height level bytes, width*height*3 RGB bytes
# ---------------------------------------------------------------------------
_DUMP_HEADER = struct.Struct("<4sIIII")


def write_frame_dump(path: str, frames: Iterable[Frame]) -> None:
    frames = list(frames)
    if not frames:
        raise ValueError("no frame to dump")
    width, height = frames[0].width, frames[0].height
    with open(path, "wb") as out:
        out.write(_DUMP_HEADER.pack(b"DMDF", 1, width, height, len(frames)))
        for frame in frames:
            if (frame.width, frame.height) != (width, height):
                raise ValueError("a dump holds one geometry")
            out.write(frame.levels)
            out.write(frame.rgb)


def read_frame_dump(path: str) -> List[Frame]:
    with open(path, "rb") as source:
        magic, version, width, height, nframes = _DUMP_HEADER.unpack(source.read(_DUMP_HEADER.size))
        if magic != b"DMDF" or version != 1:
            raise ValueError("%s is not a DMDF version 1 dump" % path)
        pixels = width * height
        frames = []
        for number in range(nframes):
            levels, rgb = source.read(pixels), source.read(3 * pixels)
            if len(levels) != pixels or len(rgb) != 3 * pixels:
                raise ValueError("%s is truncated in frame %d" % (path, number))
            frames.append(Frame(width, height, levels, rgb))
    return frames


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Write a minimal Serum v2 colourisation (the input of crom2cromc).")
    parser.add_argument("dump", help="DMDF frame dump (see the module documentation)")
    parser.add_argument("--rom", required=True, help="ROM name, e.g. mb_106b")
    parser.add_argument("--out", required=True, help="output folder; <out>/<rom>/<rom>.cRZ is written")
    parser.add_argument("--container", choices=("crz", "crom"), default="crz")
    parser.add_argument("--header-revision", type=int, choices=HEADER_REVISIONS, default=DEFAULT_HEADER_REVISION)
    parser.add_argument("--extra-plane", action="store_true",
                        help="declare the (unused) other-resolution plane, as editors do")
    parser.add_argument("--nocolors", type=int, choices=(4, 16), default=4)
    parser.add_argument("--keep-first-duplicate", action="store_true")
    parser.add_argument("--unknown-frames", choices=UNKNOWN_FRAMES, default="keep",
                        help="keep: the last coloured picture stays; grey: unknown frames are shown in greys")
    parser.add_argument("--scaling", choices=sorted(SCALING_ALGORITHMS),
                        help="how libserum derives the 64-row picture of a 32-row game")
    parser.add_argument("--text-file", help="UTF-8 file with the author, licence and terms of use")
    parser.add_argument("--no-mask", action="store_true",
                        help="do not write the comparison mask that hides nothing (see iter_crom)")
    args = parser.parse_args(argv)
    text = None
    if args.text_file:
        with open(args.text_file, encoding="utf-8") as source:
            text = source.read()
    frames = read_frame_dump(args.dump)
    path = write_colorization(
        args.out, args.rom, frames, container=args.container, header_revision=args.header_revision,
        extra_plane=args.extra_plane, nocolors=args.nocolors, unknown_frames=args.unknown_frames,
        scaling=args.scaling, text=text, full_frame_mask=not args.no_mask,
        on_duplicate="first" if args.keep_first_duplicate else "error")
    print("%s: %d frame(s) %dx%d, %d bytes" % (path, len(frames), frames[0].width, frames[0].height,
                                              os.path.getsize(path)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
