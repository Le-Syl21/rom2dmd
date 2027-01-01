// serum_check: prove that a .cROMc made by serum_write.py + crom2cromc is
// loaded and applied by libserum 3.x the way the VPX 10.9 Serum plugin drives
// it.
//
// It does what plugins/serum/serum.cpp does (VPX master dfe4e63a8 of
// 2027-01-01, which pins libserum 3.0.0), call for call:
//   SerumPluginLoad      -> Serum_SetLogCallback()                     (serum.cpp:914)
//   SerumColorizer ctor  -> Serum_Load(folder, rom, 32P | 64P)         (serum.cpp:291, 168-176)
//                           Serum_EnablePupTrigers()                   (serum.cpp:301-304)
//                           Serum_SetIgnoreUnknownFramesTimeout(0)     (serum.cpp:305)
//                           Serum_SetMaximumUnknownFramesToSkip(0)     (serum.cpp:306)
//                           Serum_GetDefaultLightEffects()             (serum.cpp:307, 362)
//   ColorizeThread       -> Serum_Colorize(width*height level bytes)   (serum.cpp:536)
//                           nothing published on IDENTIFY_NO_FRAME or
//                           IDENTIFY_SAME_FRAME                        (serum.cpp:537-538)
//                           Serum_GetLightEffects()                    (serum.cpp:627, 362)
//                           frame32 / frame64 copied when their
//                           width is not 0                             (serum.cpp:633-636)
// and compares what would be published with the colours that were written.
// On top of that it reports what the plugin does not ask: how long
// Serum_Load() took, and what Serum_GetAuthenticity() says.
//
// Build (libserum 3.x built in libserum3/build), on one line:
//   g++ -std=c++20 -O2 -Wall -Wextra serum_check.cpp -Ilibserum3/src
//       -Llibserum3/build -lserum -Wl,-rpath,"$PWD/libserum3/build" -o serum_check
// Run:
//   ./serum_check <serum folder> <rom> <frames.dmdf> [--unknown <frames.dmdf>]
//                 [--expect-unknown keep|grey] [--expect-scaling line-doubling|scale2x]
//                 [--expect-text <text>] [--bare] [--quiet]
// <serum folder>/<rom>/<rom>.cROMc is loaded.
// --bare: the file was written without the comparison mask that hides nothing
// (serum_write.py --no-mask); what libserum then shows when the ROM comes back
// to a stored frame after frames shown in greys is reported, not judged.

#include <sys/resource.h>
#include <unistd.h>

#include <chrono>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>
#include <thread>
#include <vector>

#include "serum-decode.h"

namespace {

struct Dump {
  uint32_t width = 0, height = 0;
  std::vector<std::vector<uint8_t>> levels;  // width*height, 0..3
  std::vector<std::vector<uint8_t>> rgb;     // width*height*3
};

// The "DMDF" dump of serum_write.py: "DMDF", version, width, height, nframes,
// then per frame the level bytes and the RGB bytes.
bool ReadDump(const char* path, Dump& dump) {
  FILE* file = fopen(path, "rb");
  if (!file) {
    fprintf(stderr, "cannot open %s\n", path);
    return false;
  }
  char magic[4];
  uint32_t header[4];
  bool ok = fread(magic, 1, 4, file) == 4 && memcmp(magic, "DMDF", 4) == 0 &&
            fread(header, sizeof(uint32_t), 4, file) == 4 && header[0] == 1;
  if (ok) {
    dump.width = header[1];
    dump.height = header[2];
    const uint32_t nframes = header[3];
    const size_t pixels = (size_t)dump.width * dump.height;
    ok = pixels > 0 && pixels <= 256 * 64 && nframes <= 1000000;
    for (uint32_t i = 0; ok && i < nframes; ++i) {
      std::vector<uint8_t> levels(pixels), rgb(pixels * 3);
      ok = fread(levels.data(), 1, pixels, file) == pixels &&
           fread(rgb.data(), 1, pixels * 3, file) == pixels * 3;
      dump.levels.push_back(std::move(levels));
      dump.rgb.push_back(std::move(rgb));
    }
  }
  fclose(file);
  if (!ok) fprintf(stderr, "%s is not a valid DMDF dump\n", path);
  return ok;
}

// Same rounding as serum_write.py: nearest 5/6/5-bit value.
uint16_t Rgb565(uint8_t r, uint8_t g, uint8_t b) {
  return (uint16_t)((((r * 31 + 127) / 255) << 11) |
                    (((g * 63 + 127) / 255) << 5) | ((b * 31 + 127) / 255));
}

std::vector<uint16_t> Expected565(const std::vector<uint8_t>& rgb) {
  std::vector<uint16_t> out(rgb.size() / 3);
  for (size_t i = 0; i < out.size(); ++i)
    out[i] = Rgb565(rgb[3 * i], rgb[3 * i + 1], rgb[3 * i + 2]);
  return out;
}

bool g_showLog = true;

void SERUM_CALLBACK OnSerumLog(const char* format, va_list args,
                               const void* /*userData*/) {
  if (!format || !g_showLog) return;
  char buffer[1024];
  vsnprintf(buffer, sizeof(buffer), format, args);
  printf("    [libserum] %s\n", buffer);
}

// What the plugin holds for its consumers: the last frames it published.
struct Published {
  std::vector<uint16_t> plane32, plane64;
  uint32_t width32 = 0, width64 = 0;
  uint32_t updates = 0;
  uint32_t lightChannels = 0;  // channels a frame started an effect on
};

// One pass of the plugin's colorize thread for one new DMD frame. Returns what
// Serum_Colorize() returned.
uint32_t PluginPass(Serum_Frame_Struc* serum, const std::vector<uint8_t>& levels,
                    Published& published) {
  std::vector<uint8_t> frame(levels);  // exactly one ROM frame, on the heap
  const uint32_t firstrot = Serum_Colorize(frame.data());
  Serum_Light_Effect effects[SERUM_LIGHT_CHANNELS] = {};
  published.lightChannels |= Serum_GetLightEffects(effects);
  if (firstrot == IDENTIFY_NO_FRAME || firstrot == IDENTIFY_SAME_FRAME)
    return firstrot;  // the plugin publishes nothing: the display keeps its picture
  if (serum->width32 != 0 && serum->frame32 != nullptr) {
    published.width32 = serum->width32;
    published.plane32.assign(serum->frame32,
                             serum->frame32 + (size_t)serum->width32 * 32);
  }
  if (serum->width64 != 0 && serum->frame64 != nullptr) {
    published.width64 = serum->width64;
    published.plane64.assign(serum->frame64,
                             serum->frame64 + (size_t)serum->width64 * 64);
  }
  ++published.updates;
  return firstrot;
}

struct Counters {
  uint32_t pass = 0, fail = 0;
  uint32_t shown = 0;
  void Check(bool ok, const char* what, uint32_t frame) {
    if (ok) {
      ++pass;
      return;
    }
    ++fail;
    if (++shown <= 40) printf("  FAIL frame %u: %s\n", frame, what);
    if (shown == 41) printf("  (further failures are counted, not listed)\n");
  }
};

// Number of dots of `plane` that differ from `expected`.
size_t Differences(const std::vector<uint16_t>& plane,
                   const std::vector<uint16_t>& expected) {
  if (plane.size() != expected.size()) return (size_t)-1;
  size_t bad = 0;
  for (size_t i = 0; i < plane.size(); ++i)
    if (plane[i] != expected[i]) ++bad;
  return bad;
}

std::vector<uint16_t> Doubled(const std::vector<uint16_t>& source, uint32_t width,
                              uint32_t height) {
  std::vector<uint16_t> out((size_t)width * 2 * height * 2);
  for (uint32_t y = 0; y < height * 2; ++y)
    for (uint32_t x = 0; x < width * 2; ++x)
      out[(size_t)y * width * 2 + x] = source[(size_t)(y / 2) * width + x / 2];
  return out;
}

// The four greys libserum paints a 4-level frame with when it shows a frame
// it does not know (grayscale_4 in src/serum-decode.cpp).
const uint16_t kGrey[4] = {0x0000, 0x528A, 0xA514, 0xFFFF};

size_t NotGrey(const std::vector<uint16_t>& plane, const std::vector<uint8_t>& levels) {
  if (plane.size() != levels.size()) return (size_t)-1;
  size_t bad = 0;
  for (size_t i = 0; i < plane.size(); ++i)
    if (plane[i] != kGrey[levels[i] & 3]) ++bad;
  return bad;
}

// Resident memory of this process in MiB (Linux; 0 where /proc is absent).
double ResidentMiB() {
  FILE* file = fopen("/proc/self/statm", "r");
  if (!file) return 0;
  unsigned long total = 0, resident = 0;
  const int read = fscanf(file, "%lu %lu", &total, &resident);
  fclose(file);
  return read == 2 ? resident * (sysconf(_SC_PAGESIZE) / 1048576.0) : 0;
}

const char* ReturnName(uint32_t value) {
  if (value == IDENTIFY_NO_FRAME) return "IDENTIFY_NO_FRAME";
  if (value == IDENTIFY_SAME_FRAME) return "IDENTIFY_SAME_FRAME";
  return "a frame to publish";
}

const char* AuthenticityName(uint32_t status) {
  switch (status) {
    case SERUM_AUTHENTICITY_UNSIGNED: return "SERUM_AUTHENTICITY_UNSIGNED";
    case SERUM_AUTHENTICITY_SIGNED: return "SERUM_AUTHENTICITY_SIGNED";
    case SERUM_AUTHENTICITY_MODIFIED: return "SERUM_AUTHENTICITY_MODIFIED";
  }
  return "unknown";
}

const char* ScalingName(uint8_t algorithm) {
  if (algorithm == SERUM_SCALING_LINE_DOUBLING) return "line-doubling";
  if (algorithm == SERUM_SCALING_SCALE2X) return "scale2x";
  return "unknown";
}

}  // namespace

int main(int argc, char** argv) {
  if (argc < 4) {
    fprintf(stderr,
            "usage: %s <serum folder> <rom> <frames.dmdf> [--unknown <frames.dmdf>]\n"
            "       [--expect-unknown keep|grey] [--expect-scaling line-doubling|scale2x]\n"
            "       [--expect-text <text>] [--bare] [--quiet]\n",
            argv[0]);
    return 2;
  }
  const char* folder = argv[1];
  const char* rom = argv[2];
  const char* unknownPath = nullptr;
  const char* expectScaling = nullptr;
  const char* expectText = nullptr;
  bool expectGrey = false;
  bool bare = false;
  for (int i = 4; i < argc; ++i) {
    if (!strcmp(argv[i], "--unknown") && i + 1 < argc)
      unknownPath = argv[++i];
    else if (!strcmp(argv[i], "--expect-unknown") && i + 1 < argc)
      expectGrey = !strcmp(argv[++i], "grey");
    else if (!strcmp(argv[i], "--expect-scaling") && i + 1 < argc)
      expectScaling = argv[++i];
    else if (!strcmp(argv[i], "--expect-text") && i + 1 < argc)
      expectText = argv[++i];
    else if (!strcmp(argv[i], "--bare"))
      bare = true;
    else if (!strcmp(argv[i], "--quiet"))
      g_showLog = false;
    else {
      fprintf(stderr, "unknown argument %s\n", argv[i]);
      return 2;
    }
  }

  Dump dump, unknown;
  if (!ReadDump(argv[3], dump)) return 2;
  if (unknownPath && !ReadDump(unknownPath, unknown)) return 2;
  const uint32_t W = dump.width, H = dump.height;
  const uint32_t n = (uint32_t)dump.levels.size();
  if (n == 0) {
    fprintf(stderr, "%s holds no frame\n", argv[3]);
    return 2;
  }
  printf("== %s: %u frame(s) %ux%u, libserum %s\n", rom, n, W, H,
         Serum_GetVersion());

  Counters frames, checks;

  // --- load, as the plugin does ---
  Serum_SetLogCallback(OnSerumLog, nullptr);
  const double residentBefore = ResidentMiB();
  const auto loadStart = std::chrono::steady_clock::now();
  Serum_Frame_Struc* serum = Serum_Load(
      folder, rom, FLAG_REQUEST_32P_FRAMES | FLAG_REQUEST_64P_FRAMES);
  const double loadSeconds =
      std::chrono::duration<double>(std::chrono::steady_clock::now() - loadStart).count();
  if (!serum) {
    printf("  FAIL: Serum_Load returned NULL after %.2f s (%s)\n", loadSeconds,
           Serum_GetLastErrorMessage());
    printf("== %s: FAIL\n", rom);
    return 1;
  }
  Serum_EnablePupTrigers();
  Serum_SetIgnoreUnknownFramesTimeout(0);
  Serum_SetMaximumUnknownFramesToSkip(0);
  Serum_Light_Effect defaults[SERUM_LIGHT_CHANNELS] = {};
  const uint32_t defaultLightChannels = Serum_GetDefaultLightEffects(defaults);
  printf("  Serum_Load took %.2f s, resident memory grew by %.1f MiB\n", loadSeconds,
         ResidentMiB() - residentBefore);
  printf("  loaded: SerumVersion=%u nocolors=%u ntriggers=%u flags=0x%02x "
         "width32=%u width64=%u, light channels 0x%x\n",
         serum->SerumVersion, serum->nocolors, serum->ntriggers, serum->flags,
         serum->width32, serum->width64, defaultLightChannels);
  g_showLog = false;  // the per-frame passes are quiet

  // --- what the plugin does not ask ---
  Serum_Authenticity authenticity{};
  authenticity.size = sizeof(authenticity);
  const bool haveAuthenticity = Serum_GetAuthenticity(&authenticity);
  printf("  Serum_GetAuthenticity: %s, status=%u (%s), identity=\"%s\", "
         "name=\"%s\", reason=\"%s\"\n",
         haveAuthenticity ? "true" : "false", authenticity.status,
         AuthenticityName(authenticity.status), authenticity.identity,
         authenticity.name, authenticity.reason);
  checks.Check(haveAuthenticity && authenticity.status == SERUM_AUTHENTICITY_UNSIGNED,
               "the file is not reported as unsigned", 0);
  const char* text = Serum_GetColorizationText();
  printf("  Serum_GetColorizationText: %zu byte(s)\n", text ? strlen(text) : 0);
  if (expectText)
    checks.Check(text && !strcmp(text, expectText),
                 "the colourisation's text is not the one written", 0);
  const uint8_t scaling = Serum_GetScalingAlgorithm();
  printf("  Serum_GetScalingAlgorithm: %u (%s)\n", scaling, ScalingName(scaling));
  if (expectScaling)
    checks.Check(!strcmp(ScalingName(scaling), expectScaling),
                 "the scaling algorithm is not the one written", 0);

  checks.Check(serum->SerumVersion == SERUM_V2, "SerumVersion is not SERUM_V2", 0);
  checks.Check(serum->nocolors == 4, "nocolors is not 4", 0);
  checks.Check(serum->ntriggers == 0, "ntriggers is not 0", 0);
  checks.Check(defaultLightChannels == 0, "light effects were reported", 0);

  std::vector<std::vector<uint16_t>> expected;
  expected.reserve(n);
  for (uint32_t f = 0; f < n; ++f) expected.push_back(Expected565(dump.rgb[f]));

  // Three orders: as stored, backwards, and a fixed pseudo-random order, so
  // that identification is exercised from every "last frame found" position.
  std::vector<uint32_t> order;
  for (uint32_t f = 0; f < n; ++f) order.push_back(f);
  for (uint32_t f = n; f-- > 0;) order.push_back(f);
  {
    std::vector<uint32_t> shuffled;
    for (uint32_t f = 0; f < n; ++f) shuffled.push_back(f);
    uint32_t state = 12345;
    for (uint32_t i = n; i > 1; --i) {
      state = state * 1664525u + 1013904223u;
      const uint32_t j = (state >> 8) % i;
      std::swap(shuffled[i - 1], shuffled[j]);
    }
    order.insert(order.end(), shuffled.begin(), shuffled.end());
  }

  Published published;
  uint32_t sameOutputReports = 0, exactDoubling = 0, derivedPlanes = 0;
  size_t derivedDifferences = 0;
  uint32_t previous = 0xffffffff;
  const auto colorizeStart = std::chrono::steady_clock::now();
  for (size_t step = 0; step < order.size(); ++step) {
    const uint32_t f = order[step];
    if (f == previous) continue;  // a ROM never reports an unchanged frame as new
    const uint32_t result = PluginPass(serum, dump.levels[f], published);
    bool ok = true;
    if (result == IDENTIFY_NO_FRAME) {
      checks.Check(false, "not identified (IDENTIFY_NO_FRAME)", f);
      ok = false;
    } else if (result == IDENTIFY_SAME_FRAME) {
      // libserum reports a frame whose finished picture is the one already on
      // display as "same": correct only if that picture is the expected one.
      ++sameOutputReports;
    } else {
      checks.Check((result & 0xffff) == 0, "a rotation timer was returned", f);
      checks.Check(serum->frameID == f, "frameID is not the index written", f);
      checks.Check(serum->triggerID == 0xffffffff, "a trigger was reported", f);
    }
    // The plane that has the ROM frame's geometry must hold the colours
    // written, dot for dot: this is also what shows that nothing is drawn over
    // the picture of an unsigned file.
    const std::vector<uint16_t>& native = H == 32 ? published.plane32 : published.plane64;
    const uint32_t nativeWidth = H == 32 ? published.width32 : published.width64;
    const size_t bad = Differences(native, expected[f]);
    char message[160];
    snprintf(message, sizeof(message),
             "published %ux%u plane: width %u, %zu dot(s) differ", W, H,
             nativeWidth, bad);
    checks.Check(nativeWidth == W && bad == 0, message, f);
    ok = ok && nativeWidth == W && bad == 0;
    // The other plane: for a 32-row ROM libserum derives a 2x plane itself.
    if (H == 32 && result != IDENTIFY_NO_FRAME) {
      checks.Check(published.width64 == W * 2, "no derived 64-row plane", f);
      if (published.width64 == W * 2) {
        ++derivedPlanes;
        const size_t d = Differences(published.plane64, Doubled(expected[f], W, H));
        derivedDifferences += d;
        if (d == 0) ++exactDoubling;
      }
    }
    if (H == 64)
      checks.Check(published.width32 == 0, "a 32-row plane was published", f);
    if (step == 0)
      printf("  first frame after the load: %s, %zu dot(s) differ from the colours "
             "written\n",
             ReturnName(result), bad);
    if (ok)
      ++frames.pass;
    else
      ++frames.fail;
    previous = f;
  }
  const double colorizeSeconds =
      std::chrono::duration<double>(std::chrono::steady_clock::now() - colorizeStart)
          .count();
  printf("  colourised frames (3 passes over %u frames, %.2f s): %u pass, %u fail "
         "(%u reported as same picture)\n",
         n, colorizeSeconds, frames.pass, frames.fail, sameOutputReports);
  if (H == 32)
    printf("  derived %ux64 plane: %u of %u identical to the picture doubled, "
           "%zu dot(s) differ in all\n",
           W * 2, exactDoubling, derivedPlanes, derivedDifferences);
  if (expectScaling && !strcmp(expectScaling, "line-doubling") && H == 32)
    checks.Check(derivedPlanes > 0 && exactDoubling == derivedPlanes,
                 "derived plane is not the picture doubled", 0);
  checks.Check(published.lightChannels == 0, "a frame started a light effect", 0);

  // --- the same ROM frame again ---
  {
    const uint32_t updatesBefore = published.updates;
    const uint32_t result = PluginPass(serum, dump.levels[previous], published);
    printf("  same frame fed twice: Serum_Colorize returned 0x%08x (%s), "
           "plugin publishes %s\n",
           result, ReturnName(result),
           published.updates == updatesBefore ? "nothing" : "a frame");
    checks.Check(result == IDENTIFY_SAME_FRAME, "repeat was not IDENTIFY_SAME_FRAME",
                 previous);
  }

  // --- frames that are not in the file, with the plugin's default settings ---
  const bool haveUnknown =
      !unknown.levels.empty() && unknown.width == W && unknown.height == H;
  if (unknownPath && !haveUnknown)
    checks.Check(false, "the unknown frames have another geometry", 0);
  for (size_t u = 0; haveUnknown && u < unknown.levels.size() && u < 16; ++u) {
    const Published before = published;
    const uint32_t result = PluginPass(serum, unknown.levels[u], published);
    const bool untouched = before.plane32 == published.plane32 &&
                           before.plane64 == published.plane64 &&
                           before.updates == published.updates;
    const std::vector<uint16_t>& native = H == 32 ? published.plane32 : published.plane64;
    const size_t notGrey = NotGrey(native, unknown.levels[u]);
    printf("  unknown frame %zu: Serum_Colorize returned 0x%08x (%s), "
           "frameID=0x%08x, triggerID=0x%08x, published picture %s\n",
           u, result, ReturnName(result), serum->frameID, serum->triggerID,
           untouched      ? "unchanged (last colourised frame stays)"
           : notGrey == 0 ? "is the unknown frame in libserum's 4 greys"
                          : "CHANGED to something else");
    if (expectGrey) {
      checks.Check(result == 0 && serum->frameID == 0xfffffffd && notGrey == 0,
                   "unknown frame was not shown in greys", (uint32_t)u);
      if (H == 32) {
        const size_t d = Differences(published.plane64, Doubled(native, W, H));
        printf("    its derived %ux64 plane: %zu dot(s) differ from the grey "
               "picture doubled\n",
               W * 2, d);
      }
    } else {
      checks.Check(result == IDENTIFY_NO_FRAME, "unknown frame was identified",
                   (uint32_t)u);
      checks.Check(untouched, "unknown frame changed the published picture",
                   (uint32_t)u);
    }
    checks.Check(serum->triggerID == 0xffffffff, "an unknown frame reported a trigger",
                 (uint32_t)u);
  }
  if (haveUnknown) {
    // The ROM goes back to the stored frame it showed before the unknown ones
    // (a score that blinks over a stored picture does this): its colours have
    // to be on display again.
    const uint32_t back = PluginPass(serum, dump.levels[previous], published);
    const std::vector<uint16_t>& after = H == 32 ? published.plane32 : published.plane64;
    const bool colours = after == expected[previous];
    printf("  then the stored frame shown just before them: returned 0x%08x "
           "(%s), published picture is %s\n",
           back, ReturnName(back),
           colours ? "its colours" : "NOT its colours");
    if (!bare || !expectGrey)
      checks.Check(colours, "the stored frame did not get its colours back", previous);
  }

  // --- what the two plugin settings about unknown frames change (observed,
  //     with a file whose default is to keep the last picture) ---
  if (haveUnknown && !expectGrey) {
    Serum_SetMaximumUnknownFramesToSkip(1);
    uint32_t result = PluginPass(serum, unknown.levels[0], published);
    const std::vector<uint16_t>* native = H == 32 ? &published.plane32 : &published.plane64;
    size_t notGrey = NotGrey(*native, unknown.levels[0]);
    printf("  MaximumUnknownFramesToSkip=1, unknown frame: returned 0x%08x, "
           "frameID=0x%08x, %zu dot(s) not in the 4 greys\n",
           result, serum->frameID, notGrey);
    checks.Check(result == 0 && serum->frameID == 0xfffffffd && notGrey == 0,
                 "grey fallback not as read in the code", 0);
    uint32_t back = PluginPass(serum, dump.levels[previous], published);
    printf("    then the stored frame again: returned 0x%08x (%s), published "
           "picture is %s\n",
           back, ReturnName(back),
           *native == expected[previous] ? "its colours" : "NOT its colours");
    if (!bare)
      checks.Check(*native == expected[previous],
                   "the stored frame did not get its colours back", previous);
    Serum_SetMaximumUnknownFramesToSkip(0);

    Serum_SetIgnoreUnknownFramesTimeout(30);
    result = PluginPass(serum, unknown.levels[0], published);
    printf("  IgnoreUnknownFramesTimeout=30 ms, unknown frame: returned 0x%08x (%s)\n",
           result, ReturnName(result));
    std::this_thread::sleep_for(std::chrono::milliseconds(60));
    const size_t second = unknown.levels.size() > 1 ? 1 : 0;
    result = PluginPass(serum, unknown.levels[second], published);
    notGrey = NotGrey(*native, unknown.levels[second]);
    printf("    another unknown frame 60 ms later: returned 0x%08x, "
           "frameID=0x%08x, %zu dot(s) not in the 4 greys\n",
           result, serum->frameID, notGrey);
    back = PluginPass(serum, dump.levels[previous], published);
    printf("    then the stored frame again: returned 0x%08x (%s), published "
           "picture is %s\n",
           back, ReturnName(back),
           *native == expected[previous] ? "its colours" : "NOT its colours");
    if (!bare)
      checks.Check(*native == expected[previous],
                   "the stored frame did not get its colours back", previous);
    Serum_SetIgnoreUnknownFramesTimeout(0);
  }

  Serum_Dispose();
  struct rusage usage {};
  getrusage(RUSAGE_SELF, &usage);
  printf("  peak memory of this check, frame dump included: %.1f MiB\n",
         usage.ru_maxrss / 1024.0);
  printf("  checks: %u pass, %u fail\n", checks.pass, checks.fail);
  const bool allOk = frames.fail == 0 && checks.fail == 0;
  printf("== %s: %s\n", rom, allOk ? "PASS" : "FAIL");
  return allOk ? 0 : 1;
}
