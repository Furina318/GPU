"""HDMI text cells shared with video/chat.S. Use the SDL monitor's glyphs."""
from pathlib import Path
import shutil
import struct
import subprocess

from display import PAPER, INK, WHITE, raster
from uart_plan import checksum

BUILD = Path(__file__).resolve().parents[2]/"build/navigator7020"
FONT = [v for i in range(128) for v in b"\0"+raster(chr(i))+b"\0"]
COLORS = (INK, WHITE, 0xff32515a)


def printable(text):
    return "".join(c if " " <= c <= "~" else " " if c.isspace() else "?" for c in text)


def layout(text):
    grid = [32]*1200

    def put(row, s, color=0):
        pos = row*40+2
        grid[pos:pos+len(s)] = [ord(c) | (color << 8) for c in s]

    for row, label in ((1, "INPUT"), (12, "OUTPUT")):
        put(row, "-"*36, 2)
        put(row, label+" ")
    text = printable(text)
    if len(text) > 288:
        text = "..."+text[-285:]
    for i in range(0, len(text), 36):
        put(3+i//36, text[i:i+36], 1)
    put(28, "miniGPU  /  TinyGPT     Zynq-7020", 2)
    return grid


def labels_for(tokenizer):
    labels = []
    for token in range(1024):
        s = printable(tokenizer.decode([token], skip_special_tokens=False))
        labels.append(s if 1 <= len(s) <= 16 else "?")
    return labels


def assets(directory, grid, labels):
    shutil.copyfile(BUILD/"chat.bin", directory/"chat.bin")
    (directory/"grid.bin").write_bytes(struct.pack("<2224I", *FONT, *grid))
    with (directory/"labels.bin").open("wb") as out:
        for s in labels:
            out.write(struct.pack("<17I", len(s), *map(ord, s), *([0]*(16-len(s)))))


def expected(grid, output, step):
    cells = grid.copy()
    page = max(0, len(output)-1)//504
    for i, c in enumerate(output[504*page:]):
        row, col = divmod(i, 36)
        cells[562+row*40+col] = ord(c)
    pixels = []
    for row in range(30):
        for y in range(8):
            for cell in cells[row*40:row*40+40]:
                start = (cell & 127)*8
                color = COLORS[cell >> 8]
                pixels.extend(color if v & (1 << y) else PAPER for v in FONT[start:start+8])
    return f"FRAME {step:08x} {pixels[0]:08x} {len(pixels)-pixels.count(pixels[0]):08x} {checksum(pixels):08x}"


def preview(directory, grid):
    # Show the first prompt before transferring the much larger model.
    plan = directory/"preview.bin"
    subprocess.run([BUILD/"kernel-pack", BUILD/"chat.bin", plan, "1", "4", "none", "0", "0"],
                   check=True)
    prefix = b"".join(struct.pack("<II", 0x18380000+4*i, v) for i, v in enumerate(FONT+grid))
    plan.write_bytes(prefix + plan.read_bytes())
    return plan
