# Serum colourisation for VPX 10.9 (libserum 3.0.0)

What this describes: the simplest Serum file that makes VPX 10.9 show a
full-colour picture for every original frame it is given an exact copy of,
and how to make that file from frames.

VPX 10.9 (vpinball/vpinball, master `dfe4e63a8` of 2027-01-01) pins libserum `244096ecb8fa694befbe139cee3b32934cab79cd`, which is
libserum 3.0.0. That library loads one kind of file only, a `<rom>.cROMc`,
and the only way to make one is the library's own authoring API. So the chain
is:

```
frames -> serum_write.py -> <rom>.cRZ (a zip holding a raw cROM)
       -> crom2cromc (libserum 3.0.0, Serum_ConcentrateFromSource) -> <rom>.cROMc
```

References. `decode:N` stands for `libserum3/src/serum-decode.cpp:N`; other
libserum files are named in full, relative to `libserum3/` (a checkout of the
commit above). `serum.cpp:N` stands for `plugins/serum/serum.cpp:N` in the VPX
repository at master `dfe4e63a8`.
Other VPX files are named in full, relative to the VPX repository.

Read or run. Everything in sections 1 to 8 was read in the code and then
exercised by `run_proof.sh` (section 11) unless a one-off run is mentioned,
except where section 10 says otherwise. The VPX plugin was read, not run. No
existing colourisation file was opened: the layout comes from the code alone.

## 1. What libserum 3.0.0 loads

`Serum_Load(altcolorpath, romname, flags)` looks for
`<altcolorpath>/<romname>/<romname>.cROMc`, the name matched without regard to
case, and for nothing else (`decode:4435-4455`, `decode:1824`). When there is
none it logs, for a `<romname>.cROM` or `<romname>.cRZ` it finds there,
`... is not loaded: only a .cROMc is, as the colorization's author provides it`
and returns NULL (`decode:4499-4516`; observed). It reads no `scaling.txt` and
no `*.pup.csv`, and writes no file (`decode:4446-4447`, `AGENTS.md:248-254`;
observed: the folder holds the `.cROMc` alone after the proof). Serum v1 is
gone: `Serum_Colorize()` only handles v2 (`decode:8298-8308`).

| File | What it is | libserum 2.8.2 | libserum 3.0.0 |
|---|---|---|---|
| `<rom>.cROM` | raw, uncompressed binary of section 2 | loaded | **refused** |
| `<rom>.cRZ` | zip archive holding one cROM | loaded, converted to `.cROMc` | **refused** |
| `<rom>.cROMc` | libserum's own serialised state | loaded | loaded |

**The `.cROMc`.** Magic `CROM` (4 bytes), `uint16` version, then for a version
above 9 a `uint32` length and that many bytes of readable text (the
colourisation's author, licence and terms), then `uint32` uncompressed size,
then a zlib stream of a cereal "portable binary" archive of the whole
`SerumData` object (`src/SerumData.cpp:1037-1062`). It holds packed vectors and
lookup tables the library derives, so it is not something to write by hand.
libserum 3.0.0 writes version 23 (`src/serum-version.h:6`) and reads versions
5, 7, 8, 9 and 23; versions below 5, 6, 10 to 22 and above 23 are refused
(`src/SerumData.cpp:1106-1141`). Version 9 is the newest one libserum 2.8.2
writes (`src/serum-version.h:7-10`).

**How a colourisation gets in: the authoring API.** libserum has no reader for
a cROM or a cRZ any more (`AGENTS.md:296-301`). A tool fills a
`Serum_Colorization_Source` with what a cROM header says and a `fill()`
callback; libserum asks for every element of every block, in the order of the
blocks (`src/serum.h:13-92`, `decode:4144-4159`, `decode:4166-4337`), then:

- `Serum_LoadFromSource(source, csvPath, flags)` loads it in memory
  (`src/serum-decode.h:44-62`, `decode:4695-4711`);
- `Serum_ConcentrateFromSource(source, cromcPath)` writes its `.cROMc`, not
  signed (`src/serum-decode.h:64-75`, `decode:4716-4754`, `decode:3798-3812`).

`crom2cromc.cpp` is such a tool for a cROM on disk. The source "has the values
of a cROM of header revision 21 and format version 1" (`AGENTS.md:307-308`,
`decode:4640-4693`), which differs from the revision-14 cROM `serum_write.py`
writes in two ways, both handled in `crom2cromc.cpp` (the Python writer was
left alone):

- the sprites of a frame are 16-bit IDs, 0xFFFF for none, where the cROM has
  8-bit IDs with 255 for none (`src/serum.h:33`, `src/serum.h:372-377`):
  widened in `fill()`;
- every block is asked for, also those a revision-14 file does not have (the
  shadow blocks and the sprite blocks of revisions 15, 18 and 19): libserum
  hands each element over zeroed (`decode:4153`), and `crom2cromc` leaves it
  so, or writes 255 for the two "dynamic sprite mask" blocks, the value
  libserum's own tables start with (`src/SerumData.cpp:110-113`).

libserum's own tests do the same thing to load their test cROMs
(`tests/unit_tests.cpp:2211-2352`); `crom2cromc.cpp` follows that helper and
adds the header revisions before 20, the cRZ container and error reports.

**An unsigned `.cROMc` loads 30 seconds late.** `Serum_Load()` checks the
signature of the file after loading it. For a file of the current version (23)
without a signature it logs
`The colorization is not signed: loading it takes 30 seconds longer` and
sleeps 30 s before it returns (`decode:4530-4539`, `decode:618-630`,
`AGENTS.md:1598-1604`). The 30 s is a build option,
`SERUM_UNSIGNED_LOAD_DELAY_MS`, documented as "An authoring tool that loads
cROMc files only to test them may build with 0" (`CMakeLists.txt:9-12`,
`CMakeLists.txt:115`). VPX builds libserum without setting it
(`platforms/linux-x64/external.sh:341-348`; no file of the VPX repository
names the option), so the VPX library has the 30 s. Observed with a library
built with VPX's options: `Serum_Load` took 30.00 s, 30.01 s and 30.30 s for
our three files (24 frames of 128x32, 24 of 192x64, 4429 of 192x64), against
0.00 s, 0.01 s and 0.30 s for such files with the delay built out.
The README does not mention the delay; it says of an unsigned file "nothing is
shown, the log says so" (`README.md:104`). See section 6.

A signed file does not wait. Signing needs an author's key and a certificate issued by the holders
of libserum's root keys (`README.md:95-112`); nothing here signs.

## 2. Layout of the v2 cROM written by serum_write.py

All integers are little-endian. There is no padding and no offset table: the
blocks follow each other in a fixed order, the order of `Serum_Block`
(`src/serum.h:20-62`), and each one always occupies
`count x element size` bytes whatever it contains. libserum 3.0.0 has no code
that reads this file; the layout below is the one libserum 2.8.2 reads, the
one libserum 3.0.0's tests build (`tests/unit_tests.cpp:2231-2336`) and the
one `AGENTS.md:449-464` describes for the header.

Notation: `W` x `H` = size of the ROM frame, `P = W*H`; `Wx` x `Hx` = size of
the extra-resolution plane, `Px = Wx*Hx` (0 when there is none); `F` = number
of frames; `C` = `nocolors`; `S` = sprites; `B` = backgrounds; `M` = comparison
masks. Here `S = B = 0` and `M = 1` (0 with `--no-mask`).

### 2.1 Header

| # | Field | Type | Value written | Field of `Serum_Colorization_Source` |
|---|---|---|---|---|
| 1 | `rname` | `char[64]` | ROM name, zero-padded | `romName` |
| 2 | `sizeheader` | `uint32` | `14*4 = 56`: a revision marker, not an offset. 56 and above is a v2 cROM; 60, 72, 76, 80 and 84 add what is marked 15, 18, 19, 20 and 21 below | (not handed over) |
| 3 | `fwidth` | `uint32` | `W` (1..256) | `width` |
| 4 | `fheight` | `uint32` | `H`: 32 or 64 | `height` |
| 5 | `fwidth_extra` | `uint32` | 0 = no extra plane | `widthExtra` |
| 6 | `fheight_extra` | `uint32` | 0 (otherwise 32 or 64) | `heightExtra` |
| 7 | `nframes` | `uint32` | `F`, not 0 | `frames` |
| 8 | `nocolors` | `uint32` | 4 for a 4-level ROM (16 for a 16-level one) | `colors` |
| 9 | `ncompmasks` | `uint32` | 1 (0 with `--no-mask`) | `comparisonMasks` |
| 10 | `nsprites` | `uint32` | 0 | `sprites` |
| 11 | `nbackgrounds` | **`uint16`** | 0 | `backgrounds` |
| 12 | `is256x64` | `int32` | **revision 20 and later only**; 0 | `is256x64` |
| 13 | `formatVersion` | `uint32` | revision 21 and later only; not written | (1 for a source) |
| 14 | `spritesPerFrame` | `uint32` | revision 21 with format version 1 only; not written | `spritesPerFrame` (32 for a cROM without it) |

The header of a revision-14 file is 64 + 4 + 16 + 8 + 8 + 2 = 102 bytes; 106
with revision 20. What libserum checks when the source is handed over: frames
and colours not 0, width 1..256, height 32 or 64, an extra plane of the same
kind or none, sprites per frame 1..128 (`decode:4658-4676`,
`decode:1772-1815`, `decode:365-366`).

### 2.2 Blocks, in file order

"Written" is what `serum_write.py` writes. `decode` is the line where
libserum asks for the block.

| # | Block (`SERUM_BLOCK_...`) | Type | Values per element | Count | Written | decode |
|---|---|---|---|---|---|---|
| 1 | `FRAME_HASH` | `uint32` | 1 | F | the CRC-32 of the frame (section 3) | 4169 |
| 2 | `FRAME_SHAPE_MODE` | `uint8` | 1 | F | 0 = compare levels | 4171 |
| 3 | `FRAME_MASK_ID` | `uint8` | 1 | F | 0 = mask 0 (255 = no mask with `--no-mask`) | 4173 |
| 4 | `COMPARISON_MASK` | `uint8` | P | M | one mask, every byte 0 = every dot compared | 4175 |
| 5 | `FRAME_HAS_EXTRA` | `uint8` | 1 | F | 0 | 4177 |
| 6 | `FRAME_COLORS` | `uint16` | P | F | the colours (section 4) | 4188 |
| 7 | `FRAME_COLORS_EXTRA` | `uint16` | Px | F | 0 | 4190 |
| 8 | `FRAME_DYNAMIC_MASK` | `uint8` | P | F | **255** = dot is not dynamic | 4193 |
| 9 | `FRAME_DYNAMIC_MASK_EXTRA` | `uint8` | Px | F | 255 | 4195 |
| 10 | `FRAME_DYNAMIC_COLORS` | `uint16` | 32*C | F | 0 | 4198 |
| 11 | `FRAME_DYNAMIC_COLORS_EXTRA` | `uint16` | 32*C | F | 0 | 4201 |
| 12 | `SPRITE_HAS_EXTRA` | `uint8` | 1 | S | none | 4205 |
| 13 | `FRAME_SPRITES` | `uint8` in the cROM, `uint16` for libserum | 32 | F | **255** = no sprite (handed over as 0xFFFF) | 4209 |
| 14 | `SPRITE_ORIGINAL` | `uint8` | 256*64 | S | none | 4217 |
| 15 | `SPRITE_COLORS` | `uint16` | 256*64 | S | none | 4219 |
| 16 | `SPRITE_MASK_EXTRA` | `uint8` | 256*64 | S | none | 4221 |
| 17 | `SPRITE_COLORS_EXTRA` | `uint16` | 256*64 | S | none | 4224 |
| 18 | `FRAME_ACTIVE` | `uint8` | 1 | F | **1** = frame is colourised | 4227 |
| 19 | `FRAME_ROTATIONS` | `uint16` | 64*4 | F | 0 = no colour rotation | 4229 |
| 20 | `FRAME_ROTATIONS_EXTRA` | `uint16` | 64*4 | F | 0 | 4232 |
| 21 | `SPRITE_DETECTION_DWORDS` | `uint32` | 4 | S | none | 4236 |
| 22 | `SPRITE_DETECTION_POSITIONS` | `uint16` | 4 | S | none | 4238 |
| 23 | `SPRITE_DETECTION_AREAS` | `uint16` | 16 | S | none | 4241 |
| 24 | `FRAME_TRIGGER` | `uint32` | 1 | F | **0xFFFFFFFF** = none (65432 with `--unknown-frames grey`, section 5) | 4243 |
| 25 | `FRAME_SPRITE_BOUNDS` | `uint16` | 32*4 | F | 0 | 4245 |
| 26 | `BACKGROUND_HAS_EXTRA` | `uint8` | 1 | B | none | 4248 |
| 27 | `BACKGROUND_COLORS` | `uint16` | P | B | none | 4251 |
| 28 | `BACKGROUND_COLORS_EXTRA` | `uint16` | Px | B | none | 4254 |
| 29 | `FRAME_BACKGROUND_ID` | `uint16` | 1 | F | **0xFFFF** = no background | 4258 |
| 30 | `FRAME_BACKGROUND_MASK` | `uint8` | P | F | 0 | 4260 |
| 31 | `FRAME_BACKGROUND_MASK_EXTRA` | `uint8` | Px | F | 0 | 4263 |
| 32 | `FRAME_SHADOW_DIRECTIONS` | `uint8` | 32 | F | 0, **revision 15 and later only** | 4269 |
| 33 | `FRAME_SHADOW_COLORS` | `uint16` | 32 | F | 0, revision 15+ | 4271 |
| 34 | `FRAME_SHADOW_DIRECTIONS_EXTRA` | `uint8` | 32 | F | 0, revision 15+ | 4273 |
| 35 | `FRAME_SHADOW_COLORS_EXTRA` | `uint16` | 32 | F | 0, revision 15+ | 4276 |
| 36 | `SPRITE_DYNAMIC_COLORS` | `uint16` | 9*C | S | none, revision 18+ | 4287 |
| 37 | `SPRITE_DYNAMIC_COLORS_EXTRA` | `uint16` | 9*C | S | none, revision 18+ | 4290 |
| 38 | `SPRITE_DYNAMIC_MASK` | `uint8` | 256*64 | S | none, revision 18+ | 4294 |
| 39 | `SPRITE_DYNAMIC_MASK_EXTRA` | `uint8` | 256*64 | S | none, revision 18+ | 4296 |
| 40 | `SPRITE_SHAPE_MODE` | `uint8` | 1 | S | none, revision 19+ | 4311 |
| 41 | settings block | | | | only with `--scaling` or `--text-file` (2.3) | 4685-4691 |

The values that mean "nothing" are libserum's own (`src/SerumData.cpp:52-114`).

Size of the file written by default (revision 14, one mask, no extra plane,
C = 4): `102 + P + F * (4P + 1838)` bytes, that is 18 222 bytes per 128x32
frame and 50 990 per 192x64 frame before zip compression (`crom_size()` in
`serum_write.py` gives the exact figure for every option). Only the colours
and the hashes are real data; the rest is constant and compresses to almost
nothing.

Which revision to write. Nothing here needs more than revision 14, and the
`.cROMc` made from revisions 14, 15, 18, 19, 20 and 21 colours the same (14
and 20 in the proof, the others in one-off runs; the revision-21 file was
built by hand for the test, `serum_write.py` does not write it).

### 2.3 Settings block

Optional, after the last block: magic `SCX1`, `uint32` payload size, then the
payload, which starts with a `uint32` saying which parts follow, in the order
of their bits (`decode:2026-2099`). `crom2cromc` hands the payload over as it
is (`Serum_Colorization_Source::settings`); libserum refuses a malformed one
(`decode:4685-4691`). `serum_write.py` writes two parts at most:

- bit 2, scaling: `uint8` algorithm (1 = line doubling, 2 = Scale2x,
  `src/serum.h:157-174`), `uint8` shadow offset mode (0)
  (`decode:2149-2161`);
- bit 1024, text: `uint32` byte count and UTF-8 text, at most 1 MiB
  (`decode:2367-2375`, `src/SerumData.h:336`). libserum stores it readable at
  the start of the `.cROMc`, logs it line by line at every load and returns it
  from `Serum_GetColorizationText()` (observed).

The other parts (scenes, lights, DOF events, triggers per frame, sprite
offsets, notice frame and so on) are described at `decode:2026-2086` and are
not written here.

## 3. How a frame is identified

- The ROM frame handed to `Serum_Colorize()` is `W*H` bytes, one byte per dot,
  row by row, each byte the brightness level (0..3 for a 4-level ROM).
- With `shapecompmode = 0` the identifier is the standard CRC-32 (Python's
  `zlib.crc32`) of the bytes whose mask byte is 0, or of all of them without a
  mask: so the mask written here, all zeros, gives the plain CRC-32 of the
  frame (`decode:2013-2024`, `src/serum-accel-ref.cpp:43-48`,
  `src/serum-accel-ref.cpp:60-66`). Shape mode turns every level above 1 into
  1 first (`src/serum-accel-ref.cpp:50-58`).
- At load the frames are grouped by (mask, shape) and a table
  `(mask, shape, hash) -> frame numbers` is built (`decode:4922`). For each
  incoming frame one CRC is computed per distinct (mask, shape) pair of the
  file and looked up (`decode:5218-5257`). Our file has a single pair, so
  identification costs one CRC and one lookup whatever the number of frames
  (observed: 0.33 ms per frame with 4429 frames of 192x64, rendering and the
  comparisons of `serum_check` included).
- Two stored frames with the same hash: the one whose number comes first at or
  after the last frame found is taken, wrapping round (`decode:502`).
  `serum_write.py` refuses such duplicates unless told to keep the first.
- No match returns `IDENTIFY_NO_FRAME` (0xFFFFFFFF, `src/serum.h:393-395`).
- "Same frame" has two sources. Without a mask, the frame number found last
  found again with an unchanged full CRC returns `IDENTIFY_SAME_FRAME`
  (0xFFFFFFFE) before anything is painted (`decode:527-586`, `decode:7180-7204`).
  With a mask the frame is painted, and `IDENTIFY_SAME_FRAME` is returned when
  the finished picture is the one libserum reported last and nothing else was
  put on the display since (`decode:7671-7700`, `decode:6985`). The difference
  matters after a frame shown in greys: see section 5.

## 4. How colours are stored and returned

- Serum v2 has **no palette**: `FRAME_COLORS` holds one RGB565 value per dot
  of each frame, `P` values per frame, row by row (`decode:5923`). RGB565 =
  red in bits 15..11, green in 10..5, blue in 4..0.
- 32-row ROM (`H = 32`): the colours go to `frame32`, `width32 = W`
  (`decode:5937-5941`). When a 64-row output is also requested, which the VPX
  plugin does, libserum itself derives a `2W x 64` picture into `frame64` and
  sets `width64 = 2W` (`decode:2491-2500`, `decode:3142`). The default
  algorithm is libserum's Scale2x variant, which smooths edges: in the proof
  the derived picture differed from plain dot doubling in 290 dots over 71
  frames of random colours. With `--scaling line-doubling` it is exact
  doubling (71 of 71 identical), and `Serum_GetScalingAlgorithm()` returns 1
  instead of 2. The choice is stored in the `.cROMc`; `scaling.txt` is not
  read any more.
- 64-row ROM (`H = 64`, e.g. 192x64): the colours go to `frame64`,
  `width64 = W` (`decode:5945-5949`). Nothing is scaled down; `width32` stays
  0 (observed), so only the 192x64 picture is published.
- The extra-resolution plane is optional and unused here
  (`FRAME_HAS_EXTRA = 0`). Declaring it anyway (`2W x 64` for a 32-row ROM,
  `W/2 x 32` for a 64-row one) only makes the source bigger; it colours the
  same (proof, cases `extra128` and `extra192`).
- Every colour comes back exactly as written. The only loss is the rounding of
  8-bit channels to RGB565 done by `serum_write.py`.

## 5. Frames the file does not know

**Default: the last coloured picture stays.** `Serum_Colorize()` returns
`IDENTIFY_NO_FRAME` with `frameID = 0xFFFFFFFF` and leaves its output buffers
alone (`decode:7711-7729`, `decode:7853`; observed). The VPX plugin then
publishes nothing (`serum.cpp:537-538`), so the display keeps the last
coloured picture for as long as the ROM shows frames that are not in the file.
Both settings that change this are 0 by default, in libserum
(`decode:750-751`) and in the plugin (`serum.cpp:60-63`).

**The "monochrome fallback": the unknown frame in greys.** libserum paints the
unknown frame itself in four greys, 0x0000, 0x528A, 0xA514, 0xFFFF
(`decode:370-375`, 16 greys for a 16-level ROM), returns 0 and sets
`frameID = 0xFFFFFFFD` (`decode:7725-7847`), and the plugin publishes it like
any frame. This happens when one of these holds (`decode:7725-7729`):

1. the frame identified last carries the trigger 65432 (`decode:77`,
   `decode:7110-7127`, `README.md:114-130`): the choice of the colourisation.
   `serum_write.py --unknown-frames grey` gives it to every frame. The trigger
   is not reported to the host: `triggerID` stays 0xFFFFFFFF and `ntriggers`
   0 (`src/SerumData.cpp:310-322`; observed). Trigger 65431 does the same with
   a palette taken from the frame's dynamic colours instead of the greys; not
   used here;
2. the plugin setting `MaximumUnknownFramesToSkip` is not 0 and that many
   unknown frames came in a row, or `IgnoreUnknownFramesTimeout` is not 0 and
   unknown frames have been coming for that many milliseconds
   (`serum.cpp:60-63`, `serum.cpp:305-306`; both observed, with 1 frame and
   with 30 ms);
3. libserum runs on a Raspberry Pi, its "real machine" (`decode:1737-1750`,
   `decode:4545-4548`): not a PC running VPX.

For a 32-row game the 64-row picture of a grey frame is derived like that of a
coloured one (`decode:7821-7832`).

**Back to a stored frame after greys: why the file has a mask.** Observed with
libserum 2.8.2 and 3.0.0, on files without a comparison mask: the ROM shows
stored frame A, then an unknown frame (painted in greys), then A again.
libserum answers `IDENTIFY_SAME_FRAME` for the second A, because A is the
frame it identified last (section 3), the plugin publishes nothing, and the
grey picture stays until a different stored frame comes. With the mask that
hides nothing, A is painted again and published (proof, every case but
`bare128` and `bare192`, which show the grey picture staying). This is why
`serum_write.py` writes that mask by default; the frames identified are the
same with and without it.

## 6. An unsigned file: what libserum says, does and draws

Observed with the files made here, all unsigned, with the library built as
VPX builds it:

- the log: `The colorization is not signed: its author cannot be confirmed`,
  then `The colorization is not signed: loading it takes 30 seconds longer`
  (`decode:8127-8146`, `decode:4533-4539`);
- `Serum_Load()` returns 30 s later than it otherwise would (section 1);
- `Serum_GetAuthenticity()` returns true with
  `status = SERUM_AUTHENTICITY_UNSIGNED` (0) and empty `identity`, `name` and
  `reason` (`decode:8170-8177`, `src/serum.h:239-255`);
- **nothing is drawn on the picture.** Every dot of every published frame
  equals the colour written, from the first frame after the load on (13 286
  presentations of 4429 frames, and the synthetic cases). By the code, a
  notice is shown only for a file whose signature says it was modified
  (`decode:7910-7913`): the colourisation's notice frame or the words
  "COLORIZATION MODIFIED", for 10 s at the start and 5 s every 5 to 10 minutes
  (`decode:7856-7869`). That case was not produced here.

The VPX plugin calls neither `Serum_GetAuthenticity()` nor
`Serum_GetColorizationText()`; it forwards libserum's log lines to the VPX log
(`serum.cpp:914`).

## 7. The VPX 10.9 plugin (read, not run)

- **Enabled by** `Plugin.Serum` / `Enable`, default true
  (`src/core/Settings_properties.inl:1505`, `src/core/player.cpp:265-283`).
- **Where it looks** (`serum.cpp:740-794`), `<ns>` being the controller's
  namespace (`pinmame`) and names matched without regard to case; only
  `<rom>.cROMc` counts:
  1. `<folder of the table>/serum/<ns>/<rom>/<rom>.cROMc`
  2. `<folder of the table>/serum/<rom>/<rom>.cROMc`
  3. `<folder of the table>/pinmame/altcolor/<rom>/<rom>.cROMc` (PinMAME only)
  4. `<SerumPath setting>/<ns>/<rom>/<rom>.cROMc`
  5. `<SerumPath setting>/<rom>/<rom>.cROMc`

  A `<rom>.cRZ` or `<rom>.cROM` found instead only gets a warning in the log:
  `... is not loaded: Serum colorizations are loaded from a .cROMc only. Ask
  the colorization's author for its .cROMc.`
- **Load**: when the controller starts, inside the controller-change callback,
  `Serum_Load(folder, rom, FLAG_REQUEST_32P_FRAMES | FLAG_REQUEST_64P_FRAMES)`
  (`serum.cpp:820-867`, `serum.cpp:291`, `serum.cpp:168-176`), then the
  settings of section 5 and the trigger switch (`serum.cpp:301-307`). The call
  is synchronous, so the 30 s of an unsigned file are spent inside that
  callback; what VPX shows meanwhile was not observed.
- **What it hands to libserum**: the controller's "identify frame" of a DMD at
  least 128 wide (`serum.cpp:408`, `serum.cpp:513`), one byte per dot, polled
  every 16.666 ms by default and passed on when its frame number changed
  (`serum.cpp:90-92`, `serum.cpp:520-522`). A 192x64 frame is passed as it is.
  A 128x16 frame is always padded to 128x32, 8 blank rows above and below
  (`serum.cpp:529-534`); frames for such a game have to be padded the same way
  before they are given to `serum_write.py`.
- **What it does with the answer**: nothing on `IDENTIFY_NO_FRAME` and
  `IDENTIFY_SAME_FRAME` (`serum.cpp:537-538`); otherwise it publishes `frame32`
  (`width32 x 32`) and `frame64` (`width64 x 64`) when their width is not 0,
  as RGB565 (`serum.cpp:633-636`), and reports `triggerID` when it is not
  0xFFFFFFFF.

## 8. Behaviours worth knowing

- **Same picture, different frame.** A stored frame whose finished picture is
  identical to the one already on display is answered with
  `IDENTIFY_SAME_FRAME` (`decode:7671-7700`). Harmless: the picture on display
  is the right one (2 such cases per proof run).
- **Internal trigger numbers.** When the source is loaded, about one frame in
  ten of the second half of the file that has no trigger is given an internal
  number between 65433 and 0xFFFFFFFE (`decode:4352-4388`), saved in the
  `.cROMc`. They come from a generator with a fixed seed, and the `.cROMc` is
  the same byte for byte on every conversion (observed). On a PC they are
  cleared the first time the frame is matched and never reported
  (`decode:7128-7129`): `triggerID` was 0xFFFFFFFF after every frame of every
  run. On a Raspberry Pi they switch on status messages
  (`decode:7104-7109`).
- **Geometry.** One file holds one frame size, and libserum reads `W*H` bytes
  from the pointer it is given, so the size written must be the size of the
  ROM's display.
- **The source cut short.** `crom2cromc` refuses a cROM shorter than its
  header announces, a zip it cannot read, a Serum v1 cROM and a header
  revision above 21, and writes nothing; a `.cROMc` from an earlier run is
  left as it was (proof and one-off runs).

## 9. Limits

- **Only what is stored is coloured**, by exact match: one dot of difference
  and the frame is unknown (proof: a stored frame and its one-dot neighbour
  are told apart). Scores, timers and anything else the ROM draws over a
  picture make unknown frames; real colourisations cover those with masks,
  dynamic zones and sprites, which are out of scope here.
- **Geometry**: width 1 to 256, height 32 or 64 (`decode:1772-1815`); a 16-row
  display goes through the padding of section 7. One geometry per file.
- **Frame count**: `uint32` in the source, limit 0x7FFFFFFF in the code
  (`decode:368`). The `.cROMc` stores the size of its content as `uint32`
  (`src/SerumData.cpp:1018`, `src/SerumData.cpp:1057`), so the serialised
  content must stay under 4 GiB: 19 MB for 4429 frames of 192x64 of our own
  colours, 209 kB for 24 frames of 128x32 of random colours (a little over
  2 bytes per dot at worst). Largest file made here: 4429 frames of 192x64.
  `crom2cromc` holds the whole inflated cROM in memory (51 kB per 192x64
  frame).
- **Unsigned**: 30 s longer to load in VPX at every start of the table
  (section 1), nothing drawn.
- **Levels**: 4-level frames are proven; 16 levels are accepted by the writer
  and not exercised.

## 10. Not sure, or not determined

1. **Not run inside VPX.** `serum_check` calls libserum with the same calls,
   flags and settings as `plugins/serum/serum.cpp`, but no table was launched.
   Not observed: what VPX shows during the 30 s, which of the two pictures it
   shows for a 32-row game (128x32 or the derived 256x64), and what it shows
   before the first stored frame comes.
2. **Do the level bytes of our frames equal PinMAME's?** The hash is computed
   on the frame PinMAME builds for identification. How it builds it (for WPC
   the sum of the last three 1-bit frames, for Data East and Sega twice one
   frame plus the other) was read at an earlier PinMAME commit than the one
   VPX 10.9 pins (`8efd9658`). A frame extracted by another tool matches only
   if its bytes are identical. Checked on one game, Baywatch, against the raw
   DMD frames libpinmame gives while the game runs: 129 of the 338 distinct
   frames of five minutes of attract mode are frames rom2dmd extracted, dot
   for dot (`docs/colourising.md`, step 8). That the frame the plugin hands
   to libserum is that raw frame was not observed.
3. **What real editors write.** Nothing here was compared with a real
   colourisation or with an editor's output. The `.cROMc` made here comes out
   of libserum's own writer; whether an editor sets other blocks for plain
   frames is unknown.
4. **The settings block beyond scaling and text**: read, not exercised.
5. **The "modified" notice**: read, not produced (it needs a signed file).
6. **Other platforms.** Built and run on Linux x86-64 with glibc only.
   `crom2cromc.cpp` uses POSIX calls (`mmap`, `getrusage`) and assumes a
   little-endian machine.
7. **Sanitizers.** `crom2cromc` and `serum_check` ran clean under
   AddressSanitizer and UBSan (one-off runs, all header revisions and the
   damaged inputs), linked to a libserum that was not instrumented.
8. **Other versions of libserum.** Only 3.0.0 was built for this document.

## 11. Rebuild and rerun

Host tools used: git, cmake 3.28, g++ 13.3, make, python3 3.12, zlib headers.

libserum needs one header from a second repository, `FrameUtil.h` of
PPUC/libframeutil at `aa2a26dc8e852cff710e398d50cd8574460e6c5f`
(`platforms/config.sh`); its `external.sh` downloads it, or takes it from
`LIBFRAMEUTIL_SOURCE_DIR` when that is set.

```bash
# from the folder of this file
git clone https://github.com/PPUC/libserum libserum3
git -C libserum3 checkout 244096ecb8fa694befbe139cee3b32934cab79cd
( cd libserum3 && ./platforms/linux/x64/external.sh )

# the library as VPX builds it (platforms/linux-x64/external.sh of VPX)
cmake -S libserum3 -B libserum3/build -DPLATFORM=linux -DARCH=x64 \
      -DBUILD_SHARED=ON -DBUILD_STATIC=ON -DCMAKE_BUILD_TYPE=Release
cmake --build libserum3/build -- -j"$(nproc)"

# optional: the same library without the 30 s, to run the variants quickly
cmake -S libserum3 -B libserum3/build-nodelay -DPLATFORM=linux -DARCH=x64 \
      -DBUILD_SHARED=ON -DBUILD_STATIC=OFF -DCMAKE_BUILD_TYPE=Release \
      -DSERUM_UNSIGNED_LOAD_DELAY_MS=0
cmake --build libserum3/build-nodelay --target serum_shared -- -j"$(nproc)"

./run_proof.sh            # output of the last run is kept in proof.log
```

`run_proof.sh` builds `crom2cromc` and `serum_check`, writes the synthetic
frames and their sources with `make_test_frames.py`, then for each case:

```bash
./crom2cromc proof/vpx128/source/synth128/synth128.cRZ proof/vpx128/serum
./serum_check proof/vpx128/serum synth128 proof/frames128.dmdf --unknown proof/unknown128.dmdf
```

A colourisation of one's own frames:

```bash
python3 serum_write.py --rom <rom> --out source frames.dmdf       # source/<rom>/<rom>.cRZ
./crom2cromc source/<rom>/<rom>.cRZ "<folder of the table>/serum" # .../serum/<rom>/<rom>.cROMc
./serum_check "<folder of the table>/serum" <rom> frames.dmdf
```

Last results:

- libserum 3.0.0's own unit tests: 114 tests, 104 604 checks, 0 failures.
- `run_proof.sh`: 15 runs passed, 0 failed. 13 colourisations (128x32 and
  192x64; header revisions 14 and 20; extra plane declared; bare cROM as
  source; line doubling; Scale2x with a text; unknown frames in greys; no
  mask), each with 71 frame presentations correct and 0 wrong (923 in all),
  4745 individual checks passed and 0 failed in all; a folder holding only the
  `.cRZ` refused by libserum; a source cut short refused by `crom2cromc`.
- The two main cases run against the library built as VPX builds it:
  `Serum_Load` 30.00 s and 30.01 s, `SERUM_AUTHENTICITY_UNSIGNED`, 0 dots
  different from the colours written.
- A real set, 4429 frames of 192x64: source `.cRZ` 12.5 MB (225.8 MB
  inflated), `.cROMc` 13.4 MB, conversion 27 s with a peak of 337 MiB, load
  0.30 s plus the 30 s, 21 MiB taken once loaded; 13 286 frame presentations
  correct, 0 wrong; 66 437 checks passed, 0 failed.
