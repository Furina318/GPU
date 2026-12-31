import contextlib
import io
import signal
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from run_kernel import PIXELS, FrameResults, check, clear_color, main
from uart_plan import Upload, checksum


class KernelTest(unittest.TestCase):
    def test_target_protocol(self):
        tx = Upload(bytes(8), kernel=True, resident=True)
        with self.assertRaises(ValueError):
            tx.reply(b"TINYGPU READY 2")
        self.assertEqual(len(tx.reply(b"KERNEL READY 2")), 8)
        with self.assertRaises(ValueError):
            Upload(bytes(8)).reply(b"KERNEL READY 2")
        stream = Upload(bytes(8), kernel=True, resident=True, stream=True)
        with self.assertRaisesRegex(ValueError, "kernel.elf"):
            stream.reply(b"KERNEL READY 2")
        self.assertEqual(len(stream.reply(b"KERNEL READY 3")), 8)
        self.assertTrue(stream.crc)

    def test_default_stream(self):
        def fake_board(args, run, plan, on_line):
            self.assertIsNone(args.frames)
            self.assertEqual(args.params, [320, 240, 32, 0])
            self.assertEqual(args.frame_word, 3)
            self.assertIsNone(on_line(b"TINYGPU START"))
            self.assertEqual(on_line(b"FRAME 00000000 ff24809c 00011927 2df157fc"), b"C")
            signal.raise_signal(signal.SIGINT)
            self.assertEqual(on_line(b"FRAME 00000001 ff227491 00011957 87eb1770"), b"S")
            self.assertIsNone(on_line(b"RESULT 00000000"))

        argv = ["run_kernel.py", "ripple.sg", "--reuse", "--param", "320", "240", "32", "0",
                "--frame-word", "3"]
        before = signal.getsignal(signal.SIGINT)
        with tempfile.TemporaryDirectory() as tmp, patch("run_kernel.BUILD", Path(tmp)), \
                patch("run_kernel.prepare"), patch("run_kernel.board", fake_board), \
                patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()):
            main()
        self.assertEqual(signal.getsignal(signal.SIGINT), before)

    def test_long_stream(self):
        results = FrameResults(SimpleNamespace(frames=None, dump=False, params=[]), None)
        for i in range(4100):
            results.accept(f"FRAME {i:08x} 00000000 00000000 00000000")
        self.assertEqual(results.frames, 4100)
        self.assertFalse(results.pixels)
        with self.assertRaises(ValueError):
            results.accept("RESULT 00000000")
        results.limit = 4100
        results.accept("RESULT 00000000")

    def test_color(self):
        self.assertEqual(clear_color(0xff00ff00, 1, 6), 0xff06f412)
        self.assertEqual(clear_color(0x80402000, 512, 6), 0x80402000)
        self.assertEqual(clear_color(0xff000000, 256, 1), 0xffff00ff)

    def test_dump(self):
        args = SimpleNamespace(frames=1, color=0xff00ff00, speed=6, params=None, dump=True)
        end = "RESULT 00000000"
        ok = "FRAME 00000000 ff00ff00 00000000 fd954dc5"
        good = "SPAN 00012c00 ff00ff00"
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            run = Path(tmp)
            check(args,run,[good,ok,end])
            self.assertEqual((run/"frame.ppm").read_bytes(),
                             b"P6\n320 240\n255\n" + bytes([0,255,0])*PIXELS)
            for bad in ([good,ok], [good,end], [good,ok,"RESULT 00000007"],
                        [good,ok.replace("00000000","00000001"),end],
                        ["SPAN 00012c01 ff00ff00",ok,end],
                        ["SPAN 00012c00 ffffffff",ok,end],
                        [good,ok.replace("fd954dc5","00000000"),end]):
                with self.assertRaises(ValueError):
                    check(args,run,bad)

    def test_multiple_spans(self):
        args = SimpleNamespace(frames=1, params=[0], dump=True)
        digest = checksum([0xff000000,0xffff0000]+[0xff000000]*(PIXELS-2))
        lines = ["SPAN 00000001 ff000000", "SPAN 00000001 ffff0000",
                 "SPAN 00012bfe ff000000",f"FRAME 00000000 ff000000 00000001 {digest:08x}",
                 "RESULT 00000000"]
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            check(args,Path(tmp),lines)
            data = (Path(tmp)/"frame.ppm").read_bytes().split(b"\n",3)[3]
            self.assertEqual(data[3:6],bytes([255,0,0]))


if __name__ == "__main__":
    unittest.main()
