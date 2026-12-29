"""在临时 BUILD 内检查增量构建，用记录参数的脚本代替耗时的 RTL 编译。"""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class BuildConfigTests(unittest.TestCase):
    def test_switch_and_reuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            build = Path(tmp)
            # Verilator 子 make 的 VPATH 包含 ..，老构建中的 FST 对象不能被新配置找到。
            (build / "obj_dir").mkdir()
            (build / "obj_dir/tb_main.o").touch()
            stub = build / "record.py"
            stub.write_text("""import sys
from pathlib import Path
output = Path(sys.argv[sys.argv.index('-o') + 1])
output.write_text(sys.argv[sys.argv.index('--Mdir') + 1])
with Path(__file__).with_suffix('.log').open('a') as log:
    print(output, file=log)
""")

            def select(*options):
                subprocess.run(["make", "-s", "--no-print-directory", "-C", Path(__file__).resolve().parent,
                                f"BUILD={build}", f"VERILATOR={sys.executable} {stub}",
                                "TRACE=off", "THREADS=2", "DIV_SLOTS=2", "EXTRA_FADD=0",
                                "OPT_FAST=-Os", "CXXFLAGS=-O3", *options, "all"], check=True)
                objects = Path((build / "run_sim").read_text())
                self.assertFalse((objects.parent / "tb_main.o").exists())
                return objects

            original = select()
            self.assertEqual(select(), original)
            variants = ("TRACE=vcd", "THREADS=1", "DIV_SLOTS=4", "EXTRA_FADD=1",
                        "OPT_FAST=-O3", "CXXFLAGS=-O2 -std=c++17")
            models = {select(option) for option in variants}
            self.assertNotIn(original, models)
            self.assertEqual(len(models), len(variants))
            self.assertEqual(select(), original)
            self.assertEqual(len(stub.with_suffix(".log").read_text().splitlines()), 1 + len(variants))


if __name__ == "__main__":
    unittest.main()
