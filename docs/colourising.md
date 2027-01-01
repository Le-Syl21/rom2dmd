# Colourising the extracted scenes (experimental)

rom2dmd gives every picture a game can show on its display. This page describes a way to
turn them into a colour display for Visual Pinball X 10.9, with no hand painting:

1. extract the scenes with rom2dmd,
2. have an image model colour every distinct picture,
3. clean the result so that it stays faithful to the game,
4. write the Serum colourisation file that VPX loads.

The tools are in [`tools/colourise`](../tools/colourise). They are Python 3 scripts with no
dependency but [ffmpeg](https://ffmpeg.org), plus one small C++ program for the last step.
They are separate from the rom2dmd library and command line, which they do not change.

**State.** The whole chain has been run on one game, Baywatch (Sega, 192x64, 4 shade levels).
What was checked and what was not is said in [What is proven](#what-is-proven). Read
[Limits](#limits) before you expect a finished colourisation: the pages a game fills in while
it runs (scores above all) are not handled yet.

## What you need

- a rom2dmd export of your ROM set (`rom2dmd <rom.zip> <export>`);
- Python 3 and ffmpeg;
- a key for the Gemini API with access to an image model (the scripts were run with
  `gemini-nano-banana-3`). The calls are billed to your account: see [Cost](#cost);
- to write the file for VPX: git, cmake, a C++ compiler and zlib, to build one small program
  against [libserum](https://github.com/PPUC/libserum) (see
  [`tools/colourise/serum/FORMAT.md`](../tools/colourise/serum/FORMAT.md)).

Sending the sheets to the model sends pictures of the game to the provider of the model.

## The steps

`EXPORT` is the folder rom2dmd wrote, `WORK` a new folder for the colourising work. Run the
scripts from `tools/colourise`.

### 1. List the distinct pictures

```
python3 index.py EXPORT WORK
```

A game shows the same picture in several scenes and many times in one scene. Each distinct
picture is coloured once and belongs to the first scene that shows it. Baywatch: 12,341
pictures in 117 scenes, 4,432 distinct.

### 2. Write the colour notes of the game

A text file with a few lines that say what things are and which colour they have. This is the
only part you write by hand, and it matters: without it the model changes its mind from one
call to the next (white clouds in one sheet, orange ones in another).
[`colours-example.txt`](../tools/colourise/colours-example.txt) is the one used for Baywatch:

```
- Lifeguards wear red swimsuits. Natural skin tones; hair in its natural colour.
- Sea: blue, with white foam. Sky: blue, with white clouds. Sand: yellow.
- Plain text on black: bright yellow. Big titles: yellow with a red outline.
```

### 3. Colour the pictures

```
python3 sheets.py WORK EXPORT --game "Baywatch (Sega, 1995)" --colours colours.txt
```

The pictures are laid out on sheets, each dot drawn as a block of 2x2 pixels, and each sheet
is sent to the model with a strict instruction ([`prompt.txt`](../tools/colourise/prompt.txt):
keep every pixel where it is, only give colours) and your colour notes. The answer is brought
back to one colour per dot. `--only-plan` shows the number of sheets without sending anything.

- A scene that fits on one sheet is never cut: one call colours all its pictures, and that is
  what keeps the colours steady along the animation.
- A longer scene gets sheets of its own. The first holds pictures taken evenly along the
  scene; it is sent again, coloured, as the reference of the following ones.
- An answer is kept in `WORK/sheets`. Run the same command again after a failure, or after
  adding pictures: only the missing sheets are sent.

### 4. One palette per scene

```
python3 palette.py WORK EXPORT
```

The model does not give exactly the same blue to the same sky in every picture. For each
scene and each shade level, the colours used over the whole scene are gathered into a few
representative ones (12 by default) and every dot takes the nearest.

### 5. The fidelity guard

```
python3 guard.py WORK EXPORT
```

The model is asked to only give colours, and mostly does. Sometimes it does more. Seen on
Baywatch:

- an inverse-video picture (black text on a lit background, the "flash" of a blinking title)
  came back as light text on black;
- the lines of a menu the game shows dimmed came back as bright as the selected one;
- a dithered texture appeared in a plain black background;
- a text that scrolls was redrawn at another place.

All of these change how lit a dot is, so one rule undoes them. The brightness of a coloured
dot is its strongest channel (a pure red at full level is as lit as a white). A dot whose
brightness is too far from its shade level is put back at that level and keeps its hue; an
unlit dot stays unlit. What the model only coloured is not touched.

`WORK/guard.json` gives, for each picture, the share of dots that were put back.

### 6. Look at it

```
python3 review.py sheet WORK EXPORT check.png scene_060/f0012.png scene_018/f0040.png
python3 review.py film  WORK EXPORT check.mp4 scene_060 scene_043
```

The original next to the coloured picture. `--stage dots` or `--stage palette` shows an
earlier step. These files show the game's artwork: they are for you.

### 7. Write the file for VPX

```
python3 make_serum.py WORK EXPORT baywatch "/path/to/the table/serum"
```

`baywatch` is the PinMAME name of the set the table runs. The result is
`serum/baywatch/baywatch.cROMc` in the folder of the table's `.vpx`, one of the places
VPX 10.9 looks in. Its Serum plugin is on by default.

VPX 10.9 uses libserum 3, which loads one kind of file, the `.cROMc`, and gives authoring
tools one way to make it: hand the colourisation to the library and let it write the file. So
the script works in two stages:

- the coloured pictures are written as a Serum source (`WORK/source/<rom>/<rom>.cRZ`): for
  each picture, the CRC-32 of its shade levels and one colour per dot;
- `crom2cromc`, a small program linked to libserum, passes that source to the library
  (`Serum_ConcentrateFromSource`), which writes the `.cROMc`.

Build `crom2cromc` once, as [`serum/FORMAT.md`](../tools/colourise/serum/FORMAT.md) says
(git, cmake, a C++ compiler and zlib; Linux is the only system it was built on). The same
page describes the file in detail, with the place in libserum's code behind each statement.

Three things to know:

- **The file is not signed.** libserum 3 lets authors sign what they release. It loads an
  unsigned file all the same and draws nothing on the picture, but it waits 30 seconds longer
  when it loads it, and says so in the log. These tools sign nothing: a signature needs a
  certificate from the people who hold libserum's keys.
- **A picture that is not in the file is shown in greys**, and the colours come back with the
  next picture the file knows. `--unknown keep` keeps the last coloured picture on the
  display instead, which freezes a page the game keeps changing.
- **A picture is known only when it is exactly the same**, dot for dot. See
  [Limits](#limits).

### 8. Measure what the running game shows, and add it

```
python3 coverage.py WORK EXPORT dump.txt --missing missing.png
```

`dump.txt` is a DMD dump recorded while the game runs (the text format of PinMAME's
`-dmd_dump_dir`, which is also the format of rom2dmd's own `<set>.txt`). A picture is
coloured only when the game shows exactly a picture of the file. rom2dmd plays each scene
alone, and a running game also composes pages that no scene holds: the high scores, the
credits, the replay value, messages written by the main board (rom2dmd finds those of the
attract mode by itself on some families, see the end of this step).

```
python3 adddump.py EXPORT dump.txt
```

adds the pictures of the dump to the export, as one more scene. Run steps 1 and 3 to 7 again:
the earlier sheets are kept, only the new pictures are sent.

Measured on Baywatch, in attract mode, with a dump recorded through libpinmame:

| | Share of the time on screen that shows a picture of the file |
| --- | --- |
| the pictures rom2dmd extracted | 49.8 % (first five minutes) |
| plus the pictures of that five-minute dump | 87.4 % (the six minutes that follow) |

What is still missing after that is one page, a title drawn over a random pattern, which
never comes back the same. No game was played for this measure: the pages of a game in
progress hold scores and will mostly not be found (see [Limits](#limits)).

Those figures were measured with the export of rom2dmd 0.2.0. Since then, for the Data East
and Sega sets whose zip also holds the main board's ROMs, rom2dmd runs the attract mode
itself and exports its pages (`scene_1000` and up, see the
[README](../README.md#data-east-and-sega-what-the-main-board-adds)). On the same Baywatch
dump (five and a half minutes), the pictures of the new export alone are 97.6 % of the time
on screen, against 49.7 % before; the rest is the random pattern again. The dump step stays
useful for the other families and for what a game in progress shows. The colour file of
this guide was made before that change and was not made again.

## Cost

What counts is the number of sheets, and so the number of pixels per dot:

| Pixels per dot | Result (80 pictures of 192x64 on one sheet, one try each) |
| --- | --- |
| 1 | shapes kept, colours smeared and noisy |
| 2 | clean |
| 4 | clean, not better than 2 |

At 2 pixels per dot a 2K image holds 80 pictures of 192x64 (or 256 pictures of 128x32, not
tried). One sheet cost us 1,680 image tokens, about 1,500 input tokens (2,700 with a
reference sheet) and 500 to 1,000 thinking tokens, and took about 15 seconds.

Baywatch: 64 sheets for 4,641 pictures, about 4 US dollars by our count of tokens and the
list prices of January 2027. Check the current prices before a large run.

## What is proven

Checked, on Baywatch:

- the scripts give the same result twice from the same answers of the model;
- libserum 3.0.0, at the commit VPX 10.9 pins, built with the options VPX builds it with,
  loads the `.cROMc` made here and gives back the colour written for every dot of every
  picture: 4,641 pictures, each shown three times in different orders, no error. The check
  program ([`serum_check.cpp`](../tools/colourise/serum/serum_check.cpp)) calls the library
  the way VPX's Serum plugin does;
- a picture that is not in the file comes out in greys, and the next known picture in its
  colours;
- the pictures rom2dmd extracts are, dot for dot, pictures the running game shows: in a dump
  of the raw DMD frames libpinmame gives, half of the time attract mode is on screen shows an
  extracted picture as it is (see step 8).

Not checked:

- **nothing was run inside VPX.** What VPX shows during the 30 seconds of an unsigned file,
  and how the coloured display looks on a real table, was not observed;
- that the frame VPX hands to libserum is the raw frame of such a dump (read in the code,
  not observed);
- a game in progress: the measure of step 8 is attract mode only;
- any other game, size or number of shade levels.

## Limits

- **Pages the game fills in.** A score, a count, a name: every value makes another picture,
  and an exact match is the only thing the file written here knows. Such a page is shown in
  greys. Serum has what is needed to colour it (comparison masks and dynamic zones); the
  writer does not use them yet.
- **Random content.** A picture drawn over a random pattern never comes back the same.
- **The 30 seconds of an unsigned file**, at every start of the table.
- **One game tried.** Other sizes (128x32) and 16 shade levels go through the scripts but no
  such game has been run to the end. A 128x16 display is not handled.
- **The colours are the model's.** They follow your notes, not the real machine's artwork,
  and two runs do not give the same picture. Keep `WORK/sheets` if you like a result.
- **Consistency between scenes** rests on the colour notes only. Scenes that share a sheet
  agree with each other; two sheets may disagree on a thing the notes do not name.

## What this repository ships

The tools only. No ROM data, no extracted picture, no coloured picture, no colourisation
file: see [Your ROMs only](../README.md#your-roms-only).
