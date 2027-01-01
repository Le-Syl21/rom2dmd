"""Shared by the colourising tools: reads the frames rom2dmd exports and the work folder's index.

Python 3 standard library only. Pictures are read and written through ffmpeg, except the
8-bit grey PNG frames of rom2dmd, which are decoded here.
"""
import json
import struct
import subprocess
import zlib


def read_gray(path):
    """An 8-bit grey PNG as (width, height, bytes)."""
    data = open(path, "rb").read()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError(f"{path}: not a PNG")
    pos, idat, width, height = 8, b"", 0, 0
    while pos < len(data):
        size, kind = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + size]
        if kind == b"IHDR":
            width, height, depth, colour = struct.unpack(">IIBB", body[:10])
            if (depth, colour) != (8, 0):
                raise ValueError(f"{path}: not an 8-bit grey PNG")
        elif kind == b"IDAT":
            idat += body
        pos += 12 + size
    raw = zlib.decompress(idat)
    out, prev = bytearray(width * height), bytearray(width)
    for y in range(height):
        kind = raw[y * (width + 1)]
        line = bytearray(raw[y * (width + 1) + 1:(y + 1) * (width + 1)])
        if kind == 1:
            for x in range(1, width):
                line[x] = (line[x] + line[x - 1]) & 255
        elif kind == 2:
            for x in range(width):
                line[x] = (line[x] + prev[x]) & 255
        elif kind == 3:
            for x in range(width):
                line[x] = (line[x] + ((line[x - 1] if x else 0) + prev[x]) // 2) & 255
        elif kind == 4:
            for x in range(width):
                a, b, c = (line[x - 1] if x else 0), prev[x], (prev[x - 1] if x else 0)
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[x] = (line[x] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        out[y * width:(y + 1) * width] = line
        prev = line
    return width, height, bytes(out)


def level_table(levels):
    """Translation table from the grey of a rom2dmd frame to its shade level (0..levels-1)."""
    return bytes(min(levels - 1, (v * (levels - 1) + 127) // 255) for v in range(256))


def grey_of(level, levels):
    """The brightness (0..255) of a shade level."""
    return round(level * 255 / (levels - 1))


class Index:
    """index.json of a work folder: the size of the display, the scenes, who owns each frame."""

    def __init__(self, work):
        data = json.load(open(f"{work}/index.json"))
        self.width, self.height, self.levels = data["width"], data["height"], data["levels"]
        self.scenes, self.owner = data["scenes"], data["owner"]
        self.table = level_table(self.levels)

    def levels_of(self, export, scene, frame):
        """The shade levels of a frame, one byte per dot, row by row."""
        width, height, grey = read_gray(f"{export}/{scene}/frames/{frame}")
        if (width, height) != (self.width, self.height):
            raise ValueError(f"{scene}/{frame}: {width}x{height}, expected {self.width}x{self.height}")
        return grey.translate(self.table)


def to_rgb(levels, count):
    """Shade levels as grey RGB bytes."""
    table = bytes(grey_of(v, count) if v < count else 0 for v in range(256))
    grey = levels.translate(table)
    out = bytearray(len(grey) * 3)
    out[0::3] = grey
    out[1::3] = grey
    out[2::3] = grey
    return bytes(out)


def ffmpeg(args, data=None):
    """Runs ffmpeg quietly and returns what it writes on its standard output."""
    return subprocess.run(["ffmpeg", "-loglevel", "error", "-y", *args], input=data, capture_output=True, check=True).stdout
