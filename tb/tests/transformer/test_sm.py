"""Exercise the same image as the SoC, without a corpus or a Python ML stack."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[3]
SIM = ROOT / "sim/simulator/build"


class SmTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.case = Path(tmp.name)
        self.output = self.case / "device"
        self.request = self.case / "sm-request.txt"
        self.weights = self.case / "weights.f32"
        shutil.copyfile(SIM / "tinygpt/debug/weights.f32", self.weights)
        shutil.copyfile(ROOT / "sw/ai/build/sm.bin", self.case / "sm.bin")

    def execute(self, mode, error=None):
        p = subprocess.run([SIM / "tinygpt-run", mode, self.case],
                           text=True, capture_output=True)
        if error:
            self.assertNotEqual(p.returncode, 0, p.stdout)
            self.assertIn(error, p.stderr)
        else:
            self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout

    def record(self, steps, ids):
        self.request.write_text(f"debug {steps} " + " ".join(map(str, ids)) + "\n")
        self.execute("record")
        self.assertIn(f"PASS {5 * steps} GEMM", self.execute("check"))
        lines = (self.output / "operations.tsv").read_text().splitlines()
        self.assertEqual(len(lines), 1 + 22 * steps)
        return list(map(int, (self.output / "ids.txt").read_text().split()))

    def test_full_context_and_causality(self):
        ids = self.record(16, [1023])
        self.assertEqual(len(ids), 16)
        cache = (self.output / "kv.f32").read_bytes()
        logits = (self.output / "logits.f32").read_bytes()
        # Replaying the generated prefix in a single prefill must match
        # incremental decoding, including every earlier cache entry.
        self.assertEqual(self.record(1, [1023, *ids[:-1]]), ids[-1:])
        self.assertEqual((self.output / "kv.f32").read_bytes(), cache)
        self.assertEqual((self.output / "logits.f32").read_bytes(), logits[-4096:])

    def test_zero_rows_and_tie_break(self):
        self.weights.write_bytes(bytes(self.weights.stat().st_size))
        self.assertEqual(self.record(3, [0, 1, 1023]), [0, 0, 0])
        self.assertFalse(any((self.output / "results.i32").read_bytes()))

    def test_reject_bad_requests(self):
        for data, error in [
            ("unknown 1 0", "expected sm-request"),
            ("debug 0 1", "invalid step"),
            ("debug 17 0", "invalid step"),
            ("debug 16 0 1", "context overflow"),
            ("debug 1", "empty prompt"),
            ("debug 1 -1", "invalid prompt"),
            ("debug 1 1024", "invalid prompt"),
            ("debug 1 0 xyz", "invalid prompt"),
        ]:
            with self.subTest(data=data):
                self.request.write_text(data)
                self.execute("sim", error)

    def test_offline_checker_rejects_corrupt_results(self):
        self.record(2, [1, 0, 1023])
        for name in ("results.i32", "logits.f32", "hidden.f32", "kv.f32", "ids.txt"):
            with self.subTest(name=name):
                path = self.output / name
                original = path.read_bytes()
                path.write_bytes(bytes([original[0] ^ 1]) + original[1:])
                self.execute("check", "mismatch")
                path.write_bytes(original + b"!")
                self.execute("check", "trailing")
                if name != "ids.txt":
                    path.write_bytes(original[:-1])
                    self.execute("check", "truncated")
                path.write_bytes(original)


if __name__ == "__main__":
    unittest.main()
