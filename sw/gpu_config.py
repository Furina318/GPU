"""Read shared RTL constants for the assembler and export the C++ interface."""
import argparse
from pathlib import Path
import re
import tempfile

SW = Path(__file__).resolve().parent
DEFINES = SW.parent / "hw/rtl/defines.vh"
HEADER = SW / "generated/gpu_config.h"


def read_config(path=DEFINES):
    text = path.read_text(encoding="utf-8")
    start, end = "// GPU_CONFIG_BEGIN", "// GPU_CONFIG_END"
    if text.count(start) != 1 or text.count(end) != 1 or text.index(start) >= text.index(end):
        raise ValueError(f"{path}: missing or misplaced GPU_CONFIG markers")
    values, types, registers = {}, {}, {}
    for line in text.split(start)[1].split(end)[0].splitlines():
        code, _, note = line.partition("//")
        if not code.strip():
            continue
        m = re.fullmatch(r"\s*`define\s+([A-Z][A-Z_0-9]*)\s+(?:(\d+)'([dh]))?([0-9a-fA-F_]+)\s*", code)
        if not m:
            raise ValueError(f"{path}: expected a single integer literal in {line}")
        name, width, radix, digits = m.groups()
        if name in values:
            raise ValueError(f"duplicate definition: {name}")
        n = int(digits.replace("_", ""), 16 if radix == "h" else 10)
        bits = int(width) if width else 31
        if not 1 <= bits <= 32 or n >= (1 << bits):
            raise ValueError(f"out of range: {line}")
        values[name] = n
        types[name] = "int" if not width else "std::uint32_t"
        if name.startswith("MMIO_") and name not in ("MMIO_BASE", "MMIO_END"):
            if bits != 8 or n % 4 or note.strip() not in ("R", "W", "R/W"):
                raise ValueError(f"{name}: expected an aligned 8-bit offset and R, W or R/W")
            registers[name] = note.strip()
        if name.startswith("GFX_REG_") and (bits != 16 or n % 4):
            raise ValueError(f"{name}: expected an aligned 16-bit offset")
        if name.startswith("CMD_") and not name.startswith("CMD_QUEUE_") and (bits != 8 or n >= 128):
            raise ValueError(f"{name}: expected a non-vendor 8-bit opcode")
    validate(values, registers)
    return values, types, registers


def validate(v, registers):
    for group in (registers, [k for k in v if k.startswith("GFX_REG_")],
                  [k for k in v if k.startswith("CMD_") and not k.startswith("CMD_QUEUE_")]):
        used = {}
        for key in group:
            if v[key] in used:
                raise ValueError(f"duplicate value: {key} and {used[v[key]]}")
            used[v[key]] = key
    for prefix, limit in (("FLAG_", 4), ("CFLAG_", 4), ("IRQ_BIT_", 8),
                          ("SMERR_", 16), ("CPERR_", 16), ("GFXERR_", 16),
                          ("CP_STATUS_BIT_", 32)):
        entries = [n for k, n in v.items() if k.startswith(prefix)]
        if len(set(entries)) != len(entries) or any(n >= limit for n in entries):
            raise ValueError(f"duplicate or invalid {prefix} encoding")
    # These opcode groups index fixed-length command tables in both drivers.
    for prefix, names in (("CMD_2D_", "FILL BLIT DRAW SET_REG FLUSH DRAW_INDEXED BLIT_STRETCH SET_PALETTE"),
                          ("CMD_3D_", "SET_REG CLEAR DRAW")):
        codes = [v[prefix + name] for name in names.split()]
        if any(code != codes[0] + i for i, code in enumerate(codes)):
            raise ValueError(f"{prefix} opcodes must be consecutive in protocol order")
    if v["IMG_HDR_BYTES"] != 8 * 4:
        raise ValueError("SGK1 requires an eight-word header")
    if not 0 < v["SEM_COUNT"] <= min(v["SEM_NONE"], v["SEM_SIZE"] // 4):
        raise ValueError("invalid semaphore count or sentinel")
    if not 0 < v["PARAMS_MAX_WORDS"] <= v["CONST_SIZE"] // 4:
        raise ValueError("PARAMS limit must fit the constant region")
    if v["MMIO_BASE"] != 0 or v["MMIO_END"] != 4096:
        raise ValueError("the AXI-Lite register decoder uses a 12-bit offset at address 0")
    end = v["MMIO_END"]
    for area in ("CMD_QUEUE", "CONST", "KERNEL_IMG", "SEM"):
        base, size = v[area + "_BASE"], v[area + "_SIZE"]
        if base < end or base % 4 or size == 0 or size % 4:
            raise ValueError(f"{area}: overlapping, empty or unaligned region")
        end = base + size
    if end > v["FB_BASE"] or v["FB_BASE"] >= v["DDR_BASE"]:
        raise ValueError("invalid SEM, framebuffer or DDR range")
    if v["CONST_BASE"] % 4096 or v["FB_BASE"] % 4096:
        raise ValueError("kernel LUI bases must be page aligned")
    if v["CMD_QUEUE_SIZE"] % 64 or v["CMD_QUEUE_BASE"] % 64:
        raise ValueError("command ring must be 64-byte aligned")
    if not 0 < v["WARPS_PER_SM"] * v["NUM_SM"] <= 8:
        raise ValueError("the warp ID port is three bits wide")
    if v["KERNEL_IMG_SIZE"] < v["INSTR_SRAM_SIZE"]:
        raise ValueError("kernel image slot is smaller than instruction SRAM")
    for key in ("SHARED_BANKS", "SHARED_MEM_SIZE", "INSTR_SRAM_SIZE"):
        if not v[key] or v[key] & (v[key] - 1):
            raise ValueError(f"{key} must be a power of two")
    if v["SHARED_BANKS"] < 2 or v["SHARED_MEM_SIZE"] < v["SHARED_BANKS"] * 8:
        raise ValueError("shared SRAM needs multiple banks with at least two words each")


def render(config):
    values, types, registers = config
    lines = ["// Generated by sw/gpu_config.py from hw/rtl/defines.vh. Do not edit.",
             "#pragma once", "#include <cstdint>", "", "namespace gpu::cfg {"]
    for key, n in values.items():
        literal = str(n) if types[key] == "int" else f"0x{n:x}u"
        lines.append(f"inline constexpr {types[key]} {key} = {literal};")
    lines += ["inline constexpr int MAX_WARPS = NUM_SM * WARPS_PER_SM;", "",
              "struct Register { std::uint32_t off; const char* name; const char* attr; };",
              "inline constexpr Register registers[] = {"]
    lines.extend(f'    {{{key}, "{key[5:]}", "{attr}"}},' for key, attr in registers.items())
    return "\n".join(lines + ["};", "}  // namespace gpu::cfg", ""])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="report a stale header without writing")
    args = parser.parse_args()
    try:
        content = render(read_config())
    except (ValueError, KeyError) as exc:
        parser.error(str(exc))
    if HEADER.exists() and HEADER.read_text(encoding="utf-8") == content:
        return
    if args.check:
        parser.error(f"{HEADER} is stale, run python3 sw/gpu_config.py")
    HEADER.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=HEADER.parent, delete=False) as f:
        f.write(content)
    temp = Path(f.name)
    temp.chmod(0o644)
    temp.replace(HEADER)


if __name__ == "__main__":
    main()
