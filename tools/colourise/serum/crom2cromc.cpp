// crom2cromc: make the .cROMc that libserum 3.x loads from a raw Serum v2 cROM
// (or from a cRZ, a zip archive holding one).
//
// libserum 3.x has no reader for a cROM or a cRZ any more. A colourisation
// gets into it through its authoring API only: the tool fills a
// Serum_Colorization_Source with what the cROM header says, and libserum asks
// for every element of every block through source->fill(), then writes the
// .cROMc itself (Serum_ConcentrateFromSource(), libserum src/serum-decode.h).
// This program is that tool for a cROM on disk: it only finds where each
// block starts in the file and copies the elements libserum asks for.
//
// The .cROMc is not signed: Serum_ConcentrateFromSource() writes an unsigned
// file, and this program does nothing else to it.
//
// Build (libserum 3.x built in libserum3/build), on one line:
//   g++ -std=c++20 -O2 -Wall -Wextra crom2cromc.cpp -Ilibserum3/src
//       -Llibserum3/build -lserum -lz -Wl,-rpath,"$PWD/libserum3/build" -o crom2cromc
// Run:
//   ./crom2cromc <rom>.cRZ|<rom>.cROM <output>
// <output> is the .cROMc to write, or a folder: then <output>/<rom>/<rom>.cROMc
// is written, <rom> being the ROM name stored in the cROM.

#include <fcntl.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <strings.h>
#include <unistd.h>
#include <zlib.h>

#include <algorithm>
#include <cerrno>
#include <chrono>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <string>
#include <vector>

#include "serum-decode.h"

namespace {

// ---------------------------------------------------------------------------
// Input file
// ---------------------------------------------------------------------------

// A file mapped read-only.
struct Mapping {
  const uint8_t* data = nullptr;
  size_t size = 0;

  bool Open(const char* path) {
    const int fd = open(path, O_RDONLY);
    if (fd < 0) {
      fprintf(stderr, "cannot open %s: %s\n", path, strerror(errno));
      return false;
    }
    struct stat info {};
    if (fstat(fd, &info) != 0 || info.st_size <= 0) {
      fprintf(stderr, "%s is empty or cannot be read\n", path);
      close(fd);
      return false;
    }
    size = (size_t)info.st_size;
    void* address = mmap(nullptr, size, PROT_READ, MAP_PRIVATE, fd, 0);
    close(fd);
    if (address == MAP_FAILED) {
      fprintf(stderr, "cannot map %s: %s\n", path, strerror(errno));
      size = 0;
      return false;
    }
    data = static_cast<const uint8_t*>(address);
    return true;
  }

  ~Mapping() {
    if (data) munmap(const_cast<uint8_t*>(data), size);
  }
};

template <typename T>
T ReadAt(const uint8_t* data, uint64_t offset) {
  T value;
  memcpy(&value, data + offset, sizeof(T));  // little-endian hosts only
  return value;
}

// The first regular entry of a zip archive, inflated. A cRZ is such an
// archive whose first entry is the cROM, whatever its name.
bool ExtractFirstZipEntry(const uint8_t* zip, uint64_t size,
                          std::vector<uint8_t>& out, std::string& name) {
  // End of central directory: searched from the end, over its comment.
  if (size < 22) return false;
  uint64_t eocd = size - 22;
  const uint64_t lowest = size > 22 + 65535 ? size - 22 - 65535 : 0;
  while (ReadAt<uint32_t>(zip, eocd) != 0x06054b50) {
    if (eocd == lowest) return false;
    --eocd;
  }
  uint64_t entries = ReadAt<uint16_t>(zip, eocd + 10);
  uint64_t directory = ReadAt<uint32_t>(zip, eocd + 16);
  if ((entries == 0xffff || directory == 0xffffffff) && eocd >= 20 &&
      ReadAt<uint32_t>(zip, eocd - 20) == 0x07064b50) {
    // zip64: the locator before the end record points at the zip64 record.
    const uint64_t record = ReadAt<uint64_t>(zip, eocd - 20 + 8);
    if (record + 56 > size || ReadAt<uint32_t>(zip, record) != 0x06064b50)
      return false;
    entries = ReadAt<uint64_t>(zip, record + 32);
    directory = ReadAt<uint64_t>(zip, record + 48);
  }
  uint64_t pos = directory;
  for (uint64_t entry = 0; entry < entries; ++entry) {
    if (pos + 46 > size || ReadAt<uint32_t>(zip, pos) != 0x02014b50) return false;
    const uint16_t method = ReadAt<uint16_t>(zip, pos + 10);
    const uint32_t crc = ReadAt<uint32_t>(zip, pos + 16);
    uint64_t packed = ReadAt<uint32_t>(zip, pos + 20);
    uint64_t unpacked = ReadAt<uint32_t>(zip, pos + 24);
    const uint16_t nameLength = ReadAt<uint16_t>(zip, pos + 28);
    const uint16_t extraLength = ReadAt<uint16_t>(zip, pos + 30);
    const uint16_t commentLength = ReadAt<uint16_t>(zip, pos + 32);
    uint64_t local = ReadAt<uint32_t>(zip, pos + 42);
    if (pos + 46 + nameLength + extraLength + commentLength > size) return false;
    name.assign(reinterpret_cast<const char*>(zip) + pos + 46, nameLength);
    // zip64 extra field: the sizes and the offset that did not fit, in order.
    uint64_t extra = pos + 46 + nameLength;
    const uint64_t extraEnd = extra + extraLength;
    while (extra + 4 <= extraEnd) {
      const uint16_t id = ReadAt<uint16_t>(zip, extra);
      const uint16_t length = ReadAt<uint16_t>(zip, extra + 2);
      if (extra + 4 + length > extraEnd) return false;
      if (id == 0x0001) {
        uint64_t field = extra + 4;
        const uint64_t fieldEnd = field + length;
        const auto take = [&](uint64_t& value) {
          if (field + 8 > fieldEnd) return false;
          value = ReadAt<uint64_t>(zip, field);
          field += 8;
          return true;
        };
        if ((unpacked == 0xffffffff && !take(unpacked)) ||
            (packed == 0xffffffff && !take(packed)) ||
            (local == 0xffffffff && !take(local)))
          return false;
      }
      extra += 4 + length;
    }
    pos = extraEnd + commentLength;
    if (!name.empty() && name.back() == '/') continue;  // a folder
    if (local + 30 > size || ReadAt<uint32_t>(zip, local) != 0x04034b50) return false;
    const uint64_t start = local + 30 + ReadAt<uint16_t>(zip, local + 26) +
                           ReadAt<uint16_t>(zip, local + 28);
    if (start > size || packed > size - start) return false;
    out.resize(unpacked);
    if (method == 0) {
      if (packed != unpacked) return false;
      memcpy(out.data(), zip + start, unpacked);
    } else if (method == 8) {
      z_stream stream{};
      if (inflateInit2(&stream, -MAX_WBITS) != Z_OK) return false;
      uint64_t in = 0, done = 0;
      int status = Z_OK;
      // zlib counts in 32 bits: feed and drain in pieces of at most 1 GiB.
      while (status == Z_OK) {
        const uint64_t pieceIn = std::min<uint64_t>(packed - in, 1u << 30);
        const uint64_t pieceOut = std::min<uint64_t>(unpacked - done, 1u << 30);
        stream.next_in = const_cast<Bytef*>(zip + start + in);
        stream.avail_in = (uInt)pieceIn;
        stream.next_out = out.data() + done;
        stream.avail_out = (uInt)pieceOut;
        status = inflate(&stream, Z_NO_FLUSH);
        in += pieceIn - stream.avail_in;
        done += pieceOut - stream.avail_out;
        if (status == Z_OK && pieceIn == stream.avail_in &&
            pieceOut == stream.avail_out)
          break;  // no progress: the entry is longer than announced, or cut
      }
      inflateEnd(&stream);
      if (status != Z_STREAM_END || done != unpacked) return false;
    } else {
      fprintf(stderr, "zip entry %s uses compression method %u\n", name.c_str(), method);
      return false;
    }
    uint32_t check = crc32(0, Z_NULL, 0);
    for (uint64_t done = 0; done < unpacked;) {
      const uint64_t piece = std::min<uint64_t>(unpacked - done, 1u << 30);
      check = crc32(check, out.data() + done, (uInt)piece);
      done += piece;
    }
    if (check != crc) {
      fprintf(stderr, "zip entry %s: wrong CRC\n", name.c_str());
      return false;
    }
    return true;
  }
  return false;
}

// ---------------------------------------------------------------------------
// The cROM, as the source libserum asks
// ---------------------------------------------------------------------------

constexpr uint32_t kSettingsMagic = 0x31584353;  // "SCX1"

struct Crom {
  struct Block {
    uint64_t offset = 0;
    size_t elementBytes = 0;
    uint32_t count = 0;
    bool present = false;       // false: the cROM's revision has no such block
    uint8_t absentValue = 0;    // the value of each byte of an absent block
    bool narrowSprites = false; // 8-bit sprite IDs, handed over as 16 bit
  };

  const uint8_t* data = nullptr;
  uint64_t size = 0;
  uint32_t revision = 0;
  uint32_t formatVersion = 0;
  uint64_t blocksEnd = 0;
  Serum_Colorization_Source source{};
  Block blocks[SERUM_BLOCK_COUNT];
  std::string error;

  bool Fail(const std::string& message) {
    if (error.empty()) error = message;
    return false;
  }

  bool Parse() {
    // Header: char rname[64], uint32 sizeheader, then what sizeheader gates.
    if (size < 64 + 4 + 34) return Fail("shorter than a cROM header");
    memcpy(source.romName, data, 64);
    source.romName[63] = '\0';
    uint64_t pos = 64;
    const uint32_t sizeheader = ReadAt<uint32_t>(data, pos);
    pos += 4;
    revision = sizeheader / 4;
    if (sizeheader % 4 != 0 || revision > 1000)
      return Fail("not a cROM (header size " + std::to_string(sizeheader) + ")");
    if (revision < 14)
      return Fail("a Serum v1 cROM (header revision " + std::to_string(revision) +
                  "): libserum 3 has no Serum v1");
    if (revision > 21)
      return Fail("header revision " + std::to_string(revision) +
                  " is newer than this program knows (21)");
    source.width = ReadAt<uint32_t>(data, pos);
    source.height = ReadAt<uint32_t>(data, pos + 4);
    source.widthExtra = ReadAt<uint32_t>(data, pos + 8);
    source.heightExtra = ReadAt<uint32_t>(data, pos + 12);
    source.frames = ReadAt<uint32_t>(data, pos + 16);
    source.colors = ReadAt<uint32_t>(data, pos + 20);
    source.comparisonMasks = ReadAt<uint32_t>(data, pos + 24);
    source.sprites = ReadAt<uint32_t>(data, pos + 28);
    source.backgrounds = ReadAt<uint16_t>(data, pos + 32);
    pos += 34;
    const auto need = [&](uint64_t bytes) { return size - pos >= bytes; };
    if (revision >= 20) {
      if (!need(4)) return Fail("cut in the header");
      source.is256x64 = ReadAt<int32_t>(data, pos) != 0;
      pos += 4;
    }
    source.spritesPerFrame = LEGACY_SPRITES_PER_FRAME;
    if (revision >= 21) {
      if (!need(4)) return Fail("cut in the header");
      formatVersion = ReadAt<uint32_t>(data, pos);
      pos += 4;
      if (formatVersion > 1)
        return Fail("cROM format version " + std::to_string(formatVersion) +
                    " is newer than this program knows (1)");
      if (formatVersion >= 1) {
        if (!need(4)) return Fail("cut in the header");
        source.spritesPerFrame = ReadAt<uint32_t>(data, pos);
        pos += 4;
      }
    }
    // Sizes are computed before libserum validates the header, so the values
    // they are made of are bounded here. libserum checks them again.
    if (source.width == 0 || source.width > 256 || source.height == 0 ||
        source.height > 64 || source.widthExtra > 256 || source.heightExtra > 64)
      return Fail("frame size " + std::to_string(source.width) + "x" +
                  std::to_string(source.height) + " (extra " +
                  std::to_string(source.widthExtra) + "x" +
                  std::to_string(source.heightExtra) + ") is not one of a DMD");
    if (source.colors == 0 || source.colors > 16)
      return Fail(std::to_string(source.colors) + " levels: 4 or 16 expected");
    if (source.spritesPerFrame == 0 ||
        source.spritesPerFrame > (uint32_t)MAX_SPRITES_PER_FRAME)
      return Fail(std::to_string(source.spritesPerFrame) + " sprites per frame");

    const uint64_t plane = (uint64_t)source.width * source.height;
    const uint64_t extra = (uint64_t)source.widthExtra * source.heightExtra;
    const uint64_t native = source.is256x64 ? extra : plane;
    const uint64_t sprite = (uint64_t)MAX_SPRITE_WIDTH * MAX_SPRITE_HEIGHT;
    const uint64_t c = source.colors;
    const uint64_t s = source.spritesPerFrame;
    const uint32_t F = source.frames, M = source.comparisonMasks,
                   S = source.sprites, B = source.backgrounds;
    struct Entry {
      Serum_Block block;
      uint64_t bytes;      // of one element, in the cROM
      uint32_t count;
      uint32_t since;      // first header revision with the block
      uint8_t absentValue; // what libserum holds for it in an older cROM
    };
    // The blocks in file order, which is the order of Serum_Block.
    const Entry entries[] = {
        {SERUM_BLOCK_FRAME_HASH, 4, F, 14, 0},
        {SERUM_BLOCK_FRAME_SHAPE_MODE, 1, F, 14, 0},
        {SERUM_BLOCK_FRAME_MASK_ID, 1, F, 14, 0},
        {SERUM_BLOCK_COMPARISON_MASK, native, M, 14, 0},
        {SERUM_BLOCK_FRAME_HAS_EXTRA, 1, F, 14, 0},
        {SERUM_BLOCK_FRAME_COLORS, 2 * plane, F, 14, 0},
        {SERUM_BLOCK_FRAME_COLORS_EXTRA, 2 * extra, F, 14, 0},
        {SERUM_BLOCK_FRAME_DYNAMIC_MASK, plane, F, 14, 0},
        {SERUM_BLOCK_FRAME_DYNAMIC_MASK_EXTRA, extra, F, 14, 0},
        {SERUM_BLOCK_FRAME_DYNAMIC_COLORS, 2 * 32 * c, F, 14, 0},
        {SERUM_BLOCK_FRAME_DYNAMIC_COLORS_EXTRA, 2 * 32 * c, F, 14, 0},
        {SERUM_BLOCK_SPRITE_HAS_EXTRA, 1, S, 14, 0},
        {SERUM_BLOCK_FRAME_SPRITES, formatVersion >= 1 ? 2 * s : s, F, 14, 0},
        {SERUM_BLOCK_SPRITE_ORIGINAL, sprite, S, 14, 0},
        {SERUM_BLOCK_SPRITE_COLORS, 2 * sprite, S, 14, 0},
        {SERUM_BLOCK_SPRITE_MASK_EXTRA, sprite, S, 14, 0},
        {SERUM_BLOCK_SPRITE_COLORS_EXTRA, 2 * sprite, S, 14, 0},
        {SERUM_BLOCK_FRAME_ACTIVE, 1, F, 14, 0},
        {SERUM_BLOCK_FRAME_ROTATIONS, 2 * 64 * 4, F, 14, 0},
        {SERUM_BLOCK_FRAME_ROTATIONS_EXTRA, 2 * 64 * 4, F, 14, 0},
        {SERUM_BLOCK_SPRITE_DETECTION_DWORDS, 4 * 4, S, 14, 0},
        {SERUM_BLOCK_SPRITE_DETECTION_POSITIONS, 2 * 4, S, 14, 0},
        {SERUM_BLOCK_SPRITE_DETECTION_AREAS, 2 * 4 * 4, S, 14, 0},
        {SERUM_BLOCK_FRAME_TRIGGER, 4, F, 14, 0},
        {SERUM_BLOCK_FRAME_SPRITE_BOUNDS, 2 * s * 4, F, 14, 0},
        {SERUM_BLOCK_BACKGROUND_HAS_EXTRA, 1, B, 14, 0},
        {SERUM_BLOCK_BACKGROUND_COLORS, 2 * plane, B, 14, 0},
        {SERUM_BLOCK_BACKGROUND_COLORS_EXTRA, 2 * extra, B, 14, 0},
        {SERUM_BLOCK_FRAME_BACKGROUND_ID, 2, F, 14, 0},
        {SERUM_BLOCK_FRAME_BACKGROUND_MASK, plane, F, 14, 0},
        {SERUM_BLOCK_FRAME_BACKGROUND_MASK_EXTRA, extra, F, 14, 0},
        // No shadow: direction 0.
        {SERUM_BLOCK_FRAME_SHADOW_DIRECTIONS, 32, F, 15, 0},
        {SERUM_BLOCK_FRAME_SHADOW_COLORS, 2 * 32, F, 15, 0},
        {SERUM_BLOCK_FRAME_SHADOW_DIRECTIONS_EXTRA, 32, F, 15, 0},
        {SERUM_BLOCK_FRAME_SHADOW_COLORS_EXTRA, 2 * 32, F, 15, 0},
        {SERUM_BLOCK_SPRITE_DYNAMIC_COLORS, 2 * 9 * c, S, 18, 0},
        {SERUM_BLOCK_SPRITE_DYNAMIC_COLORS_EXTRA, 2 * 9 * c, S, 18, 0},
        // Not dynamic: 255, the value libserum's own tables start with.
        {SERUM_BLOCK_SPRITE_DYNAMIC_MASK, sprite, S, 18, 255},
        {SERUM_BLOCK_SPRITE_DYNAMIC_MASK_EXTRA, sprite, S, 18, 255},
        {SERUM_BLOCK_SPRITE_SHAPE_MODE, 1, S, 19, 0},
    };
    for (const Entry& entry : entries) {
      Block& block = blocks[entry.block];
      block.elementBytes = (size_t)entry.bytes;
      block.count = entry.count;
      block.absentValue = entry.absentValue;
      block.present = revision >= entry.since;
      block.narrowSprites =
          entry.block == SERUM_BLOCK_FRAME_SPRITES && formatVersion == 0;
      if (!block.present) continue;
      block.offset = pos;
      const uint64_t bytes = entry.bytes * entry.count;
      if (bytes > size - pos)
        return Fail("cut short: " + std::to_string(size) +
                    " bytes, and the header announces more");
      pos += bytes;
    }
    blocksEnd = pos;
    // Optional settings block after the last block: handed over as it is,
    // without its magic and size. libserum refuses a malformed payload.
    if (size - pos >= 8 && ReadAt<uint32_t>(data, pos) == kSettingsMagic) {
      const uint64_t announced = ReadAt<uint32_t>(data, pos + 4);
      if (announced > size - pos - 8) return Fail("cut in the settings block");
      source.settings = data + pos + 8;
      source.settingsSize = (size_t)announced;
      blocksEnd = pos + 8 + announced;
    }
    source.userData = this;
    source.fill = &Fill;
    return true;
  }

  static void SERUM_CALLBACK Fill(void* userData, Serum_Block block, uint32_t index,
                                  void* out, size_t size) {
    Crom& self = *static_cast<Crom*>(userData);
    if ((int)block < 0 || block >= SERUM_BLOCK_COUNT) {
      self.Fail("libserum asked for block " + std::to_string((int)block) +
                ", which this program does not know");
      return;
    }
    const Block& b = self.blocks[block];
    // An element without a byte (the extra plane of a colourisation that has
    // none): nothing to write, and libserum hands over no buffer for it.
    if (size == 0 || out == nullptr) return;
    if (!b.present) {
      // libserum hands the element over zeroed.
      if (b.absentValue != 0) memset(out, b.absentValue, size);
      return;
    }
    const size_t expected = b.narrowSprites ? 2 * b.elementBytes : b.elementBytes;
    if (index >= b.count || size != expected) {
      self.Fail("block " + std::to_string((int)block) + ": libserum asked for element " +
                std::to_string(index) + " of " + std::to_string(size) +
                " bytes, the cROM has " + std::to_string(b.count) + " of " +
                std::to_string(expected));
      return;
    }
    const uint8_t* element = self.data + b.offset + (uint64_t)index * b.elementBytes;
    if (b.narrowSprites) {
      uint16_t* wide = static_cast<uint16_t*>(out);
      for (size_t i = 0; i < b.elementBytes; ++i)
        wide[i] = element[i] == 255 ? SERUM_NO_SPRITE : element[i];
      return;
    }
    memcpy(out, element, size);
  }
};

bool g_quiet = false;

void SERUM_CALLBACK OnSerumLog(const char* format, va_list args, const void* /*userData*/) {
  if (!format || g_quiet) return;
  char buffer[1024];
  vsnprintf(buffer, sizeof(buffer), format, args);
  printf("  [libserum] %s\n", buffer);
}

double Seconds(std::chrono::steady_clock::time_point from) {
  return std::chrono::duration<double>(std::chrono::steady_clock::now() - from).count();
}

bool EndsWithNoCase(const std::string& text, const char* ending) {
  const size_t length = strlen(ending);
  return text.size() >= length &&
         strcasecmp(text.c_str() + text.size() - length, ending) == 0;
}

}  // namespace

int main(int argc, char** argv) {
  const char* inputPath = nullptr;
  const char* outputArgument = nullptr;
  for (int i = 1; i < argc; ++i) {
    if (!strcmp(argv[i], "--quiet"))
      g_quiet = true;
    else if (!inputPath)
      inputPath = argv[i];
    else if (!outputArgument)
      outputArgument = argv[i];
    else
      inputPath = nullptr, i = argc;  // too many arguments
  }
  if (!inputPath || !outputArgument) {
    fprintf(stderr,
            "usage: %s [--quiet] <rom>.cRZ|<rom>.cROM <output>\n"
            "  <output>: the .cROMc to write, or a folder: <output>/<rom>/<rom>.cROMc\n",
            argv[0]);
    return 2;
  }
  const auto start = std::chrono::steady_clock::now();

  Mapping file;
  if (!file.Open(inputPath)) return 1;
  std::vector<uint8_t> inflated;
  Crom crom;
  if (file.size >= 4 && ReadAt<uint32_t>(file.data, 0) == 0x04034b50) {
    std::string entry;
    if (!ExtractFirstZipEntry(file.data, file.size, inflated, entry)) {
      fprintf(stderr, "%s: cannot read the cROM out of this zip archive\n", inputPath);
      return 1;
    }
    if (!g_quiet)
      printf("%s: zip entry %s, %zu bytes\n", inputPath, entry.c_str(), inflated.size());
    crom.data = inflated.data();
    crom.size = inflated.size();
  } else {
    crom.data = file.data;
    crom.size = file.size;
  }
  const double readSeconds = Seconds(start);
  if (!crom.Parse()) {
    fprintf(stderr, "%s: %s\n", inputPath, crom.error.c_str());
    return 1;
  }
  const Serum_Colorization_Source& source = crom.source;
  if (!g_quiet) {
    printf("cROM \"%s\": header revision %u, format version %u, %u frame(s) %ux%u "
           "(extra %ux%u), %u levels, %u mask(s), %u sprite(s), %u background(s), "
           "settings block %zu byte(s)\n",
           source.romName, crom.revision, crom.formatVersion, source.frames,
           source.width, source.height, source.widthExtra, source.heightExtra,
           source.colors, source.comparisonMasks, source.sprites,
           (unsigned)source.backgrounds, source.settingsSize);
    if (crom.blocksEnd != crom.size)
      printf("note: %llu byte(s) after the last block are not used\n",
             (unsigned long long)(crom.size - crom.blocksEnd));
  }

  std::filesystem::path target(outputArgument);
  if (!EndsWithNoCase(outputArgument, ".cromc")) {
    if (source.romName[0] == '\0' || strchr(source.romName, '/') ||
        strchr(source.romName, '\\')) {
      fprintf(stderr, "%s: the ROM name in the cROM cannot name a folder\n", inputPath);
      return 1;
    }
    target = target / source.romName / (std::string(source.romName) + ".cROMc");
  }
  std::error_code ignored;
  if (target.has_parent_path())
    std::filesystem::create_directories(target.parent_path(), ignored);
  // Written under another name first: a conversion that fails leaves the
  // .cROMc of an earlier run as it was.
  const std::filesystem::path temporary = target.string() + ".tmp";

  Serum_SetLogCallback(OnSerumLog, nullptr);
  const auto concentrateStart = std::chrono::steady_clock::now();
  const bool written =
      Serum_ConcentrateFromSource(&source, temporary.string().c_str()) &&
      crom.error.empty();
  const double concentrateSeconds = Seconds(concentrateStart);
  if (!written) {
    const char* reason = Serum_GetLastErrorMessage();
    fprintf(stderr, "%s: no .cROMc written: %s\n", inputPath,
            !crom.error.empty() ? crom.error.c_str()
            : reason && reason[0] ? reason
                                  : "libserum gave no reason");
    std::filesystem::remove(temporary, ignored);
    return 1;
  }
  std::error_code renameError;
  std::filesystem::rename(temporary, target, renameError);
  if (renameError) {
    fprintf(stderr, "cannot rename %s: %s\n", temporary.string().c_str(),
            renameError.message().c_str());
    std::filesystem::remove(temporary, ignored);
    return 1;
  }

  struct rusage usage {};
  getrusage(RUSAGE_SELF, &usage);
  printf("%s: %ju bytes, libserum %s, read %.2f s, concentrate %.2f s, "
         "peak memory %.1f MiB\n",
         target.string().c_str(), (uintmax_t)std::filesystem::file_size(target),
         Serum_GetVersion(), readSeconds, concentrateSeconds,
         usage.ru_maxrss / 1024.0);
  return 0;
}
