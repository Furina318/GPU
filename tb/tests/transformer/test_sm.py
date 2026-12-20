"""Exercise the same image as the SoC, without a corpus or a Python ML stack."""
import csv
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

    def record(self, steps, ids, mode="dual"):
        flag = f"@{mode} " if mode else ""
        self.request.write_text(f"debug {steps} {flag}" + " ".join(map(str, ids)) + "\n")
        self.execute("record")
        self.assertIn(f"PASS {5 * steps} GEMM", self.execute("check"))
        with (self.output / "operations.tsv").open() as f:
            lines = list(csv.DictReader(f, delimiter="\t"))
        multi = mode in ("multi", "heads", "dual")
        split = mode == "dual" and len(ids) > 1
        self.assertEqual(len(lines), (21 if multi else 22)*steps + split)
        trace = [(row["op"], int(row["warps"])) for row in lines
                 if row["op"] in ("append_kv", "attention")]
        warps = {"multi": 2, "heads": 5, "dual": 5}.get(mode, 1)
        expected = [("attention",warps)] * (steps if multi else 2*steps)
        if split:
            expected[:1] = [("append_kv",6), ("attention",6)]
        self.assertEqual(trace, expected)
        return list(map(int, (self.output / "ids.txt").read_text().split()))

    def test_modes_and_odd_prefill(self):
        # Odd row counts, different context groups on the two SMs, and
        # positions either side of the eight-key normalization boundary.
        ids = [0, 100, 6, 1023, 27, 14, 55, 495, 3]
        def capture(mode):
            self.record(4, ids, mode)
            return [(self.output / file).read_bytes() for file in
                    ("ids.txt", "results.i32", "hidden.f32", "kv.f32", "logits.f32")]
        ref = capture(None)
        for mode in ("serial", "reuse", "multi", "heads", "dual"):
            with self.subTest(mode=mode):
                for a, b in zip(ref, capture(mode)):
                    self.assertEqual(a, b, mode)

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

    def test_sampling(self):
        # Zero logits give 512 equally likely candidates for p=0.5.
        self.weights.write_bytes(bytes(self.weights.stat().st_size))
        config = self.case / "sampling.txt"
        config.write_text("0.8 0.5 42 0\n")
        first_words = [1608637542, 3421126067, 4083286876, 787846414]
        expected = [r >> 23 for r in first_words]
        for mode in ("serial", "dual"):
            self.assertEqual(self.record(4, [1023], mode), expected)
        config.write_text("0 1 0 2\n")
        self.assertEqual(self.record(4, [0]), [0, 1, 0, 2])
        for data in ("1 0 0 0", "1 1 -1 0", "0 0.9 42 4", "1 1 42 129", "1 1 42 0 x"):
            config.write_text(data)
            self.execute("sim", "invalid sampling")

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
            ("debug 1 @unknown 0", "invalid attention"),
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
