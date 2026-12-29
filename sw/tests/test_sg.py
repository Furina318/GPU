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
if __package__:
    from . import bench_sg_matmul as bench
else:
    import bench_sg_matmul as bench

HW = assembly.HW
BUILD = Path(os.environ.get('SG_BUILD', '.'))
RTL = os.environ.get('SG_RTL')


class CompilerTests(unittest.TestCase):
    def test_all_examples_round_trip(self):
        for path in (SW / 'sg').glob('*.sg'):
            with self.subTest(kernel=path.stem):
                src = path.read_text()
                text, info, asm = compiler.compile_kernel(src, path=path)
                self.assertEqual(info['kernel'], path.stem)
                self.assertEqual(info['instrs'], sum(info['hist'].values()))
                self.assertEqual(len(asm.image()), HW['IMG_HDR_BYTES'] + info['instrs'] * 4)
                self.assertEqual(compiler.build_image(text)[0], asm.image())
                plain, _ = compiler.compile_source(src, path=path, comments=False)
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
            ('E004', 'var x: i32 = n < 1'),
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

    def test_braces_types_and_layout(self):
        src = """kernel draw(origin: vec3<f32>, dst: vec4<i32>[], n: i32) 『
            per_warp tile: vec3<i32>[8];
            global colors: vec4<f32>[2];
            var keep: bool = n > 0;
            while keep {
              if true 『 var p = origin.zyx; colors[0] = vec4(p, 1.0); 』
              else { tile[0] = vec3(0) }
              keep = false
            }
        』"""
        _, info = compiler.compile_source(src)
        self.assertEqual(info['params'], {'origin': 0, 'dst': 12, 'n': 16})
        self.assertEqual(info['shared'], 12 * 8 * HW['WARPS_PER_SM'])
        self.assertEqual(info['global_used'], 32)
        self.assertEqual(info['hist']['st.g'], 4)
        self.assertEqual(info['hist']['st.s'], 3)

    def test_modules(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'main.sg'
            lib = root.parent / 'lib'
            lib.mkdir()
            a, b = lib / 'a.sg', lib / 'b.sg'
            a.write_text('import b.sg; fn twice(x: i32) -> i32 { return x * TWO; }')
            b.write_text('const TWO = 2; kernel ignored() { framebuffer[0] = 9; }')
            src = '''import "lib/a.sg"; import "lib/./b.sg";
kernel k() { framebuffer[0] = twice(4); }'''
            text, info = compiler.compile_source(src, path=root)
            self.assertEqual(info['dependencies'], [a, b])
            self.assertIn('a.sg:1', text)
            self.assertEqual(info['hist']['st.g'], 1)
            for content, code in [('import a.sg;', 'E016'), ('import missing.sg;', 'E016'),
                                  ('fn twice() {}', 'E008'),
                                  ('fn bad( {', None), ('const TWO = 2; const TWO = 3;', 'E008')]:
                with self.subTest(content=content):
                    b.write_text(content)
                    with self.assertRaises(compiler.SgError) as err:
                        compiler.compile_source(src, path=root)
                    self.assertEqual(err.exception.code, code)
                    self.assertIn(str(a if content == 'fn twice() {}' else b), err.exception.format(''))
            a.write_text('fn twice(x: i32) -> i32 {\n    return 1.0;\n}')
            b.write_text('')
            with self.assertRaises(compiler.SgError) as err:
                compiler.compile_source(src, path=root)
            self.assertIn(f'{a}:2:', err.exception.format(''))

    def test_functions_are_lexical_and_evaluate_arguments_once(self):
        src = """fn square(x: f32) -> f32:
    var y = x * x
    return y
fn pair(a: f32) -> vec2<f32> { return vec2(square(a), square(a)); }
kernel k(data: float[]) {
    var y = 9;
    var a = pair(data[y]);
    data[0] = a.x;
}"""
        _, info = compiler.compile_source(src)
        self.assertEqual(info['hist']['ld.g'], 2)  # 参数地址与 data[y] 各一次
        self.assertEqual(info['hist']['fmul'], 2)
        self.assertEqual(info['hist']['exit'], 1)
        compiler.compile_source('fn twice(n: i32) -> i32 { return n * 2; } '
                                'kernel k(n: i32) { for i in parallel(twice(n)) {} }')

    def test_invalid_vectors_functions_and_blocks(self):
        cases = [
            ('E004', 'kernel k() { var x: f32 = 0; }'),
            ('E004', 'kernel k() { var x = vec2(1.0, 2); }'),
            ('E003', 'kernel k() { var x = vec4(1, 2, 3); }'),
            ('E004', 'kernel k() { var x = vec2(1).b; }'),
            ('E004', 'kernel k() { var x = vec4(1).xg; }'),
            ('E004', 'kernel k() { var x = vec4(1); x.rr = vec2(2); }'),
            ('E004', 'kernel k() { var x = vec3(1) + vec2(2); }'),
            ('E004', 'kernel k() { var x = vec2(1); x.y = x; }'),
            ('E004', 'kernel k() { if vec2(1) == vec2(2) {} }'),
            ('E004', 'kernel k() { if 1 {} }'),
            ('E008', 'kernel k() { var a = 1; var a = 2; }'),
            ('E008', 'fn bad(WARP_SIZE: i32) {} kernel k() {}'),
            ('E009', 'kernel k() { if true { var a = 1; } var b = a; }'),
            ('E004', 'fn f(x: i32) -> i32 { return x; } kernel k() { var y = f(1.0); }'),
            ('E003', 'fn f() -> i32 { return 1; } kernel k() { f(); }'),
            ('E003', 'fn f() {} kernel k() { var x = f(); }'),
            ('E004', 'fn f(x: i32) { x = 1; } kernel k() { f(0); }'),
            ('E009', 'fn f() -> i32 { return a; } kernel k() { var a = 1; var b = f(); }'),
            ('E017', 'fn f() { g(); } fn g() { f(); } kernel k() {}'),
            ('E017', 'fn f(x: i32) -> i32 { if x > 0 { return x; } } kernel k() {}'),
            ('E017', 'kernel k() { return 0; }'),
            ('E006', 'fn pos() -> i32 { return lane_id(); } fn g() -> i32 { return pos(); } '
                     'kernel k() { if g() == 1 { barrier(); } }'),
            ('E005', 'kernel k() { var a = vec2(0); a.x = thread_id(); while a.x < 1 {} }'),
            ('E011', 'kernel k() { shared tile: vec4<f32>[4096]; barrier(); }'),
            ('E001', 'kernel k() { var a,b,c,d,e,f,g,h: vec4<f32>; }'),
            (None, 'kernel k() { if true 『 x = 1; } }'),
            (None, 'kernel k() { x = 1 y = 2; }'),
        ]
        for code, src in cases:
            with self.subTest(src=src):
                with self.assertRaises(compiler.SgError) as err:
                    compiler.compile_source(src)
                self.assertEqual(err.exception.code, code)

    def test_capacity_after_expansion(self):
        with patch.dict(HW, INSTR_SRAM_SIZE=HW['IMG_HDR_BYTES'] + 8):
            compiler.compile_source('kernel k():\n    x = 42')
            with self.assertRaisesRegex(compiler.SgError, 'E015'):
                compiler.compile_source('kernel k():\n    x = 0x12345678')

    def test_struct_and_matrix_layout(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'main.sg'
            lib = root.parent / 'types.sg'
            lib.write_text("""struct Vertex:
    pos: vec2<f32>
    color: vec4<i32>
struct Shape 『 model: mat3<f32>; v: Vertex 』
fn put(dst: Shape[], v: Vertex) { dst[1].v = v; }
""")
            src = """import types.sg;
kernel k(s: Shape, dst: Shape[], n: i32) {
    per_warp tile: Shape[2];
    global out: mat4<f32>[2];
    put(tile, s.v);
    dst[n].v.color.xy = tile[1].v.color.yx;
    out[1].row3.x = s.model.row2.z;
}"""
            text, info = compiler.compile_source(src, path=root)
            self.assertEqual(info['params'], {'s': 0, 'dst': 60, 'n': 64})
            self.assertEqual(info['shared'], 120 * HW['WARPS_PER_SM'])
            self.assertEqual(info['global_used'], 128)
            self.assertEqual(info['hist']['ld.s'], 2)
            self.assertEqual(info['hist']['st.s'], 6)
            self.assertIn('st.g 48(', text)
            lib.write_text('struct Bad { inner: Missing }')
            with self.assertRaises(compiler.SgError) as err:
                compiler.compile_source(src, path=root)
            self.assertEqual(err.exception.path, str(lib))

    def test_large_struct_field(self):
        # 第 65 个字超出了 ld/st 的有符号 9 位字节偏移，不能装入整个对象。
        src = """struct Record {
    a: mat4<f32>, b: mat4<f32>, c: mat4<f32>, d: mat4<f32>, tag: i32
}
kernel k(records: Record[]) {
    records[1].tag = records[0].tag;
}"""
        _, info = compiler.compile_source(src)
        self.assertEqual(info['hist']['ld.g'], 2)
        self.assertEqual(info['hist']['st.g'], 1)

    def test_invalid_aggregate_types(self):
        cases = [
            ('E004', 'struct Empty {} kernel k() {}'),
            ('E004', 'struct A { b: B } struct B { a: A } kernel k() {}'),
            ('E008', 'struct A { x: i32, x: i32 } kernel k() {}'),
            ('E004', 'struct A { x: i32 } kernel k() { a = A(0.0); }'),
            ('E003', 'struct A { x: i32 } kernel k() { a = A(); }'),
            ('E004', 'struct A { x: i32 } kernel k() { a = A(1) + A(2); }'),
            ('E004', 'struct A { x: i32 } kernel k(a: A) { a.y = 1; }'),
            ('E004', 'struct A { x: i32 } struct B { x: i32 } kernel k(a: A) { a = B(1); }'),
            ('E004', 'kernel k() { a = mat2<i32>(1); }'),
            ('E004', 'kernel k() { a = mat2(1.0) * vec3(1.0); }'),
            ('E004', 'kernel k() { a = mat2(1.0) * mat3(1.0); }'),
            ('E004', 'kernel k() { a = transpose(vec3(1.0)); }'),
            ('E004', 'kernel k() { a = mat2(1.0).row2; }'),
            ('E004', 'kernel k() { a = vec4(mat2(1.0)); }'),
            ('E004', 'kernel k() { a = min(mat3(1.0), 1.0); }'),
            ('E004', 'fn f(a: i32[]) {} kernel k(b: f32[]) { f(b); }'),
            ('E004', 'fn f(a: i32[]) {} kernel k(b: i32[]) { f(b[0]); }'),
            ('E010', 'fn f(a: i32[]) { a[2] = 1; } kernel k() { global t: i32[2]; f(t); }'),
            ('E005', 'kernel k() { for p in parallel2d(1, 2, 3) {} }'),
            ('E005', 'kernel k() { for p in parallel2d(1, lane_id(), WARP_SIZE) {} }'),
            ('E004', 'kernel k() { for p in parallel2d(1, 2, WARP_SIZE) { p.y = 0; } }'),
            ('E006', 'kernel k() { for p in parallel2d(1, 2, WARP_SIZE) { barrier(); } }'),
            ('E006', 'struct A { x: vec2<i32> } kernel k(a: A) { a.x.y = lane_id(); '
                     'if a.x.y == 1 { barrier(); } }'),
        ]
        for code, src in cases:
            with self.subTest(src=src), self.assertRaisesRegex(compiler.SgError, code):
                compiler.compile_source(src)

    def test_li_and_labels(self):
        asm = assembly.assemble('j done\nli r1, 0xdeadbeef\ndone: exit')
        self.assertFalse(asm.errors)
        self.assertEqual(assembly.branch_target(asm.instrs[0].encoding, 0), asm.instrs[-1].pc)
        for line in ('li r1, 0x100000000', 'li r1, -2147483649', 'li r1', '@p1 li r1, 1',
                     'exit r1', 'nop r1', '@p2 j x', 'x: x: exit'):
            self.assertTrue(assembly.assemble(line).errors, line)


@unittest.skipUnless('SG_BUILD' in os.environ, '通过 make check-sg 运行')
class FrameTests(unittest.TestCase):
    def launch(self, root, *args, rc=0):
        command = [sys.executable, SW.parent / 'sg', *args]
        if RTL and args[0] == 'run':
            command += ['--backend', 'rtl']
        result = subprocess.run(command, cwd=root, text=True, capture_output=True, timeout=120)
        self.assertEqual(result.returncode, rc, (result.stdout + result.stderr)[-1200:])
        return result.stdout + result.stderr

    def test_life_template(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.launch(root, 'new', 'life', 'my life.sg')
            source = root / 'my life.sg'
            original = source.read_text()
            self.launch(root, 'new', 'ripple', 'my life.sg', rc=1)
            self.assertEqual(source.read_text(), original)
            args = ['run', source.name, '--headless', '--fb', '13x9', '--warps', '5', '--ref', 'life']
            out = self.launch(root, *args, '--frames', '5', '--ppm-dir', 'a/b', '--dump', 'last.ppm')
            self.assertIn('校验', out)
            frames = sorted((root / 'a/b').glob('*.ppm'))
            self.assertEqual(len(frames), 5)
            self.assertEqual(frames[-1].read_bytes(), (root / 'last.ppm').read_bytes())
            self.assertNotEqual(frames[0].read_bytes(), frames[1].read_bytes())
            source.write_text(original.replace('count == 3', 'count == 8'))
            out = self.launch(root, *args, '--frames', '2', rc=3)
            self.assertIn('life 第 1 帧像素 (', out)

    def test_life_shuffle_edges(self):
        # 单列时左右邻居重合。尾组仅一个 lane 时，两边都要补读。
        lanes = HW['WARP_SIZE']
        for w, h in ((1, 1), (1, 7), (lanes-1, 3), (lanes, 1), (lanes+1, 5), (3*lanes, 7)):
            with self.subTest(w=w, h=h):
                out = self.launch(SW.parent, 'run', 'life', '--fb', f'{w}x{h}',
                                  '--warps', '2', '--frames', '4', '--ref', 'life')
                self.assertIn('校验', out)

    def test_custom_frames(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 用浮点状态逐帧累加。输入来自相邻列，检查行尾折回和换页。
            (root / 'offset.sg').write_text('fn left(x: i32, w: i32) -> i32 { return (x+w-1)%w; }')
            (root / 'clear.sg').write_text("""import "offset.sg";
kernel custom(w: i32, h: i32, stride: i32, t: i32, a: f32[], b: f32[]) {
    for p in parallel2d(w, h, stride) {
        var i = p.y * w + p.x;
        var v = f32(i);
        if t > 0 { v = a[p.y * w + left(p.x, w)] + 1.0; }
        b[i] = v;
        framebuffer[i] = 0xff000000 | i32(v);
    }
}""")
            self.launch(root, 'run', 'clear.sg', '--fb', '9x3', '--warps', '1',
                        '--frames', '4', '--ppm-dir', 'frames')
            for t in range(4):
                data = (root / f'frames/frame_{t:04d}.ppm').read_bytes()
                expected = b''.join(bytes((0, 0, y * 9 + (x-t) % 9 + t))
                                    for y in range(3) for x in range(9))
                self.assertEqual(data, b'P6\n9 3\n255\n' + expected)

    def test_frame_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.launch(root, 'new', 'ripple')
            self.assertIn('帧内核需要', self.launch(root, 'run', SW / 'sg/abs.sg', '--headless', rc=1))
            self.assertIn('15 MiB', self.launch(root, 'run', 'life', '--fb', '2048x2048', rc=1))
            self.assertIn('--frames', self.launch(root, 'run', 'life', '--frames', '0', rc=1))
            self.assertIn('覆盖', self.launch(root, 'run', 'ripple.sg', '--dump', 'ripple.sg', rc=1))
            self.launch(root, 'run', 'ripple', '--fb', '1x1', '--dump', root, rc=1)

    def test_ripple_and_barrier(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.launch(root, 'run', 'ripple', '--fb', '3x2', '--dump', 'test.ppm')
            ring, center = bytes.fromhex('162c4f'), bytes.fromhex('142044')
            self.assertEqual((root / 'test.ppm').read_bytes(), b'P6\n3 2\n255\n' + ring*4 + center + ring)
            src = root / 'once.sg'
            src.write_text("""kernel once(w:i32, h:i32, stride:i32, t:i32) {
    barrier();
    for i in parallel(w*h, stride) { framebuffer[i] = stride; }
}""")
            self.launch(root, 'run', src, '--fb', '1x1', '--dump', 'first.ppm')
            self.assertEqual((root / 'first.ppm').read_bytes()[-1], HW['WARPS_PER_SM'] * HW['WARP_SIZE'])
            out = self.launch(root, 'run', src, '--warps', str(HW['WARPS_PER_SM'] + 1), '--headless', rc=1)
            self.assertIn('barrier()', out)


class RunsKernel:
    def execute(self, path, args):
        exe = RTL or BUILD / 'simulator'
        p = subprocess.run([exe, '--image', path, *args], capture_output=True,
                           text=True, timeout=120)
        self.assertEqual(p.returncode, 0, (p.stdout + p.stderr)[-900:])
        return p.stdout + p.stderr


@unittest.skipUnless('SG_BUILD' in os.environ, '通过 make check-sg 运行')
class BackendTests(RunsKernel, unittest.TestCase):
    def run_sg(self, source, count, params=()):
        with tempfile.TemporaryDirectory() as tmp:
            image = Path(tmp) / 'case.bin'
            dump = Path(tmp) / 'words'
            _, _, asm = compiler.compile_kernel(source, path=SW / 'sg' / 'case.sg')
            image.write_bytes(asm.image())
            args = ['--warps', '1', '--no-check', '--dump', f"{HW['FB_BASE']:#x},{count},{dump}"]
            for i, word in enumerate(params):
                args += ['--param', f'{i*4}={word:#x}']
            self.execute(image, args + (['--no-perf'] if RTL else ['--strict-mem']))
            if RTL:
                return list(struct.unpack(f'<{count}I', dump.read_bytes()))
            return [int(line.split()[1], 16) for line in dump.read_text().splitlines()]

    def test_vectors_and_swizzle(self):
        src = """kernel k(seed: vec3<i32>, dst: vec3<i32>[]) {
            var i = thread_id();
            var v = seed + i;
            v.xy = v.yx;
            v = v.zxy;
            dst[i] = v;
            dst[i].zy = dst[i].yz;
        }"""
        self.assertEqual(self.run_sg(src, 24, [1, 2, 3, HW['FB_BASE']]),
                         [x + i for i in range(8) for x in (3, 1, 2)])

    def test_struct_buffers(self):
        src = """struct Pixel { channels: vec2<i32>, tag: i32 }
struct Pair { first: Pixel, second: Pixel }
fn paint(dst: Pair[], i: i32, p: Pixel) {
    dst[i] = Pair(p, Pixel(p.channels + 4, p.tag));
    dst[i].second.channels.yx = dst[i].second.channels.xy;
}
kernel k(out: Pair[], seed: Pixel) {
    var i = thread_id();
    var pixel = seed;
    pixel.channels += i;
    paint(out, i, pixel);
}"""
        self.assertEqual(self.run_sg(src, 48, [HW['FB_BASE'], 1, 2, 7]),
                         [x for i in range(8) for x in (i+1, i+2, 7, i+6, i+5, 7)])

    def test_small_matrices(self):
        src = """kernel k() {
    if lane_id() == 0 {
        var a = mat2(1.0, 2.0, 3.0, 4.0);
        var b = mat2(vec2(5.0, 6.0), vec2(7.0, 8.0));
        var c = a * b;
        framebuffer[0] = i32(c.row0.x);
        framebuffer[1] = i32(c.row0.y);
        framebuffer[2] = i32(c.row1.x);
        framebuffer[3] = i32(c.row1.y);
        framebuffer[4] = i32((vec2(1.0, 2.0) * a).x);
        framebuffer[5] = i32((transpose(a) * vec2(1.0, 2.0)).y);
    }
    if lane_id() == 1 {
        var m = mat3(2.0);
        m.row0.yz = vec2(3.0, 4.0);
        framebuffer[6] = i32((m * vec3(1.0, 2.0, 3.0)).x);
    }
    if lane_id() == 2 {
        var m = mat4<f32>(1.0);
        m.row3.w = 5.0;
        var v = m * vec4(2.0);
        framebuffer[7] = i32(v.w);
    }
}"""
        self.assertEqual(self.run_sg(src, 8), [19, 22, 43, 50, 7, 10, 20, 10])

    def test_matrix_library(self):
        src = """import "lib/matrix.sg";
kernel k(out: f32[]) {
    per_warp a: f32[55];
    per_warp x: f32[11];
    per_warp y: f32[5];
    for i in parallel(55, WARP_SIZE) { a[i] = f32(i); }
    for i in parallel(11, WARP_SIZE) { x[i] = f32(i + 1); }
    sm_barrier();
    gemv(a, x, y, 5, 11, WARP_SIZE);
    sm_barrier();
    axpby(x, y, 2.0, 0.5, 5, WARP_SIZE);
    transpose_f32(a, out, 5, 11, WARP_SIZE);
    sm_barrier();
    for i in parallel(5) { out[55+i] = y[i]; }
}"""
        values = [row*11 + col for col in range(11) for row in range(5)]
        values += [2*(i+1) + 0.5*sum((i*11+k)*(k+1) for k in range(11)) for i in range(5)]
        self.assertEqual(self.run_sg(src, 60, [HW['FB_BASE']]),
                         list(struct.unpack('<60I', struct.pack('<60f', *values))))

    def test_gemm_edges(self):
        for m, n, k, warps, rows in [(7, 13, 11, 3, True), (9, 1, 5, 1, False),
                                    (1, 7, 3, 2, True), (17, 18, 5, 5, False)]:
            with self.subTest(shape=(m, n, k)), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                bench.prepare(root, m, n, k, warps, rows)
                bench.run(root, RTL or BUILD / 'simulator', RTL, rows, False, HW['CP_TIMEOUT_CYCLES'])

    def test_strided_gemm(self):
        src = """import "lib/matrix.sg";
kernel k(a: f32[], b: f32[], c: f32[], m: i32, n: i32, depth: i32, stride: i32,
         pitch: i32, spacing: i32) {
    for i in parallel(m * depth, stride) {
        a[(i / depth) * pitch + (i % depth) * spacing] = 0.25 * f32(i + 1);
    }
    for i in parallel(depth * n, stride) { b[i] = f32(i - 2); }
    sm_barrier();
    gemm_strided(a, b, c, m, n, depth, stride, pitch, spacing);
}"""
        params = [HW['DDR_BASE'], HW['DDR_BASE'] + 4096, HW['FB_BASE'], 5, 3, 3, 8, 8, 2]
        expected = [sum(0.25*(i*3+t+1)*(t*3+j-2) for t in range(3))
                    for i in range(5) for j in range(3)]
        self.assertEqual(self.run_sg(src, 15, params),
                         list(struct.unpack('<15I', struct.pack('<15f', *expected))))

    def test_graphics_functions(self):
        src = """import "lib/color.sg";
import "lib/geometry.sg";
import clear.sg;
fn paint(i: i32, color: vec4<f32>) { framebuffer[i] = pack_argb8(color); }
fn pick(i: i32) -> vec4<f32> {
    if i == 0 『 return vec4<f32>(1.0, 0.0, 0.0, 1.0); 』
    if i == 1 { return rgba(-0.2, 0.5, 3.0, 0.5); }
    return unpack_argb8(clear_color(0x7f123456, 0, 6));
}
kernel k() {
    var i = thread_id();
    if i < 3 { paint(i, pick(i)); }
    if i == 3 {
        var v = cross(vec3(1.0, 0.0, 0.0), vec3(0.0, 1.0, 0.0));
        paint(i, vec4(v, 1.0));
    }
    if i == 4 {
        var p = rotate(vec2(1.0, 0.0), vec2(0.0, 1.0));
        paint(i, vec4(p, length(normalize(vec2(0.0))), 1.0));
    }
    if i == 5 {
        var v = reflect(vec2(0.0, -1.0), vec2(0.0, 1.0));
        paint(i, vec4(v, dot(v, v), 1.0));
    }
    if i == 6 {
        var v = normalize(vec2(3.0, 4.0));
        paint(i, vec4(v, smoothstep(0.0, 1.0, 0.5), 1.0));
    }
    if i == 7 {
        var c = vec4<f32>(1.0);
        c.rgb = min(vec3(0.25, 0.5, 2.0), 1.0);
        paint(i, vec4(c.bgr, c.a));
    }
}"""
        self.assertEqual(self.run_sg(src, 8),
                         [0xffff0000, 0x800080ff, 0x7f123456, 0xff0000ff,
                          0xff00ff00, 0xff00ffff, 0xff99cc80, 0xffff8040])

    def test_control_flow_and_scope(self):
        src = """fn choose(i: i32, even: bool) -> i32 {
    var x = 10;
    if even { return x + i; } else { return x - i; }
}
kernel k() {
    var x = 20;
    var i = thread_id();
    var even: bool = (i & 1) == 0;
    var n = 0;
    while n < 2 『 n += 1; 』
    framebuffer[i] = choose(i, even && true) + choose(i, !even) + x + n;
}"""
        self.assertEqual(self.run_sg(src, 8), [42] * 8)

    def test_sunset_budget(self):
        # 显式上限要覆盖画布自动预算，包括 RTL 中的 CP 计数器。
        image = BUILD / 'sg' / 'sunset.bin'
        args = ['--fb', '800x500', '--max-cycles', '2048']
        if RTL:
            args += ['--no-perf']
        p = subprocess.run([RTL or BUILD / 'simulator', '--image', image, *args],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn('TIMEOUT', p.stdout + p.stderr)
        if RTL:
            self.assertIn('CP_ERROR=4', p.stderr)

    def test_sunset_sizes(self):
        image = BUILD / 'sg' / 'sunset.bin'
        for size in ('1x1', '7x65', '65x17'):
            with self.subTest(size=size):
                args = ['--fb', size, '--check']
                if RTL:
                    args += ['--no-perf', '--frames', '2', '--fps', '0']
                out = self.execute(image, args)
                self.assertIn('sunset 校验通过', out)
                if RTL:
                    self.assertIn('sunset 完成: 2 帧', out)

    def test_builtin_kernels(self):
        for name in ('abs', 'gouraud', 'clear', 'anim', 'matmul', 'sunset', 'weave'):
            with self.subTest(kernel=name):
                args = ['--check']
                if RTL:
                    args += ['--no-perf']
                if name in ('clear', 'anim'):
                    args += (['--frames', '3'] if RTL else ['--param', '12=123'])
                    args += (['--warps', '8', '--fb', '37x9'] if name == 'clear'
                             else ['--warps', '5', '--fb', '32x32'])
                if name == 'sunset':
                    args += ['--fb', '37x23', '--warps', '8']
                if name == 'weave':
                    args += ['--fb', '37x23', '--warps', '5', '--param', '12=0xffbc284f']
                if name in ('abs', 'gouraud'):
                    args += ['--warps', '5']
                out = self.execute(BUILD / 'sg' / (name + '.bin'), args)
                self.assertIn(name + ' 校验通过', out)


@unittest.skipUnless('SG_BUILD' in os.environ and not RTL, '需要 C++ 模拟器的 --write-word')
class SimulatorTests(RunsKernel, unittest.TestCase):
    def test_gemm_speed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bench.prepare(root, 64, 64, 64, bench.MAX_WARPS, False)
            tiled, basic = [bench.run(root, BUILD / 'simulator', False, False, mode, 1 << 24)
                            for mode in (False, True)]
            self.assertLess(tiled, basic)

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

    def test_large_sunset(self):
        image = BUILD / 'sg' / 'sunset.bin'
        with tempfile.TemporaryDirectory() as tmp:
            ppm = Path(tmp) / 'sunset.ppm'
            out = self.execute(image, ['--fb', '800x500', '--fb-out', ppm, '--check'])
            self.assertIn('TIMEOUT_CYCLES=51200000', out)
            self.assertIn('sunset 校验通过', out)
            self.assertEqual(ppm.stat().st_size, len(b'P6\n800 500\n255\n') + 800 * 500 * 3)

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
