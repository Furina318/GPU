"""Exercise the same image as the SoC, without a corpus or a Python ML stack."""
import csv
import math
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[3]
SIM = ROOT / "sim/simulator/build"
sys.path.insert(0, str(ROOT / "sw/ai"))
from profile_sm import step_plan


class SmTest(unittest.TestCase):
    def test_pipeline_matches_batch(self):
        shutil.copyfile(SIM/"tinygpt/v1/weights.f32", self.weights)
        names = ("ids.txt", "logits.f32", "results.i32", "hidden.f32", "kv.f32")
        marker = self.case/"pipeline"
        # Cover both sides of the FFN split, a partial last warp group,
        # the largest allowed workspace, and the single-row norm fallback.
        for rows, steps, norm in ((1, 2, "strict"), (7, 2, "strict"), (8, 1, "strict"),
                                  (9, 2, "fast"), (15, 1, "strict"), (16, 3, "strict"), (17, 2, "strict"),
                                  (25, 1, "fast"),
                                  (128, 1, "strict")):
            with self.subTest(rows=rows, norm=norm):
                ids = " ".join(map(str, range(rows)))
                self.request.write_text(f"v1 {steps} @history +columns /{norm} {ids}\n")
                (self.case/"batch").touch()
                self.execute("record")
                expected = {name: (self.output/name).read_bytes() for name in names}
                (self.case/"batch").rename(marker)
                cache = self.case/"cache_ffn"
                if rows in (17, 25, 128):
                    cache.touch()
                self.execute("record")
                self.assertIn(f"PASS {17*steps} GEMM", self.execute("check"))
                for name in names:
                    self.assertEqual((self.output/name).read_bytes(), expected[name], name)
                # Without diagnostic drains, no tile pair can straddle a
                # submission, even when the command ring wraps.
                self.execute("sim")
                for name in names[:2]:
                    self.assertEqual((self.output/name).read_bytes(), expected[name], name)
                with (self.output/"operations.tsv").open() as f:
                    trace = list(csv.DictReader(f, delimiter="\t"))
                plan = []
                for i in range(steps):
                    plan.extend(step_plan(4, 4, 1 if i else rows, "history", 4, "columns",
                                          rows+i-1 if i else 0, norm, pipeline=True, cached_ffn=cache.exists()))
                self.assertEqual([(op["op"], int(op["warps"])) for op in trace], plan)
                single_rows = steps-1 + int(rows == 1)
                consumers = [i for i, op in enumerate(trace) if op["op"] in ("post_stream", "post_gelu")]
                self.assertEqual(len(consumers), 9*single_rows)
                self.assertEqual(sum(op["warps"] == "0" for op in trace),
                                 17*steps + 4*int(rows > 8) + 12*int(rows >= 16) + 9*single_rows)
                for i in consumers:
                    self.assertEqual(trace[i-1]["op"], trace[i+1]["op"])
                    self.assertEqual(trace[i+1]["warps"], "0")
                    self.assertEqual(trace[i]["batch"], trace[i+1]["batch"])
                    self.assertFalse(trace[i]["batch_cycles"])
                ffn = "ffn_rows_cached" if cache.exists() else "ffn_rows"
                tiles = [op for op in trace if op["op"] == ffn]
                self.assertEqual(len(tiles), 8 if rows > 8 else 4 if rows == 8 else 0)
                if rows > 8:
                    self.assertTrue(all(not op["batch_cycles"] for op in tiles[::2]))
                if rows >= 16:
                    self.assertTrue(all(not op["batch_cycles"] for op in tiles))
                    pairs = [i for i, op in enumerate(trace[:-1]) if op["position"] == "0"
                             and op["op"] == "post_rows"]
                    self.assertEqual(len(pairs), 12)
                    attention = [i for i, op in enumerate(trace[:-1]) if op["op"] == "attention"
                                 and trace[i+1]["op"].endswith(".out")]
                    self.assertEqual(len(attention), 4)
                    for i in pairs + attention:
                        self.assertEqual(trace[i]["batch"], trace[i+1]["batch"])
                        self.assertFalse(trace[i]["batch_cycles"])
                if rows == 16:
                    self.assertEqual(sum(int(op["warps"]) > 0 for op in trace), 47+2*34)
                    self.assertEqual(sum(op["op"] == "post_rows" for op in trace), 12)
                    self.assertEqual(sum(op["op"] == "residual_norm" for op in trace), 16)
                    serial = self.case/"serial_prefill"
                    serial.touch()
                    self.execute("record")
                    for name in names:
                        self.assertEqual((self.output/name).read_bytes(), expected[name], name)
                    with (self.output/"operations.tsv").open() as f:
                        self.assertEqual(len(list(csv.DictReader(f, delimiter="\t"))), len(trace)-20)
                    serial.unlink()
                if rows == 1 or norm == "fast":
                    serial = self.case/"serial_gemv"
                    serial.touch()
                    self.execute("record")
                    for name in names:
                        self.assertEqual((self.output/name).read_bytes(), expected[name], name)
                    with (self.output/"operations.tsv").open() as f:
                        serial_trace = list(csv.DictReader(f, delimiter="\t"))
                    self.assertFalse(any(op["op"] == "post_stream" for op in serial_trace))
                    self.assertEqual(len(serial_trace), len(trace)-9*single_rows)
                    serial.unlink()
                marker.unlink()
                cache.unlink(missing_ok=True)

    def test_prefill_stages(self):
        shutil.copyfile(SIM/"tinygpt/v1/weights.f32", self.weights)
        self.request.write_text("v1 1 @dual +columns " + " ".join(map(str, range(17))) + "\n")
        (self.case/"pipeline").touch()
        # The prefill completion counter must work even without streamed GEMV.
        (self.case/"serial_gemv").touch()
        for split, cache, serial, launches in ((True, False, True, 51), (False, False, True, 39),
                                               (False, True, True, 39), (False, True, False, 47),
                                               (False, False, False, 47)):
            for marker, active in (("split_post", split), ("cache_ffn", cache), ("serial_attention", serial)):
                if active:
                    (self.case/marker).touch()
                else:
                    (self.case/marker).unlink(missing_ok=True)
            self.assertIn(f"SM={launches} ", self.execute("record"))
            self.assertIn("PASS 17 GEMM", self.execute("check"))
        # Exercise the same semaphore across a ring wrap and a second request.
        expected = (self.output/"logits.f32").read_bytes()
        (self.case/"resident").touch()
        report = self.execute("sim", stdin="RUN\n")
        self.assertEqual(report.count("Compute waits=2\n"), 2)
        self.assertIn("Reused SM image", report)
        self.assertEqual((self.output/"logits.f32").read_bytes(), expected)

    def test_pipeline_heads_prefill(self):
        # Without direct KV, post writes the complete interleaved QKV tensor.
        shutil.copyfile(SIM/"tinygpt/v1/weights.f32", self.weights)
        self.request.write_text("v1 2 @heads +columns " + " ".join(map(str, range(23))) + "\n")
        (self.case/"pipeline").touch()
        self.execute("record")
        self.assertIn("PASS 34 GEMM", self.execute("check"))
        with (self.output/"operations.tsv").open() as f:
            trace = list(csv.DictReader(f, delimiter="\t"))
        self.assertFalse(any(op["op"] == "post_kv" for op in trace))
        self.assertEqual(sum(op["op"] == "blocks.0.qkv" for op in trace), 4)

    def test_pipeline_gemv_cuts(self):
        shutil.copyfile(SIM/"tinygpt/v1/weights.f32", self.weights)
        self.request.write_text("v1 2 @history +columns 51\n")
        (self.case/"pipeline").touch()
        config = self.case/"gemv_cuts.txt"
        for cuts in ("64 64 64", "320 448 960"):
            config.write_text(cuts)
            self.assertIn("gemv_cuts=" + cuts.replace(" ", ","), self.execute("record"))
            self.assertIn("PASS 34 GEMM", self.execute("check"))
        for cuts in ("0 64 64", "384 64 64", "64 512 64", "64 64 1024",
                     "64 65 64", "-64 64 64", "64 64", "64 64 64 64"):
            config.write_text(cuts)
            self.execute("sim", error="gemv_cuts.txt")
        config.write_text("64 64 64")
        (self.case/"serial_gemv").touch()
        self.execute("sim", error="requires streamed GEMV")

    def test_pipeline_zero_scale(self):
        # Exercise both the per-row and cooperative scale=1 fallbacks.
        self.weights.write_bytes(bytes((SIM/"tinygpt/v1/weights.f32").stat().st_size))
        (self.case/"pipeline").touch()
        self.request.write_text("v1 2 @history +columns 0 1 2 3 4 5 6 7 8\n")
        self.execute("record")
        self.assertIn("PASS 34 GEMM", self.execute("check"))
        self.assertFalse(any((self.output/"results.i32").read_bytes()))
        self.assertEqual((self.output/"ids.txt").read_text().split(), ["0", "0"])

    def test_batch_matches_immediate_across_wrap(self):
        shutil.copyfile(SIM/"tinygpt/v1/weights.f32", self.weights)
        self.request.write_text("v1 3 @history +columns " + " ".join(map(str, range(16))) + "\n")
        names = ("ids.txt", "logits.f32", "results.i32", "hidden.f32", "kv.f32")
        self.assertIn("Compute waits=192", self.execute("record"))
        expected = {name: (self.output/name).read_bytes() for name in names}
        (self.case/"batch").touch()
        self.assertIn("Compute waits=66", self.execute("record"))
        self.assertIn("PASS 51 GEMM", self.execute("check"))
        for name in names:
            self.assertEqual((self.output/name).read_bytes(), expected[name], name)
        self.assertIn("Compute waits=8", self.execute("sim"))
        for name in names[:2]:
            self.assertEqual((self.output/name).read_bytes(), expected[name], name)
        with (self.output/"operations.tsv").open() as f:
            ops = list(csv.DictReader(f, delimiter="\t"))
        self.assertEqual(len(ops), 192)
        self.assertEqual([int(op["batch"]) for op in ops if op["batch_cycles"]], list(range(1,9)))
        self.assertTrue(all(op["cycles"] == "" for op in ops))

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.case = Path(tmp.name)
        self.output = self.case / "device"
        self.request = self.case / "sm-request.txt"
        self.weights = self.case / "weights.f32"
        shutil.copyfile(SIM / "tinygpt/debug/weights.f32", self.weights)
        shutil.copyfile(ROOT / "sw/ai/build/sm.bin", self.case / "sm.bin")

    def execute(self, mode, error=None, stdin=""):
        p = subprocess.run([SIM / "tinygpt-run", mode, self.case],
                           text=True, capture_output=True, input=stdin)
        if error:
            self.assertNotEqual(p.returncode, 0, p.stdout)
            self.assertIn(error, p.stderr)
        else:
            self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout

    def record(self, steps, ids, mode="dual", ops="dual"):
        flag = f"@{mode} " if mode else ""
        if mode and ops:
            flag += f"+{ops} "
        self.request.write_text(f"debug {steps} {flag}" + " ".join(map(str, ids)) + "\n")
        self.execute("record")
        self.assertIn(f"PASS {5 * steps} GEMM", self.execute("check"))
        with (self.output / "operations.tsv").open() as f:
            lines = list(csv.DictReader(f, delimiter="\t"))
        multi = mode in ("multi", "heads", "dual", "history")
        split = mode in ("dual", "history") and len(ids) > 1
        self.assertEqual(len(lines), (21 if multi else 22)*steps + split)
        trace = [(row["op"], int(row["warps"])) for row in lines
                 if row["op"] in ("append_kv", "attention")]
        warps = {"multi": 2, "heads": 5, "dual": 5, "history": 5}.get(mode, 1)
        expected = [("attention",warps)] * (steps if multi else 2*steps)
        if split:
            expected[:1] = [("append_kv",6), ("attention",6)]
        self.assertEqual(trace, expected)
        first = [row for row in lines if row["position"] == "0"]
        limit = {"dual": 8, "fused": 8, "columns": 8, "multi": 4}.get(ops, 1) if mode else 1
        decode = [row for row in lines if row["position"] == str(len(ids))]
        for rows, phase in [(len(ids), first), (1, decode)]:
            if not phase:
                break
            def warps(name):
                return [int(row["warps"]) for row in phase if row["op"] == name]
            self.assertEqual(warps("norm"), [min(limit,rows)]*2+[1])
            self.assertEqual(warps("quant"), [min(limit,rows)]*4+[1])
            self.assertEqual(warps("post"), [min(limit,n) for n in (6,4,8,4,8)])
            self.assertEqual(warps("gelu"), [8 if mode and ops == "gelu" else limit])
        return list(map(int, (self.output / "ids.txt").read_text().split()))

    def test_modes_and_odd_prefill(self):
        # Odd row counts, different context groups on the two SMs, and
        # positions either side of the eight-key normalization boundary.
        ids = [0, 100, 6, 1023, 27, 14, 55, 495, 3]
        def capture(mode, ops=None):
            self.record(4, ids, mode, ops)
            return [(self.output / file).read_bytes() for file in
                    ("ids.txt", "results.i32", "hidden.f32", "kv.f32", "logits.f32")]
        ref = capture(None)
        schedules = [(m, None) for m in ("serial", "reuse", "multi", "heads", "dual")]
        schedules += [("dual", op) for op in ("single", "gelu", "multi", "dual")]
        schedules.extend([("history", "fused"), ("history", "columns")])
        for mode, ops in schedules:
            with self.subTest(mode=mode, ops=ops):
                self.assertEqual(ref, capture(mode, ops))

    def test_v1_collectives(self):
        # Cross the history threshold and check a partial final group.
        # The last prefill norm is always a single row, even for 15 inputs.
        shutil.copyfile(SIM / "tinygpt/v1/weights.f32", self.weights)
        ids = " ".join(map(str, range(15)))
        def capture(flags):
            self.request.write_text(f"v1 3 {flags} {ids}\n")
            self.execute("record")
            self.assertIn("PASS 51 GEMM", self.execute("check"))
            return [(self.output / name).read_bytes() for name in
                    ("ids.txt", "results.i32", "hidden.f32", "kv.f32", "logits.f32")]
        self.assertEqual(capture("@dual +dual"), capture("@history +fused"))
        with (self.output / "operations.tsv").open() as f:
            trace = list(csv.DictReader(f, delimiter="\t"))
        self.assertEqual([int(r["position"]) for r in trace if r["op"] == "norm_quant"],
                         [0] + [15]*9 + [16]*9)
        self.assertEqual([(r["op"], int(r["warps"])) for r in trace if r["position"] == "16"
                          and r["op"] in ("score_half", "gather_scores")],
                         [("score_half", 8), ("gather_scores", 6)]*4)

    def test_v1_tree_and_four_warps(self):
        shutil.copyfile(SIM / "tinygpt/v1/weights.f32", self.weights)
        def capture(mode, warps):
            self.request.write_text(f"v1 2 @history +fused /{mode} 3 1 9\n")
            self.execute("record")
            self.assertIn("PASS 34 GEMM", self.execute("check"))
            with (self.output / "operations.tsv").open() as f:
                trace = list(csv.DictReader(f, delimiter="\t"))
            self.assertEqual([(int(r["position"]), int(r["warps"])) for r in trace
                              if r["op"] == "norm_tree"], [(0, warps)] + [(3, warps)]*9)
            self.assertEqual([int(r["warps"]) for r in trace if r["op"] == "norm"], [3]*8)
            self.assertFalse(any(r["op"] == "norm_quant" for r in trace))
            ids = (self.output / "ids.txt").read_text().split()
            self.assertEqual(self.execute("reference").split(), ids)
            return [(self.output / name).read_bytes() for name in
                    ("ids.txt", "results.i32", "hidden.f32", "kv.f32", "logits.f32")]
        self.assertEqual(capture("tree", 1), capture("fast", 4))

    def test_v1_column_quantization(self):
        shutil.copyfile(SIM / "tinygpt/v1/weights.f32", self.weights)
        def capture(mode, norm, ids):
            self.request.write_text(f"v1 2 @history +{mode} /{norm} {ids}\n")
            self.execute("record")
            self.assertIn("PASS 34 GEMM", self.execute("check"))
            with (self.output / "operations.tsv").open() as f:
                trace = list(csv.DictReader(f, delimiter="\t"))
            single = 1 + int(len(ids.split()) == 1)
            cols = [(r["op"], int(r["warps"])) for r in trace
                    if r["op"] in ("post_gelu", "quant_columns")]
            expected = [("quant_columns", 4), ("post_gelu", 8), ("quant_columns", 8)]
            self.assertEqual(cols, expected*4*single if mode == "columns" else [])
            return [(self.output / name).read_bytes() for name in
                    ("ids.txt", "results.i32", "hidden.f32", "kv.f32", "logits.f32")]

        for norm, ids in (("strict", "0"), ("fast", " ".join(map(str, range(17))))):
            self.assertEqual(capture("fused", norm, ids), capture("columns", norm, ids))
        self.weights.write_bytes(bytes(self.weights.stat().st_size))
        self.assertEqual(capture("fused", "strict", "1"), capture("columns", "strict", "1"))

    def test_offline_generation_and_teacher_forcing(self):
        generated = self.record(3, [1023, 0, 1])
        self.assertEqual(list(map(int, self.execute("reference").split())), generated)
        actual = self.execute("score", stdin=" ".join(map(str, generated)))
        logits = (self.output / "logits.f32").read_bytes()
        for target, scores, nll in zip(generated, struct.iter_unpack("<1024f", logits),
                                       map(float, actual.split()), strict=True):
            peak = max(scores)
            expected = math.log(sum(math.exp(s-peak) for s in scores)) + peak - scores[target]
            self.assertAlmostEqual(nll, expected, places=8)
        self.execute("score", "valid target", "1 1024 2")
        self.execute("score", "extra target", "1 2 3 4")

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
            ("debug 1 @dual +unknown 0", "invalid operator"),
            ("debug 1 @dual +fused /fast 0", "require v1"),
            ("v1 1 @dual +dual /tree 0", "require v1"),
            ("v1 1 @history +fused /unknown 0", "invalid norm"),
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
