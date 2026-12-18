"""Shared hardware interface checks, independent of the simulator build."""
from pathlib import Path
import re
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gpu_config as cfg
from assembly import assemble


class GPUConfigTests(unittest.TestCase):
    def edited(self, **changes):
        text = cfg.DEFINES.read_text(encoding="utf-8")
        for key, value in changes.items():
            text, count = re.subn(r"(`define\s+" + key + r"\s+)\S+",
                                  lambda m: m[1] + value, text)
            self.assertEqual(count, 1)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "defines.vh"
            path.write_text(text, encoding="utf-8")
            return cfg.read_config(path)

    def test_relocated_register(self):
        config = self.edited(MMIO_DOORBELL="8'hfc")
        header = cfg.render(config)
        self.assertIn("MMIO_DOORBELL = 0xfcu;", header)
        self.assertIn('{MMIO_DOORBELL, "DOORBELL", "W"}', header)

    def test_invalid_registers(self):
        for offset in ("8'h03", "8'h100", "8'hxx", "(4+4)"):
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                self.edited(MMIO_DOORBELL=offset)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.edited(MMIO_DOORBELL="8'hfc", MMIO_CP_STATUS="8'hfc")

    def test_invalid_layout(self):
        for changes in (dict(CMD_QUEUE_SIZE="32'd63"), dict(SHARED_BANKS="3"),
                        dict(KERNEL_IMG_BASE="32'h0000_0000"), dict(IMG_HDR_BYTES="32'd16"),
                        dict(CMD_2D_FILL="8'hfe"), dict(IRQ_BIT_CMD_DONE="8")):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.edited(**changes)

    def test_assembler_addresses(self):
        values, _, _ = cfg.read_config()
        for key in ("FB_BASE", "CONST_BASE"):
            data = assemble(f"lui r1, {key}_HI\nexit\n").image()
            self.assertEqual(int.from_bytes(data[:4], "little"), values["IMG_MAGIC"])
            pos = values["IMG_HDR_BYTES"]
            word = int.from_bytes(data[pos:pos + 4], "little")
            self.assertEqual(word & 0xfffff000, values[key])


if __name__ == "__main__":
    unittest.main()
