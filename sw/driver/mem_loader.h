// sw/driver/mem_loader.h —— 把镜像/数据铺进 GPU 地址空间, 并在本地先校验镜像头
//
// 为什么需要它: 镜像原来是在 host 代码里"边读文件边 ram_write / st_global"散着做的,
// 两边各一份(sim/simulator 的 load_image() 与 sim/run-sim/tb_main.cpp 的 load_image())。
// 现在只有一份实现, 后端差异全在 CpPort 里。
//
// 它与 CP 的分工(CMDS §8 / cp.md §9):
//   · 驱动负责把镜像字节铺到 src 地址, 并把镜像头解析出来(entry/size/flags);
//   · CP 的 LOAD_KERNEL 自己再校验一遍(魔数/大小/CRC)并装进指令 SRAM。
// 所以驱动侧的 parse 是"早失败": 镜像坏了不必等到 CP 报 CMD_ERROR 才知道。

#pragma once

#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

#include "driver/cp_port.h"
#include "driver/cmd_builder.h"

namespace gpu {
namespace driver {

// ---------------------------------------------------------------- 字节流上传

// 4B 字数组: 直接铺开
inline uint32_t upload_words(CpPort& port, uint32_t addr, const std::vector<uint32_t>& words)
{
    for (size_t i = 0; i < words.size(); ++i) port.poke(addr + uint32_t(i * 4), words[i]);
    return uint32_t(words.size() * 4);
}

// 任意字节流(小端拼字, 末尾不足 4B 的部分补 0 —— 镜像永远是 4B 对齐的)
inline uint32_t upload_bytes(CpPort& port, uint32_t addr, const std::vector<uint8_t>& bytes)
{
    for (size_t i = 0; i < bytes.size(); i += 4) {
        uint32_t w = 0;
        for (size_t b = 0; b < 4 && i + b < bytes.size(); ++b) w |= uint32_t(bytes[i + b]) << (8 * b);
        port.poke(addr + uint32_t(i), w);
    }
    return uint32_t((bytes.size() + 3) / 4 * 4);
}

// 从文件读一段字节铺到 addr; 返回写入字节数(0 = 打开/读取失败)
inline uint32_t upload_file(CpPort& port, uint32_t addr, const std::string& path)
{
    std::FILE* f = std::fopen(path.c_str(), "rb");
    if (!f) return 0;
    std::vector<uint8_t> buf;
    uint8_t chunk[4096];
    size_t n;
    while ((n = std::fread(chunk, 1, sizeof(chunk), f)) > 0) buf.insert(buf.end(), chunk, chunk + n);
    std::fclose(f);
    return upload_bytes(port, addr, buf);
}

inline bool read_file(const std::string& path, std::vector<uint8_t>* out)
{
    std::FILE* f = std::fopen(path.c_str(), "rb");
    if (!f) return false;
    out->clear();
    uint8_t chunk[4096];
    size_t n;
    while ((n = std::fread(chunk, 1, sizeof(chunk), f)) > 0) out->insert(out->end(), chunk, chunk + n);
    std::fclose(f);
    return true;
}

// ---------------------------------------------------------------- 镜像头

// 镜像头(前 32B = 8 字), 与 cp.md §9.2 一一对应
struct ImageHeader {
    uint32_t magic       = 0;   // w0: 应为 0x5347_4B31("SGK1")
    uint32_t entry_off   = 0;   // w1: 内核入口相对镜像起始的字节偏移(>= 32, 4B 对齐)
    uint32_t size_bytes  = 0;   // w2: 镜像总字节数(必须等于 LOAD_KERNEL 的 w3)
    uint32_t flags       = 0;   // w3: kernel_flags, LAUNCH 时逐位比对
    uint32_t crc32       = 0;   // w4: 覆盖 [entry_off, size) 的 CRC32
    uint32_t payload     = 0;   // w5: size_bytes - entry_off
    uint32_t reserved[2] = {0, 0};  // w6/w7: 必须为 0
};

// CRC32(IEEE, 与 hw/rtl/cp/crc32_word.sv 同一多项式 0xEDB88320, 初值/终值取反)
inline uint32_t crc32_bytes(const uint8_t* p, size_t n, uint32_t c = 0xFFFF'FFFFu)
{
    for (size_t i = 0; i < n; ++i) {
        c ^= p[i];
        for (int b = 0; b < 8; ++b) c = (c >> 1) ^ (0xEDB8'8320u & (0u - (c & 1u)));
    }
    return c ^ 0xFFFF'FFFFu;      // 反射算法的终值取反(与 crc32_word.sv 的 `crc = ~c` 一致)
}

inline ImageHeader parse_header(const std::vector<uint8_t>& b)
{
    ImageHeader h;
    const uint32_t* w = reinterpret_cast<const uint32_t*>(b.data());   // 小端对齐读
    if (b.size() >= cmd::IMG_HDR_BYTES) {
        h.magic = w[0]; h.entry_off = w[1]; h.size_bytes = w[2]; h.flags = w[3];
        h.crc32 = w[4]; h.payload = w[5];   h.reserved[0] = w[6]; h.reserved[1] = w[7];
    }
    return h;
}

enum class ImageError {
    kOk = 0,
    kTooSmall,      // 不足 32B 头
    kMagic,         // 魔数不是 SGK1
    kEntryAlign,    // entry_off 不是 4B 对齐 / < 32 / > size
    kSizeMismatch,  // 头的 size 与实际文件长度不符
    kPayload,       // w5 != size - entry_off
    kReserved,      // w6/w7 非 0
    kCrc,           // CRC32 不符
};

inline const char* image_error_name(ImageError e)
{
    switch (e) {
    case ImageError::kOk:          return "ok";
    case ImageError::kTooSmall:    return "镜像不足 32 字节(缺少镜像头)";
    case ImageError::kMagic:       return "镜像魔数不是 SGK1";
    case ImageError::kEntryAlign:  return "entry_off 不合法(需 4B 对齐、>=32、<=size)";
    case ImageError::kSizeMismatch:return "镜像头的 size 与文件长度不符";
    case ImageError::kPayload:     return "镜像头的 payload_bytes != size - entry_off";
    case ImageError::kReserved:    return "镜像头的保留字(w6/w7)非 0";
    case ImageError::kCrc:         return "镜像 CRC 不符(只覆盖 entry_off 起的指令区)";
    }
    return "?";
}

// 校验一份镜像(与 CP 的 LOAD_KERNEL/ST_LOADK_ND 判据一致, 但更早失败)
inline ImageError check_image(const std::vector<uint8_t>& b, const ImageHeader& h, uint32_t expect_size = 0)
{
    if (b.size() < cmd::IMG_HDR_BYTES)                              return ImageError::kTooSmall;
    if (h.magic != cmd::IMG_MAGIC)                return ImageError::kMagic;
    if ((h.entry_off & 3u) || h.entry_off < cmd::IMG_HDR_BYTES || h.entry_off > h.size_bytes)
        return ImageError::kEntryAlign;
    if (h.size_bytes != b.size())                   return ImageError::kSizeMismatch;
    if (expect_size && h.size_bytes != expect_size) return ImageError::kSizeMismatch;
    if (h.payload != h.size_bytes - h.entry_off)    return ImageError::kPayload;
    if (h.reserved[0] || h.reserved[1])             return ImageError::kReserved;
    if (crc32_bytes(b.data() + h.entry_off, h.size_bytes - h.entry_off) != h.crc32)
        return ImageError::kCrc;
    return ImageError::kOk;
}

// 读文件 + 校验 + 铺到 src_addr。成功时返回 kOk 并填好 header(entry/size/flags 给 LAUNCH 用)
inline ImageError load_image(CpPort& port, uint32_t src_addr, const std::string& path, ImageHeader* out)
{
    std::vector<uint8_t> bytes;
    if (!read_file(path, &bytes))           return ImageError::kTooSmall;   // 打不开
    const ImageHeader h = parse_header(bytes);
    const ImageError e = check_image(bytes, h);
    if (out) *out = h;
    if (e != ImageError::kOk) return e;
    upload_bytes(port, src_addr, bytes);
    return ImageError::kOk;
}

}  // namespace driver
}  // namespace gpu
