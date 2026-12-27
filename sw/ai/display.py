"""Pack token labels for the optional 2D preview. No host font dependencies."""
from array import array
import re
import sys

# Five-bit rows, top to bottom. The eighth row and sixth column are spacing.
# Use the native Unicode transcript for characters outside this small alphabet.
ROWS = {
    " ": (0,)*7, ".": (0, 0, 0, 0, 0, 6, 6), ",": (0, 0, 0, 0, 6, 6, 4),
    "!": (4, 4, 4, 4, 4, 0, 4), "?": (14, 17, 1, 2, 4, 0, 4),
    "'": (4, 4, 8, 0, 0, 0, 0), '"': (10, 10, 10, 0, 0, 0, 0),
    ":": (0, 6, 6, 0, 6, 6, 0), ";": (0, 6, 6, 0, 6, 6, 4),
    "-": (0, 0, 0, 31, 0, 0, 0), "/": (1, 1, 2, 4, 8, 16, 16),
    "(": (2, 4, 8, 8, 8, 4, 2), ")": (8, 4, 2, 2, 2, 4, 8),
    "<": (0, 2, 4, 8, 4, 2, 0), ">": (0, 8, 4, 2, 4, 8, 0),
    "|": (4,)*7, "+": (0, 4, 4, 31, 4, 4, 0), "=": (0, 0, 31, 0, 31, 0, 0),
    "#": (10, 10, 31, 10, 31, 10, 10), "$": (4, 15, 20, 14, 5, 30, 4),
    "%": (25, 25, 2, 4, 8, 19, 19), "&": (12, 18, 20, 8, 21, 18, 13),
    "*": (0, 4, 21, 14, 21, 4, 0), "@": (14, 17, 23, 21, 23, 16, 15),
    "[": (14, 8, 8, 8, 8, 8, 14), "]": (14, 2, 2, 2, 2, 2, 14),
    "^": (4, 10, 17, 0, 0, 0, 0), "_": (0, 0, 0, 0, 0, 0, 31),
    chr(92): (16, 16, 8, 4, 2, 1, 1), chr(96): (8, 4, 0, 0, 0, 0, 0),
    "{": (3, 4, 4, 8, 4, 4, 3), "}": (24, 4, 4, 2, 4, 4, 24),
    "~": (0, 0, 8, 21, 2, 0, 0),
    "0": (14, 17, 19, 21, 25, 17, 14), "1": (4, 12, 4, 4, 4, 4, 14),
    "2": (14, 17, 1, 2, 4, 8, 31), "3": (30, 1, 1, 14, 1, 1, 30),
    "4": (2, 6, 10, 18, 31, 2, 2), "5": (31, 16, 16, 30, 1, 1, 30),
    "6": (14, 16, 16, 30, 17, 17, 14), "7": (31, 1, 2, 4, 4, 8, 8),
    "8": (14, 17, 17, 14, 17, 17, 14), "9": (14, 17, 17, 15, 1, 1, 14),
    "A": (14, 17, 17, 31, 17, 17, 17), "B": (30, 17, 17, 30, 17, 17, 30),
    "C": (15, 16, 16, 16, 16, 16, 15), "D": (30, 17, 17, 17, 17, 17, 30),
    "E": (31, 16, 16, 30, 16, 16, 31), "F": (31, 16, 16, 30, 16, 16, 16),
    "G": (14, 17, 16, 23, 17, 17, 15), "H": (17, 17, 17, 31, 17, 17, 17),
    "I": (14, 4, 4, 4, 4, 4, 14), "J": (7, 2, 2, 2, 2, 18, 12),
    "K": (17, 18, 20, 24, 20, 18, 17), "L": (16, 16, 16, 16, 16, 16, 31),
    "M": (17, 27, 21, 21, 17, 17, 17), "N": (17, 25, 25, 21, 19, 19, 17),
    "O": (14, 17, 17, 17, 17, 17, 14), "P": (30, 17, 17, 30, 16, 16, 16),
    "Q": (14, 17, 17, 17, 21, 18, 13), "R": (30, 17, 17, 30, 20, 18, 17),
    "S": (15, 16, 16, 14, 1, 1, 30), "T": (31, 4, 4, 4, 4, 4, 4),
    "U": (17, 17, 17, 17, 17, 17, 14), "V": (17, 17, 17, 17, 17, 10, 4),
    "W": (17, 17, 17, 21, 21, 21, 10), "X": (17, 17, 10, 4, 10, 17, 17),
    "Y": (17, 17, 10, 4, 4, 4, 4), "Z": (31, 1, 2, 4, 8, 16, 31),
    "a": (0, 0, 14, 1, 15, 17, 15), "b": (16, 16, 30, 17, 17, 17, 30),
    "c": (0, 0, 15, 16, 16, 16, 15), "d": (1, 1, 15, 17, 17, 17, 15),
    "e": (0, 0, 14, 17, 31, 16, 14), "f": (3, 4, 4, 14, 4, 4, 4),
    "g": (0, 15, 17, 17, 15, 1, 14), "h": (16, 16, 30, 17, 17, 17, 17),
    "i": (4, 0, 12, 4, 4, 4, 14), "j": (2, 0, 6, 2, 2, 18, 12),
    "k": (16, 16, 18, 20, 24, 20, 18), "l": (12, 4, 4, 4, 4, 4, 14),
    "m": (0, 0, 26, 21, 21, 21, 21), "n": (0, 0, 30, 17, 17, 17, 17),
    "o": (0, 0, 14, 17, 17, 17, 14), "p": (0, 30, 17, 17, 30, 16, 16),
    "q": (0, 15, 17, 17, 15, 1, 1), "r": (0, 0, 22, 25, 16, 16, 16),
    "s": (0, 0, 15, 16, 14, 1, 30), "t": (4, 4, 14, 4, 4, 4, 3),
    "u": (0, 0, 17, 17, 17, 17, 15), "v": (0, 0, 17, 17, 17, 10, 4),
    "w": (0, 0, 17, 17, 21, 21, 10), "x": (0, 0, 17, 10, 4, 10, 17),
    "y": (0, 17, 17, 17, 15, 1, 14), "z": (0, 0, 31, 2, 4, 8, 31),
}


def raster(text):
    return bytes(sum(((row >> x) & 1) << y for y, row in enumerate(ROWS.get(ch, ROWS["?"])))
                 for ch in text for x in range(5, -1, -1))


# One source for the SDL editing preview and the initial GPU scanout image.
WIDTH, HEIGHT, LEFT = 480, 270, 18
COLS = (WIDTH - 2*LEFT)//6
PAPER, INK, WHITE = 0xff102a31, 0xff80efcb, 0xfff0f5ee


def draw_columns(pixels, x, y, masks, color=INK):
    if not (0 <= x <= WIDTH-len(masks) and 0 <= y <= HEIGHT-8):
        raise ValueError("字形超出帧缓冲")
    for col, mask in enumerate(masks):
        for row in range(8):
            pixels[(y+row)*WIDTH+x+col] = color if mask & (1 << row) else PAPER


def clear_output(pixels, top):
    if not 0 <= top < HEIGHT:
        raise ValueError("无效输出区域")
    pixels[top*WIDTH:] = array("I", [PAPER]) * (WIDTH*(HEIGHT-top))


def monitor(prompt, cursor=None):
    pixels = array("I", [PAPER]) * (WIDTH*HEIGHT)
    if sys.byteorder != "little" or pixels.itemsize != 4:
        raise ValueError("显示要求小端 32 位像素")
    text = prompt.replace("\n", " ").replace("\t", " ")
    if len(text) >= COLS*12:
        raise ValueError(f"屏幕最多容纳 {COLS*12-1} 个输入字符")

    def title(label, y):
        draw_columns(pixels, LEFT, y, raster(label))
        for x in range(LEFT+len(label)*6+9, WIDTH-LEFT):
            pixels[(y+3)*WIDTH+x] = 0xff32515a

    title("INPUT", 17)
    for i in range(0, len(text), COLS):
        draw_columns(pixels, LEFT, 36+10*(i//COLS), raster(text[i:i+COLS]), WHITE)
    if cursor is not None:
        x, y = LEFT+6*(cursor % COLS), 36+10*(cursor//COLS)
        for row in range(8):
            pixels[(y+row)*WIDTH+x] = INK
    top = max(98, 36+10*(len(text)//COLS+1)+36)
    title("OUTPUT", top-19)
    return pixels, top


def write_display(directory, mode, tokenizer, screen_text=None, *, reuse=False):
    if reuse and screen_text is not None:
        pixels, top = monitor(screen_text)
        (directory/"prompt.argb").write_bytes(pixels.tobytes())
        with (directory/"display.bin").open("r+b") as out:
            out.seek(-1, 2)
            out.write(bytes([top]))
        return
    with (directory/"display.bin").open("wb") as out:
        out.write(bytes([{"serial": 1, "overlap": 2}[mode]]))
        for token in range(1024):
            label = (tokenizer.decode([token], skip_special_tokens=False)
                     if tokenizer is not None else f"{token} ")
            newline = screen_text is not None and label.endswith("\n")
            label = label.replace("\n", " ").replace("\t", " ")
            data = raster(label if 1 <= len(label) <= 16 else "?")
            out.write(bytes([len(data) | (128 if newline else 0)]) + data)
        if screen_text is not None:
            pixels, top = monitor(screen_text)
            (directory/"prompt.argb").write_bytes(pixels.tobytes())
            out.write(bytes([top]))


FRAME = re.compile(r"Frame (\d+) id=(\d+) x=(\d+) y=(\d+) bits=([0-9a-f]+)$")
CLEAR = re.compile(r"Clear y=(\d+)$")


def check_screen(directory, log):
    pixels = array("I")
    pixels.frombytes((directory/"prompt.argb").read_bytes())
    for line in log:
        if m := CLEAR.fullmatch(line):
            clear_output(pixels, int(m[1]))
        if m := FRAME.fullmatch(line):
            draw_columns(pixels, int(m[3]), int(m[4]), bytes.fromhex(m[5]))
    if pixels.tobytes() != (directory/"device/screen.argb").read_bytes():
        raise ValueError("输入与增量字形合成的画面和设备帧缓冲不同")
