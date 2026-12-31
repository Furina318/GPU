"""Host-side checks. Run with python3 -m unittest discover -s fpga/zynq/ps."""
import struct
import unittest
import zlib

from chat import context_ids, parse_tokens
import hdmi_chat
from uart_plan import Upload, checksum


class Conversation(unittest.TestCase):
    def test_hdmi_font_and_layout(self):
        self.assertEqual(len(hdmi_chat.FONT), 128*8)
        grid = hdmi_chat.layout("Once upon a time, a little rabbit")
        self.assertEqual(len(grid), 1200)
        self.assertEqual(hdmi_chat.expected(grid, "", 0),
                         "FRAME 00000000 ff102a31 0000043b 7fc12b2c")
        self.assertEqual(hdmi_chat.expected(grid, " was very", 2),
                         "FRAME 00000002 ff102a31 00000490 549366c6")
        self.assertEqual(hdmi_chat.printable("Hi\n世界"), "Hi ??")
        self.assertEqual(hdmi_chat.layout("a"*289), hdmi_chat.layout("..."+"a"*285))

    def test_hdmi_pages(self):
        grid = hdmi_chat.layout("Short prompt")
        self.assertNotEqual(hdmi_chat.expected(grid, "x"*504, 100),
                            hdmi_chat.expected(grid, "", 100))
        self.assertEqual(hdmi_chat.expected(grid, "x"*504+"a", 100),
                         hdmi_chat.expected(grid, "a", 100))

    def test_context(self):
        self.assertEqual(context_ids([1, 2, 3], [4, 5], 2, 5), [2, 3, 4, 5])
        self.assertEqual(context_ids([1, 2], [], 2, 5), [1, 2])
        self.assertEqual(context_ids([], [1], 5, 5), [1])
        with self.assertRaises(ValueError):
            context_ids([], [1, 2], 5, 5)
        with self.assertRaises(ValueError):
            context_ids([], [], 1, 5)

    def test_transcript(self):
        start, end = "TINYGPU START", "RESULT 00000000"
        line = "TOKEN 00000000 0000002a 01234567"
        self.assertEqual(parse_tokens([start, line, end], 1), [42])
        for lines in ([start, line, "RESULT 00000007"], [start, end],
                      [start, line, line, end], [start, line.replace("002a", "0400"), end]):
            with self.assertRaises(ValueError):
                parse_tokens(lines, 1)

    def test_resident(self):
        page = bytes(65536 * 4)
        last = struct.pack("<4I", 0x18000000, 10, 0x18000004, 11)
        data = page + last
        tx = Upload(data, resident=True, verbose=False)
        self.assertEqual(tx.reply(b"TINYGPU READY 2"),
                         struct.pack("<II", 0x80010004, zlib.crc32(data)))
        self.assertEqual(tx.reply(b"PAGE 00000000 %08x" % zlib.crc32(page)), bytes(4))
        self.assertEqual(tx.reply(b"PAGE 00010000 00000000"), struct.pack("<I", 1))
        self.assertEqual(tx.reply(b"BLOCK 00010000 00000000"),
                         struct.pack("<5I", 1, 0x18000000, 2, 10, 11))
        self.assertFalse(tx.done)
        self.assertEqual(tx.reply(b"BLOCK 00010000 %08x" % zlib.crc32(last)), bytes(4))
        self.assertTrue(tx.done)
        with self.assertRaises(ValueError):
            tx.reply(b"BLOCK 00010000 00000000")

    def test_legacy(self):
        tx = Upload(bytes(8), verbose=False)
        self.assertEqual(tx.reply(b"TINYGPU READY"), struct.pack("<II", 2, checksum([0, 0])))
        with self.assertRaises(ValueError):
            Upload(bytes(8), resident=True).reply(b"TINYGPU READY")


if __name__ == "__main__":
    unittest.main()
