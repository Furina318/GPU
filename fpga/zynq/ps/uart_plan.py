"""Block protocol for the Cortex-A9 host. Offsets and lengths count words."""
import struct
import zlib


def checksum(words):
    value = 2166136261
    for word in words:
        value = ((value ^ word) * 16777619) & 0xffffffff
    return value


def encode(words):
    data = bytearray()
    i = 0
    while i < len(words):
        j = i + 2
        while j < len(words) and words[j] == words[j-2] + 4:
            j += 2
        n = (j-i)//2
        data.extend(struct.pack(f"<II{n}I", words[i], n, *words[i+1:j:2]))
        i = j
    return data


class Upload:
    def __init__(self, data, *, resident=False, verbose=True, kernel=False, stream=False):
        if not data or len(data) % 8 or len(data) > 0x1000000:
            raise ValueError("invalid plan length")
        self.words = struct.unpack(f"<{len(data)//4}I", data)
        self.data = memoryview(data)
        self.kernel = kernel
        self.stream = stream
        self.resident = resident
        self.verbose = verbose
        self.crc = False
        self.pos = 0
        self.sent = 0
        self.ready = False

    def reply(self, line):
        if line.endswith((b"TINYGPU READY", b"TINYGPU READY 2", b"KERNEL READY 2", b"KERNEL READY 3")):
            if self.kernel != line.endswith((b"KERNEL READY 2", b"KERNEL READY 3")):
                raise ValueError("ARM 程序类型不匹配，请重新加载对应的 ELF")
            if self.stream and not line.endswith(b"KERNEL READY 3"):
                raise ValueError("连续运行需要新版 kernel.elf，请用 --hdmi 重新加载")
            self.crc = line.endswith((b" 2", b" 3"))
            if self.resident and not self.crc:
                raise ValueError("请重新构建 tiny_uart.elf 以支持多轮推理")
            self.ready = True
            self.pos = 0
            total = zlib.crc32(self.data) if self.crc else checksum(self.words)
            return struct.pack("<II", len(self.words) | (int(self.resident) << 31), total)
        if not self.ready or not line.startswith((b"BLOCK ", b"PAGE ")):
            return None
        kind, offset, value = line.split()
        if int(offset, 16) != self.pos or self.done:
            raise ValueError("unexpected board offset")
        page = kind == b"PAGE"
        if page and (not self.resident or self.pos % 65536):
            raise ValueError("unexpected page query")
        end = min(len(self.words), self.pos + (65536 if page else 512))
        actual = (zlib.crc32(self.data[self.pos*4:end*4]) if self.crc
                  else checksum(self.words[self.pos:end]))
        if actual == int(value, 16):
            self.pos = end
            if self.verbose and (self.pos % 65536 == 0 or self.done):
                print(f"Checked {self.pos*4}/{len(self.words)*4} bytes, sent {self.sent} blocks", flush=True)
            return struct.pack("<I", 0)
        if page:
            return struct.pack("<I", 1)
        self.sent += 1
        return struct.pack("<I", 1) + encode(self.words[self.pos:end])

    @property
    def done(self):
        return self.pos == len(self.words)
