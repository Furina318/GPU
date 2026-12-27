"""SG 的编译与汇编测试。make check-sg 另用指定后端执行生成的镜像。"""
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SW = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SW))
import assembly
import compiler

HW = assembly.HW
BUILD = Path(os.environ.get('SG_BUILD', '.'))
RTL = os.environ.get('SG_RTL')


class CompilerTests(unittest.TestCase):
    def test_all_examples_round_trip(self):
        for path in (SW / 'sg').glob('*.sg'):
            with self.subTest(kernel=path.stem):
                src = path.read_text()
                text, info, asm = compiler.compile_kernel(src)
                self.assertEqual(info['kernel'], path.stem)
                self.assertEqual(info['instrs'], sum(info['hist'].values()))
                self.assertEqual(len(asm.image()), HW['IMG_HDR_BYTES'] + info['instrs'] * 4)
                self.assertEqual(compiler.build_image(text)[0], asm.image())
                plain, _ = compiler.compile_source(src, comments=False)
                self.assertNotIn(';', plain)
                self.assertEqual(compiler.build_image(plain)[0], asm.image())
                report = assembly.disasm_report(asm, asm.flags())
                self.assertEqual(compiler.build_image(report)[0], asm.image())

    def test_parameters_and_hardware(self):
        with patch.dict(HW, CONST_BASE=0x02100000, FB_BASE=0x12300000, WARP_SIZE=16,
                        WARPS_PER_SM=2, SHARED_MEM_SIZE=256, DDR_BASE=0x90000000):
            src = """kernel example(dst: int[], n: int, gain: float):
    per_warp tile: int[WARP_SIZE]
    global buf: int[4]
    i = thread_id()
    tile[lane_id()] = i
    buf[0] = n
    framebuffer[i] = tile[lane_id()]
"""
            text, info = compiler.compile_source(src)
            self.assertEqual(info['params'], {'dst': 0, 'n': 4, 'gain': 8})
            self.assertEqual(info['shared'], 128)
            self.assertEqual(info['global_used'], 16)
            self.assertIn('0x2100000', text)
            self.assertIn(str(HW['FB_BASE']), text)
            self.assertIn(str(HW['DDR_BASE']), text)
            self.assertIn(', 16\n', text)
            self.assertIn(', 2\n', text)

    def test_local_rules(self):
        _, info = compiler.compile_source("""kernel example(x: int, a: float, b: float):
    y = (x + (2 * 4)) & 0xff
    z = a * b + 1.0
    w = fma(a, b, z)
""")
        hist = info['hist']
        for name in ('addi', 'andi', 'fmul', 'fadd', 'fma.f32'):
            self.assertEqual(hist[name], 1, name)
        self.assertNotIn('mul', hist)
        self.assertNotIn('imad', hist)

    def test_fp_and_collectives(self):
        _, info = compiler.compile_source("""kernel math(data: float[]):
    x = data[thread_id()]
    f = sqrt(max(x, 0.0)) / 2.0
    z = warp_max(f) + warp_sum(x, 1.0)
    a = shuffle(z, 0) + shuffle_down(z, 1) + shuffle_xor(z, 2)
    data[thread_id()] = min(a, float(int(a)))
""")
        for name in ('fsqrt', 'fmin', 'fmax', 'fdiv', 'f2i', 'i2f', *assembly.WARP_ALU):
            self.assertEqual(info['hist'][name], 1, name)

    def test_errors(self):
        cases = [
            ('E003', 'x = thread_id(1)'),
            ('E004', 'x = 1\n    x = 1.0'),
            ('E004', 'a[0] = 2'),
            ('E004', 'x = a[0.0]'),
            ('E004', 'x = a'),
            ('E004', 'x = n[0]'),
            ('E004', 'x = n < 1'),
            ('E004', 'x = warp_sum(n)'),
            ('E005', 'for i in range(0, n, 0):\n        x = i'),
            ('E005', 'for i in parallel(thread_id()):\n        x = i'),
            ('E005', 'x = 0\n    while x < n:\n        x = thread_id()'),
            ('E006', 'for i in parallel(n):\n        barrier()'),
            ('E006', 'for i in range(thread_id()):\n        barrier()'),
            ('E006', 'if lane_id() < n:\n        sm_barrier()'),
            ('E006', 'if a[0] < 1.0:\n        exit'),
            ('E006', 'x = 0\n    if thread_id() == 0:\n        x = 1\n    if x == 1:\n        barrier()'),
            ('E008', 'n = 1\n    shared n: int[8]'),
            ('E009', 'if n > 0:\n        x = 1\n    y = x'),
            ('E010', 'per_warp t: int[2]\n    t[2] = 1'),
            ('E011', 'shared t: int[99999]'),
            ('E012', 'x = a[0] % 2.0'),
            ('E013', 'shared t: int[8]\n    t[0] = n'),
            ('E014', 'ass fdiv r1, r2'),
        ]
        for code, body in cases:
            with self.subTest(body=body), self.assertRaises(compiler.SgError) as err:
                compiler.compile_source('kernel k(a: float[], n: int):\n    ' + body)
            self.assertEqual(err.exception.code, code, body)
            self.assertGreater(err.exception.line, 0)
        with self.assertRaisesRegex(compiler.SgError, '缩进'):
            compiler.compile_source('kernel k():\nx = 1')
        with self.assertRaisesRegex(compiler.SgError, 'E008'):
            compiler.compile_source('kernel k(n: int, n: int):\n    exit')

    def test_capacity_after_expansion(self):
        with patch.dict(HW, INSTR_SRAM_SIZE=HW['IMG_HDR_BYTES'] + 8):
            compiler.compile_source('kernel k():\n    x = 42')
            with self.assertRaisesRegex(compiler.SgError, 'E015'):
                compiler.compile_source('kernel k():\n    x = 0x12345678')

    def test_li_and_labels(self):
        asm = assembly.assemble('j done\nli r1, 0xdeadbeef\ndone: exit')
        self.assertFalse(asm.errors)
        self.assertEqual(assembly.branch_target(asm.instrs[0].encoding, 0), asm.instrs[-1].pc)
        for line in ('li r1, 0x100000000', 'li r1, -2147483649', 'li r1', '@p1 li r1, 1',
                     'exit r1', 'nop r1', '@p2 j x', 'x: x: exit'):
            self.assertTrue(assembly.assemble(line).errors, line)


class RunsKernel:
    def execute(self, path, args):
        exe = RTL or BUILD / 'simulator'
        p = subprocess.run([exe, '--image', path, *args], capture_output=True,
                           text=True, timeout=120)
        self.assertEqual(p.returncode, 0, (p.stdout + p.stderr)[-900:])
        return p.stdout + p.stderr


@unittest.skipUnless('SG_BUILD' in os.environ, '通过 make check-sg 运行')
class BackendTests(RunsKernel, unittest.TestCase):
    def test_builtin_kernels(self):
        for name in ('abs', 'gouraud', 'clear', 'anim', 'matmul'):
            with self.subTest(kernel=name):
                args = ['--check']
                if RTL:
                    args += ['--no-perf']
                if name in ('clear', 'anim'):
                    args += (['--frames', '3'] if RTL else ['--param', '12=123'])
                    args += (['--warps', '8', '--fb', '37x9'] if name == 'clear'
                             else ['--warps', '5', '--fb', '32x32'])
                if name in ('abs', 'gouraud'):
                    args += ['--warps', '5']
                out = self.execute(BUILD / 'sg' / (name + '.bin'), args)
                self.assertIn(name + ' 校验通过', out)


@unittest.skipUnless('SG_BUILD' in os.environ and not RTL, '需要 C++ 模拟器的 --write-word')
class SimulatorTests(RunsKernel, unittest.TestCase):
    def run_words(self, kernel, words, params, warps):
        with tempfile.TemporaryDirectory() as tmp:
            dump = Path(tmp) / 'out.txt'
            addr = HW['FB_BASE']
            args = ['--warps', str(warps), '--no-check', '--strict-mem',
                    '--dump', f'{addr:#x},{len(words)},{dump}']
            for i, x in enumerate(params):
                args += ['--param', f'{i*4}={x:#x}']
            for i, x in enumerate(words):
                args += ['--write-word', f'{addr+i*4:#x}={x:#x}']
            if kernel.endswith('.sg'):
                image = BUILD / 'sg' / (Path(kernel).stem + '.bin')
            else:
                image = Path(tmp) / 'test.bin'
                _, _, asm = compiler.compile_kernel(kernel)
                image.write_bytes(asm.image())
            self.execute(image, args)
            return [int(line.split()[1], 16) for line in dump.read_text().splitlines()]

    def test_rms_norm(self):
        def bits(x):
            return struct.unpack('<I', struct.pack('<f', x))[0]
        values = [1.0, -1.0] * 4 + [3.0, -3.0] * 4
        result = self.run_words('rms_norm.sg', list(map(bits, values)), [HW['FB_BASE'], 0], 2)
        self.assertEqual(result, [bits(1.0), bits(-1.0)] * 8)

    def test_partial_block(self):
        words = [0xbf800000 + i for i in range(40)]
        got = self.run_words('relu_swap.sg', words, [HW['FB_BASE'], 35], 4)
        expected = [x & 0x7fffffff for x in words[:32][::-1] + words[32:35][::-1]]
        self.assertEqual(got, expected + words[35:])

    def test_short_circuit(self):
        # 右侧的数组地址故意不对齐，任何一次多余读取都会触发 BAD_ALIGN。
        src = """kernel skip(bad: int[]):
    i = thread_id()
    if i < 4 or (i == 2 and bad[i] == 0):
        framebuffer[i] = 1
"""
        self.assertEqual(self.run_words(src, [0] * 8, [HW['FB_BASE'] + 1], 1), [1] * 4 + [0] * 4)

    def test_integer_constants_and_loop_bounds(self):
        src = """kernel bounds():
    i = thread_id()
    if not i & 1 == 0:
        framebuffer[i] = 0xdeadbeef
    else:
        count = 0
        end = 2147483647
        for j in range(2147483640, end, 4):
            end = 0
            count += 1
        framebuffer[i] = count
"""
        self.assertEqual(self.run_words(src, [0] * 8, [], 1), [2, 0xdeadbeef] * 4)

    def test_masked_tail(self):
        words = [0, 0xfffffffe, 0x1234, 7, 8, 9, 10, 11]
        expected = [0, 0x7fffffff, 0xb4, 3, 0x88, 9, 10, 11]
        self.assertEqual(self.run_words('mask_low.sg', words, [HW['FB_BASE'], 5], 1), expected)

    def test_different_trip_counts(self):
        src = """kernel prefix():
    i = thread_id()
    total = 0
    for j in range(i):
        total += j
    barrier()
    framebuffer[i] = total
"""
        self.assertEqual(self.run_words(src, [0] * 8, [], 1), [sum(range(i)) for i in range(8)])

    def test_sm_local_arrays(self):
        src = """kernel local():
    per_warp a: int[WARP_SIZE]
    per_warp b: int[WARP_SIZE]
    i = thread_id()
    lane = lane_id()
    a[lane] = i
    b[lane] = i + 100
    sm_barrier()
    framebuffer[i] = a[lane] + b[lane]
"""
        self.assertEqual(self.run_words(src, [0] * 64, [], 8), [2*i + 100 for i in range(64)])


if __name__ == '__main__':
    unittest.main()
