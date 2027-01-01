#!/bin/bash
# Proof for libserum 3.x: synthetic frames -> serum_write.py -> crom2cromc ->
# Serum_Load() -> the colours published are the colours written.
#
# Needs libserum 3.x built in libserum3/build with the options VPX builds it
# with (see FORMAT.md, "Rebuild"). With these options Serum_Load() waits 30 s
# for an unsigned .cROMc, so the two main cases take a minute.
# The other cases only vary the source file. They run against
# libserum3/build-nodelay when it exists: the same library built with
# -DSERUM_UNSIGNED_LOAD_DELAY_MS=0, the build option libserum documents for
# authoring tools that load a .cROMc only to test it. Without that build they
# run against libserum3/build and take 30 s each.
# Everything is written under proof/ next to this script.
set -u
cd "$(dirname "${BASH_SOURCE[0]}")" || exit 2
HERE="$(pwd -P)"

build() {   # build <libserum build folder> <suffix of the programs>
   g++ -std=c++20 -O2 -Wall -Wextra crom2cromc.cpp -Ilibserum3/src \
       -L"$1" -lserum -lz -Wl,-rpath,"${HERE}/$1" -o "crom2cromc$2" || exit 2
   g++ -std=c++20 -O2 -Wall -Wextra serum_check.cpp -Ilibserum3/src \
       -L"$1" -lserum -Wl,-rpath,"${HERE}/$1" -o "serum_check$2" || exit 2
}

build libserum3/build ""
FAST=""
if [ -e libserum3/build-nodelay/libserum.so ]; then
   build libserum3/build-nodelay "_nodelay"
   FAST="_nodelay"
fi

rm -rf proof
python3 -B make_test_frames.py proof || exit 2

PASSED=0
FAILED=0
count() {   # count <exit code>
   if [ "$1" -eq 0 ]; then PASSED=$((PASSED + 1)); else FAILED=$((FAILED + 1)); fi
}

run() {   # run <suffix> <title> <case> <width> [extra serum_check arguments...]
   local suffix="$1" title="$2" name="$3" width="$4"
   shift 4
   local rom="synth${width}" source
   echo
   echo "##### ${title}"
   source="$(ls "proof/${name}/source/${rom}/${rom}".cR* | head -n 1)"
   # The conversion always runs against the library VPX ships.
   ./crom2cromc "${source}" "proof/${name}/serum" || { count 1; return; }
   "./serum_check${suffix}" "proof/${name}/serum" "${rom}" "proof/frames${width}.dmdf" \
       --unknown "proof/unknown${width}.dmdf" "$@"
   count $?
}

TEXT=$'Synthetic test colourisation\nNo rights reserved\n'

echo "===== libserum as VPX builds it (unsigned load delay included) ====="
run "" "128x32, default output" vpx128 128
run "" "192x64, default output" vpx192 192

echo
echo "===== variants of the source file (serum_check${FAST}) ====="
run "${FAST}" "128x32, header revision 20" rev20_128 128 --quiet
run "${FAST}" "192x64, header revision 20" rev20_192 192 --quiet
run "${FAST}" "128x32, extra plane declared" extra128 128 --quiet
run "${FAST}" "192x64, extra plane declared" extra192 192 --quiet
run "${FAST}" "128x32, source is a bare cROM" crom128 128 --quiet
run "${FAST}" "128x32, settings: line doubling" double128 128 --quiet --expect-scaling line-doubling
run "${FAST}" "128x32, settings: scale2x and a text" scale2x128 128 --expect-scaling scale2x --expect-text "${TEXT}"
run "${FAST}" "128x32, unknown frames in greys" grey128 128 --quiet --expect-unknown grey
run "${FAST}" "192x64, unknown frames in greys, a text" grey192 192 --quiet --expect-unknown grey --expect-text "${TEXT}"
run "${FAST}" "128x32, no comparison mask (observation)" bare128 128 --quiet --bare
run "${FAST}" "192x64, no comparison mask, greys (observation)" bare192 192 --quiet --bare --expect-unknown grey

echo
echo "##### a folder that holds the .cRZ only: libserum 3 must refuse it"
OUTPUT="$("./serum_check${FAST}" proof/vpx128/source synth128 proof/frames128.dmdf 2>&1)"
STATUS=$?
echo "${OUTPUT}"
if [ "${STATUS}" -eq 1 ] && echo "${OUTPUT}" | grep -q "is not loaded: only a .cROMc is"; then
   echo "== refused as expected"
   count 0
else
   echo "== NOT as expected"
   count 1
fi

echo
echo "##### a source cut short: crom2cromc must refuse it and write nothing"
mkdir -p proof/cut/source
head -c 100000 proof/crom128/source/synth128/synth128.cROM > proof/cut/source/synth128.cROM
./crom2cromc proof/cut/source/synth128.cROM proof/cut/serum
STATUS=$?
if [ "${STATUS}" -eq 1 ] && [ ! -e proof/cut/serum/synth128/synth128.cROMc ]; then
   echo "== refused as expected"
   count 0
else
   echo "== NOT as expected"
   count 1
fi

echo
echo "===== ${PASSED} run(s) passed, ${FAILED} failed ====="
[ "${FAILED}" -eq 0 ]
