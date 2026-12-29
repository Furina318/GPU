#!/usr/bin/env python3
"""SimpleGPU SG → 带源码注释的 .S → SGK1 镜像。语言和示例见 sw/grammer.md。"""

import argparse
import operator
import struct
import sys
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

if __package__:
    from . import assembly, sg_parser as sg, sg_module
    from .sg_types import Value
    from . import sg_vectors as vec
else:
    import assembly
    import sg_parser as sg
    import sg_module
    from sg_types import Value
    import sg_vectors as vec

SgError = sg.SgError
HW = assembly.HW
WORD = 4
HW_CONSTANTS = ('WARP_SIZE', 'WARPS_PER_SM', 'NUM_SM', 'CONST_BASE', 'FB_BASE', 'DDR_BASE')

INT_OP = {'+': 'add', '-': 'sub', '*': 'mul', '/': 'div', '%': 'rem',
          '&': 'and', '|': 'or', '^': 'xor', '<<': 'sll', '>>': 'sra', '>>>': 'srl'}
FP_OP = {'+': 'fadd', '-': 'fsub', '*': 'fmul', '/': 'fdiv'}
IMM_OP = {'+': 'addi', '-': 'addi', '&': 'andi', '|': 'ori', '^': 'xori',
          '<<': 'slli', '>>': 'srai', '>>>': 'srli'}
COMPARE = {'==': 'eq', '!=': 'ne', '<': 'lt', '<=': 'le', '>': 'gt', '>=': 'ge'}
FOLD = {'+': operator.add, '-': operator.sub, '*': operator.mul, '&': operator.and_,
        '|': operator.or_, '^': operator.xor, '<<': operator.lshift, '>>': operator.rshift,
        '>>>': lambda a, b: (a & 0xffffffff) >> b}

# 只有显式调用 fma 才做单次舍入的乘加。
FUNCTIONS = {
    'sqrt': ('fsqrt', 'float', ('float',)),
    'fma': ('fma.f32', 'float', ('float', 'float', 'float')),
    'min': ('fmin', 'float', ('float', 'float')),
    'max': ('fmax', 'float', ('float', 'float')),
    'float': ('i2f', 'float', ('int',)),
    'int': ('f2i', 'int', ('float',)),
    'warp_sum': ('reduce.add.f32', 'float', ('float', 'float')),
    'warp_max': ('reduce.max.f32', 'float', ('float', 'float')),
}
SHUFFLES = {'shuffle': 'shfl.idx', 'shuffle_down': 'shfl.down', 'shuffle_xor': 'shfl.xor'}
ALIASES = {'i32': 'int', 'f32': 'float', 'tid': 'lane_id', 'wid': 'warp_id',
           'i2f': 'float', 'f2i': 'int', 'bar': 'barrier'}
VARYING = {'thread_id', 'lane_id', 'warp_id', 'ldx', 'lds', 'warp_sum', 'warp_max'} | set(SHUFFLES)
BUILTINS = (VARYING | set(FUNCTIONS) | set(ALIASES) | set(sg.VECTORS + sg.MATRICES) | vec.VECTOR_OPS |
            {'bool', 'true', 'false', 'barrier', 'sm_barrier', 'exit', 'ceildiv',
             'stx', 'sts', 'parallel', 'parallel2d', 'range', 'framebuffer', 'transpose'})


def signed(n):
    return assembly.sext(n & 0xffffffff, 32)


def uniform(e, varying):
    """常量、参数和仅由它们计算的值对所有线程一致。"""
    if isinstance(e, sg.Member):
        return uniform(e.base, varying)
    if isinstance(e, sg.Var):
        return e.index is None and e.name not in varying
    if isinstance(e, sg.Call):
        return (e.name + '()' not in varying
                and all(uniform(arg, varying) for arg in e.args))
    if isinstance(e, sg.Bin):
        return uniform(e.lhs, varying) and uniform(e.rhs, varying)
    if isinstance(e, sg.Un):
        return uniform(e.operand, varying)
    return True


def varying_names(body, initial):
    """保守检查循环回边和条件赋值，防止第二轮才发散的屏障。"""
    varying = set(initial)

    def visit(stmts, divergent=False):
        for st in stmts:
            if isinstance(st, sg.Assign):
                if divergent or not uniform(st.value, varying):
                    target, _ = sg.member_path(st.target)
                    varying.add(target.name)
            elif isinstance(st, sg.If):
                branch = divergent or not uniform(st.cond, varying)
                visit(st.then_body, branch)
                visit(st.else_body, branch)
            elif isinstance(st, sg.WhenStmt):
                visit([st.body], divergent or not uniform(st.cond, varying))
            elif isinstance(st, sg.While):
                visit(st.body, divergent or not uniform(st.cond, varying))
            elif isinstance(st, sg.For):
                uneven = st.iterator.name in ('parallel', 'parallel2d') or not uniform(st.iterator, varying)
                if uneven:
                    varying.add(st.name)
                visit(st.body, divergent or uneven)

    while True:
        count = len(varying)
        visit(body)
        if len(varying) == count:
            return varying


@dataclass
class Array:
    ty: str
    space: str                 # g 或 s
    base: int = 0              # 固定地址或共享区字节偏移
    pointer: Optional[str] = None  # 由参数传入的基址寄存器
    length: Optional[int] = None
    per_warp: bool = False


class Generator:
    def __init__(self, program, global_base, comments):
        self.program = program
        self.kernel = program.kernel
        self.layout = program.layout
        self.path = program.path
        self.return_value = None
        self.legacy = program.kernel.legacy
        self.comments = comments
        self.out = []
        self.emitted = 0
        self.line = 1
        self.seq = 0
        self.labels = {}
        self.references = []
        self.varying_calls = {name + '()' for name in program.varying}
        self.varying = varying_names(self.kernel.body, self.varying_calls)
        self.divergent = False
        self.pred = ''  # 旧式 when 单语句的访存与最终写回
        self.pred_used = False
        self.next_reg = 1
        self.peak = 0
        self.shared = 0
        self.global_base = global_base
        self.cross_warp = []
        self.has_barrier = False
        self.params = {}
        self.vars = {'framebuffer': Array('int', 'g', base=HW['FB_BASE'])}
        self.constants = program.constants

    def emit(self, text, comment=''):
        self.emitted += 1
        # 先限制内联规模，最终容量仍以汇编器展开伪指令后的结果为准。
        if self.emitted * WORD + HW['IMG_HDR_BYTES'] > HW['INSTR_SRAM_SIZE']:
            raise SgError('E015', self.line, '内核展开后超出指令容量')
        line = '    ' + text
        if comment and self.comments:
            line = f"{line:<36}; {comment}"
        self.out.append(line)

    def label(self, name):
        self.out.append(name + ':')

    def new_label(self, kind):
        self.seq += 1
        return f'__{kind}{self.seq}'

    def alloc(self):
        if self.next_reg >= HW['NUM_GPR']:
            raise SgError('E001', self.line, f"可用的 {HW['NUM_GPR'] - 1} 个寄存器已用完")
        reg = f'r{self.next_reg}'
        self.peak = max(self.peak, self.next_reg)
        self.next_reg += 1
        return reg

    def registers(self, n):
        return self.alloc() if n == 1 else tuple(self.alloc() for _ in range(n))

    def copy(self, dst, src, comment=''):
        if dst.ty != src.ty:
            raise SgError('E004', self.line, f"需要 {dst.ty}，得到 {src.ty}")
        regs = src.regs
        if dst.reg == src.reg:
            return
        # 先保存整个右值，让 v.xy = v.yx 和 v = v.wzyx 同时生效。
        if set(dst.regs).intersection(regs):
            snapshot = self.registers(len(regs))
            self.copy(Value(snapshot, src.ty), src)
            regs = snapshot
        for rd, rs in zip(dst.regs, regs):
            if rd != rs:
                self.emit(f'{self.pred}mov {rd}, {rs}', comment)

    @contextmanager
    def temps(self):
        """表达式和语句按栈分配临时寄存器，结束时整体归还。"""
        mark = self.next_reg
        yield
        self.next_reg = mark

    @contextmanager
    def scope(self, divergent=False):
        outer, prev = self.vars, self.divergent
        self.vars = outer.copy()
        self.divergent |= divergent
        with self.temps():
            yield
        self.vars, self.divergent = outer, prev

    def check_name(self, name, line):
        if (name in self.vars or name in self.constants or name.startswith('__') or
                (not self.legacy and name in ('true', 'false'))):
            raise SgError('E008', line, f"{name} 已声明或是保留名称")

    def constant(self, e):
        """仅折叠纯整数运算。除法、余数交给 GPU，保留其舍入及除零语义。"""
        if isinstance(e, sg.Num) and not e.is_float and type(e.value) is int:
            if not -(1 << 31) <= e.value < (1 << 32):
                raise SgError('E004', e.line, "整数超出 32 位")
            return signed(e.value)
        if isinstance(e, sg.Var) and e.index is None and e.name in self.constants:
            return signed(self.constants[e.name])
        if isinstance(e, sg.Sym) and e.off is None:
            return signed(self.base(e.name, e.line))
        if isinstance(e, sg.Un) and e.op in ('-', '~'):
            a = self.constant(e.operand)
            if a is not None:
                return signed(-a if e.op == '-' else ~a)
        if isinstance(e, sg.Bin) and e.op in FOLD:
            a, b = self.constant(e.lhs), self.constant(e.rhs)
            if a is not None and b is not None:
                if e.op in ('<<', '>>', '>>>'):
                    b &= 31
                return signed(FOLD[e.op](a, b))
        return None

    def base(self, name, line):
        if name not in self.constants:
            raise SgError('E009', line, f"未定义符号 @{name}")
        addr = self.constants[name]
        if addr % WORD:
            raise SgError('E010', line, f"@{name} 未按 4 字节对齐")
        return addr

    def parameter_address(self, name, offset):
        base = self.base(name, offset.line)
        off = self.constant(offset)
        if off is None or off < 0 or off % WORD or base + off >= 1 << 32:
            raise SgError('E010', offset.line, "偏移必须是 4 字节对齐的非负整数常量")
        if base == HW['CONST_BASE'] and off >= HW['CONST_SIZE']:
            raise SgError('E010', offset.line, "偏移超出常量区")
        return base, off

    def declare_local(self, d):
        for n in d.names:
            self.check_name(n, d.line)
            self.vars[n] = Value(self.registers(self.layout.width(d.vtype)), d.vtype)

    def declare(self):
        for d in self.kernel.decls:
            self.line = d.line
            if isinstance(d, sg.VarDecl):
                self.declare_local(d)
            elif isinstance(d, sg.ArrayDecl):
                self.check_name(d.name, d.line)
                length = self.constant(d.length)
                if length is None or length < 1:
                    raise SgError('E010', d.line, "数组长度必须是正整数常量")
                if d.space == 'shared':
                    private = d.scope == 'per_warp'
                    a = Array(d.vtype, 's', self.shared, length=length, per_warp=private)
                    self.shared += length * WORD * self.layout.width(d.vtype) * (HW['WARPS_PER_SM'] if private else 1)
                    if self.shared > HW['SHARED_MEM_SIZE']:
                        raise SgError('E011', d.line, f"需要 {self.shared} B，每个 SM 只有 "
                                      f"{HW['SHARED_MEM_SIZE']} B")
                    if not private:
                        self.cross_warp.append(d)
                else:
                    a = Array(d.vtype, 'g', self.global_base, length=length)
                    self.global_base += length * WORD * self.layout.width(d.vtype)
                    if self.global_base > 1 << 32:
                        raise SgError('E010', d.line, "全局数组超出地址空间")
                self.vars[d.name] = a

        # 参数从常量区依次读取。超过 imm9 的偏移换一个基址寄存器值。
        loads = []
        for d in self.kernel.decls:
            if not isinstance(d, sg.ParamDecl):
                continue
            self.line = d.line
            if d.name in self.params:
                raise SgError('E008', d.line, f"参数 {d.name} 重复")
            if self.legacy and d.name in self.vars:
                old = self.vars[d.name]
                if not isinstance(old, Value) or old.ty != d.vtype:
                    raise SgError('E004', d.line, f"参数 {d.name} 与原声明不一致")
                reg = old.reg
            else:
                self.check_name(d.name, d.line)
                reg = self.alloc() if d.is_array else self.registers(self.layout.width(d.vtype))
                self.vars[d.name] = (Array(d.vtype, 'g', pointer=reg) if d.is_array
                                     else Value(reg, d.vtype))
            base, off = self.parameter_address(d.base, d.offset)
            self.params[d.name] = off
            for i, part in enumerate(Value(reg, d.vtype).regs):
                pos = off + WORD * i
                if base + pos >= 1 << 32 or (base == HW['CONST_BASE'] and pos >= HW['CONST_SIZE']):
                    raise SgError('E010', d.line, "参数超出常量区")
                loads.append((d, part, base + pos, pos))
        if loads:
            with self.temps():
                ptr, current = self.alloc(), None
                for d, reg, addr, off in loads:
                    if current is None or not -256 <= addr - current <= 255:
                        current = addr & ~255
                        self.emit(f'li {ptr}, {current:#x}', '参数区基址')
                    self.emit(f'ld.g {reg}, {addr - current}({ptr})',
                              f"{d.name}: {d.vtype}{'[]' if d.is_array else ''} (+{off} B)")

    def load_int(self, n):
        if n == 0:
            return 'r0'
        r = self.alloc()
        self.emit(f'li {r}, {n}')
        return r

    def address(self, a, target):
        if target.index is None:
            raise SgError('E004', target.line, f"请为数组 {target.name} 指定下标")
        idx = self.constant(target.index)
        if idx is not None and (idx < 0 or (a.length is not None and idx >= a.length)):
            raise SgError('E010', target.line, f"{target.name}[{idx}] 越界")
        i = self.typed(target.index, 'int')
        base = a.pointer or self.load_int(a.base)
        addr = self.alloc()
        if a.per_warp:
            # wid 是全局编号，SM1 和 SM0 的共享区各自从 0 开始。
            slot = self.alloc()
            self.emit(f'wmov {slot}, wid')
            count = self.load_int(HW['WARPS_PER_SM'])
            self.emit(f'remu {slot}, {slot}, {count}')
            size = self.load_int(a.length * WORD * self.layout.width(a.ty))
            self.emit(f'imad {slot}, {slot}, {size}, {base}', f'{target.name} 的 warp 分区')
            base = slot
        if self.layout.width(a.ty) == 1:
            self.emit(f'slli {addr}, {i}, 2', '字下标转为字节偏移')
        else:
            stride = self.load_int(WORD * self.layout.width(a.ty))
            self.emit(f'mul {addr}, {i}, {stride}', '元素下标转为字节偏移')
        if base != 'r0':
            self.emit(f'add {addr}, {base}, {addr}', f'{target.name} 的元素地址')
        return addr

    def typed(self, e, ty):
        v = self.expr(e, want=ty)
        if v.ty != ty:
            raise SgError('E004', e.line, f"需要 {ty}，得到 {v.ty}")
        return v.reg

    def expr_type(self, e):
        """预先确定结果的布局以便分配寄存器，发射时检查每个实参的实际类型。"""
        if isinstance(e, sg.Var):
            if e.name in self.constants:
                return 'int'
            if e.name not in self.vars:
                raise SgError('E009', e.line, f"请先给 {e.name} 赋值或声明为参数")
            return self.vars[e.name].ty
        if isinstance(e, sg.Member):
            base, path = sg.member_path(e)
            return self.layout.select(self.expr_type(base), path)[1]
        if isinstance(e, sg.Num):
            if isinstance(e.value, bool):
                return 'bool'
            return 'float' if e.is_float else 'int'
        if isinstance(e, sg.Call):
            name = ALIASES.get(e.name, e.name)
            if name in self.program.structs:
                return name
            if name in self.program.functions:
                return self.program.functions[name].result or 'int'
            if sg.matrix_size(name):
                return f'mat{sg.matrix_size(name)}<float>'
            if sg.is_vector(name):
                if '<' in name:
                    return name
                scalar = sg.element(self.expr_type(e.args[0])) if e.args else 'int'
                return sg.vector_type(int(name[3]), scalar)
            if name in ('transpose', 'mix', 'reflect', 'normalize', *SHUFFLES) and e.args:
                return self.expr_type(e.args[0])
            if name in ('sqrt', 'min', 'max', 'fma', 'float', 'int'):
                types = [self.expr_type(a) for a in e.args]
                if any(sg.element(t) not in ('int', 'float') for t in types):
                    raise SgError('E004', e.line, f"{e.name} 需要数值标量或向量")
                width = max(map(self.layout.width, types), default=1)
                return sg.vector_type(width, 'int' if name == 'int' else 'float')
            if name in ('dot', 'length', 'distance', 'warp_sum', 'warp_max'):
                return 'float'
        if isinstance(e, sg.Bin):
            if e.op not in INT_OP:
                return 'bool'
            a, b = self.expr_type(e.lhs), self.expr_type(e.rhs)
            if sg.matrix_size(a) or sg.matrix_size(b):
                return vec.matrix_result(e, a, b)
            if a in self.program.structs or b in self.program.structs:
                raise SgError('E004', e.line, '请先选择结构体的数值字段')
            n = max(self.layout.width(a), self.layout.width(b))
            scalar = 'float' if 'float' in (sg.element(a), sg.element(b)) else 'int'
            return sg.vector_type(n, scalar)
        if isinstance(e, sg.Un):
            return 'bool' if e.op == '!' else self.expr_type(e.operand)
        return 'int'

    def expr_width(self, e):
        return self.layout.width(self.expr_type(e))

    def field_offsets(self, addr, slots):
        # 一个结构体可能有几十个字段。超出访存指令的 imm9 时先移动元素基址。
        if max(slots) * WORD <= 255:
            return slots
        start = min(slots)
        with self.temps():
            delta = self.load_int(start * WORD)
            self.emit(f'add {addr}, {addr}, {delta}', '结构体字段基址')
        return tuple(i - start for i in slots)

    def read_array(self, var, base, path, dest):
        slots, ty = self.layout.select(var.ty, path)
        result = Value(dest or self.registers(len(slots)), ty)
        with self.temps():
            addr = self.address(var, base)
            for reg, i in zip(result.regs, self.field_offsets(addr, slots)):
                self.emit(f'{self.pred}ld.{var.space} {reg}, {i * WORD}({addr})', base.name)
        return result

    def expr(self, e, dest=None, want=None):
        """want 仅解释旧语法的无类型读。数组始终使用声明中的元素类型。"""
        if want and want not in sg.SCALARS.values() and (isinstance(e, sg.Sym) or
                isinstance(e, sg.Call) and e.name in ('ldx', 'lds')):
            raise SgError('E004', e.line, '原始读取只支持标量，请使用带类型的数组')
        if isinstance(e, sg.Member):
            base, path = sg.member_path(e)
            if isinstance(base, sg.Var) and isinstance(self.vars.get(base.name), Array):
                return self.read_array(self.vars[base.name], base, path, dest)
            value = self.expr(base)
            return value.select(*self.layout.select(value.ty, path))
        if isinstance(e, sg.Call) and e.name == 'transpose':
            self.arity(e, 1)
            return vec.transpose(self.expr(e.args[0]), e.line)
        if isinstance(e, sg.Num) and isinstance(e.value, bool):
            return Value(self.load_int(int(e.value)), 'bool')
        if isinstance(e, sg.Var) and e.name not in self.constants:
            var = self.vars.get(e.name)
            if var is None:
                raise SgError('E009', e.line, f"请先给 {e.name} 赋值或声明为参数")
            if isinstance(var, Value):
                if e.index is not None:
                    raise SgError('E004', e.line, f"{e.name} 不是数组，不能加下标")
                return var
            if e.index is not None or not self.legacy:
                return self.read_array(var, e, [], dest)
        n = self.constant(e)
        if n is not None or isinstance(e, sg.Num):
            ty = 'int'
            if n is None:
                ty = 'float'
                try:
                    n = int.from_bytes(struct.pack('<f', e.value), 'little')
                except OverflowError:
                    raise SgError('E004', e.line, '浮点常量超出 FP32 范围')
            if not n:
                return Value('r0', ty)
            rd = dest or self.alloc()
            self.emit(f'li {rd}, {n}', str(e.value) if ty == 'float' else '')
            return Value(rd, ty)

        rd = dest or self.registers(self.expr_width(e))
        with self.temps():
            if isinstance(e, sg.Var):
                a = self.vars.get(e.name)
                if not isinstance(a, Array):
                    raise SgError('E004', e.line, f"{e.name} 不是数组")
                addr = self.address(a, sg.Var(e.line, e.name, sg.Num(e.line, 0, False)))
                self.emit(f'mov {rd}, {addr}')
                return Value(rd, 'int')
            if isinstance(e, sg.Sym):
                base, off = self.parameter_address(e.name, e.off)
                addr = self.load_int(base + off)
                self.emit(f'{self.pred}ld.g {rd}, 0({addr})')
                return Value(rd, want or 'int')
            if isinstance(e, sg.Bin) and e.op in INT_OP:
                return self.binary(e, rd)
            if isinstance(e, sg.Un) and e.op in ('~', '-'):
                x = self.expr(e.operand, want=want)
                ty = sg.element(x.ty)
                if sg.matrix_size(ty):
                    ty = 'float'
                if ty not in ('float', 'int') or (e.op == '~' and ty != 'int'):
                    raise SgError('E004', e.line, f'{e.op} 不支持 {x.ty}')
                result = Value(rd, x.ty)
                if ty == 'float':
                    mask = self.load_int(0x80000000)
                for dst, src in zip(result.regs, x.regs):
                    if ty == 'float':
                        self.emit(f'xor {dst}, {src}, {mask}', '翻转 FP32 符号位')
                    else:
                        op = 'not' if e.op == '~' else 'neg'
                        self.emit(f'{op} {dst}, {src}')
                return result
            if isinstance(e, sg.Call):
                return self.call(e, rd, want)
            if isinstance(e, (sg.Un, sg.Bin)):
                self.condition(e)
                self.emit(f'mov {rd}, r0')
                self.emit(f'@p1 addi {rd}, r0, 1')
                return Value(rd, 'bool')
        raise SgError('E004', e.line, '无法生成表达式')

    def promote(self, left, right):
        if left.ty == right.ty:
            return left, right
        if {left.ty, right.ty} != {'int', 'float'}:
            raise SgError('E004', self.line, f"{left.ty} 与 {right.ty} 不能混合运算")
        integer = left if left.ty == 'int' else right
        converted = Value(self.alloc(), 'float')
        self.emit(f'i2f {converted.reg}, {integer.reg}', '混合运算提升为 float')
        return (converted, right) if left.ty == 'int' else (left, converted)

    def binary(self, e, rd):
        left = self.expr(e.lhs)
        # 先判断立即形式，避免为同一个右操作数再生成一次装载。
        if left.ty == 'int' and e.op in IMM_OP:
            imm = self.constant(e.rhs)
            if imm is not None:
                op = IMM_OP[e.op]
                if e.op == '-':
                    imm = -imm
                if op in assembly.SHIFTS:
                    imm &= 31
                if -256 <= imm <= 255:
                    self.emit(f'{op} {rd}, {left.reg}, {imm}')
                    return Value(rd, 'int')
        right = self.expr(e.rhs)
        if sg.matrix_size(left.ty) or sg.matrix_size(right.ty):
            return vec.matrix_binary(self, e, rd, left, right)
        if left.ty in self.program.structs or right.ty in self.program.structs:
            raise SgError('E004', e.line, '请先选择结构体的数值字段')
        n = self.broadcast([left, right], e.line)
        if 'bool' in (left.ty, right.ty):
            raise SgError('E004', e.line, '布尔值不能进行算术运算')
        for i in range(n):
            with self.temps():
                a, b = self.promote(left.component(i), right.component(i))
                self.binary_part(e, rd if n == 1 else rd[i], a, b)
        return Value(rd, sg.vector_type(n, a.ty))

    @staticmethod
    def broadcast(values, line):
        n = max(len(v.regs) for v in values)
        if any(len(v.regs) not in (1, n) for v in values):
            raise SgError('E004', line, '向量维度必须一致')
        return n

    def binary_part(self, e, rd, left, right):
        ops = FP_OP if left.ty == 'float' else INT_OP
        if e.op == '%' and left.ty == 'float':
            raise SgError('E012', e.line, '% 只支持 int')
        if e.op not in ops:
            raise SgError('E004', e.line, f"{e.op} 只支持 int")
        self.emit(f'{ops[e.op]} {rd}, {left.reg}, {right.reg}')

    @staticmethod
    def arity(call, *counts):
        if len(call.args) not in counts:
            want = ' 或 '.join(map(str, counts))
            raise SgError('E003', call.line, f"{call.name}() 需要 {want} 个参数")

    def thread_id(self, rd):
        with self.temps():
            warp = self.alloc()
            self.emit(f'tmov {rd}, tid')
            self.emit(f'wmov {warp}, wid')
            lanes = self.load_int(HW['WARP_SIZE'])
            self.emit(f'imad {rd}, {warp}, {lanes}, {rd}', '全局线程编号')

    def call(self, e, rd, want):
        name = ALIASES.get(e.name, e.name)
        if name in self.program.functions:
            return self.inline(e, rd)
        if name in self.program.structs:
            fields = self.layout.fields[name]
            self.arity(e, len(fields))
            result = Value(rd, name)
            for arg, (slots, ty) in zip(e.args, fields.values()):
                with self.temps():
                    self.copy(result.select(slots, ty), self.expr(arg))
            return result
        if sg.matrix_size(name):
            return vec.construct_matrix(self, e, rd)
        if sg.is_vector(name):
            return vec.construct(self, e, rd)
        if name in vec.VECTOR_OPS:
            return vec.vector_call(self, e, rd)
        if name in ('thread_id', 'lane_id', 'warp_id'):
            self.arity(e, 0)
            if name == 'thread_id':
                self.thread_id(rd)
            else:
                self.emit(f'tmov {rd}, tid' if name == 'lane_id' else f'wmov {rd}, wid')
            return Value(rd, 'int')
        if name in ('ldx', 'lds'):
            self.arity(e, 1)
            addr = self.typed(e.args[0], 'int')
            op = 'ld.g' if name == 'ldx' else 'ld.s'
            self.emit(f'{self.pred}{op} {rd}, 0({addr})')
            return Value(rd, want or 'int')
        if name == 'ceildiv':
            self.arity(e, 2)
            a, b = [self.typed(arg, 'int') for arg in e.args]
            tmp = self.alloc()
            self.emit(f'addi {tmp}, {b}, -1')
            self.emit(f'add {tmp}, {a}, {tmp}')
            self.emit(f'divu {rd}, {tmp}, {b}')
            return Value(rd, 'int')
        if name in SHUFFLES:
            self.arity(e, 2)
            x = self.expr(e.args[0])
            if x.ty not in sg.SCALARS.values():
                raise SgError('E004', e.line, 'shuffle 需要标量')
            lane = self.typed(e.args[1], 'int')
            self.emit(f'{self.pred}{SHUFFLES[name]} {rd}, {x.reg}, {lane}')
            return Value(rd, x.ty)
        if name not in FUNCTIONS:
            raise SgError('E003', e.line, f"表达式中不能调用 {e.name}()")
        op, result, types = FUNCTIONS[name]
        if isinstance(rd, tuple) and name in ('sqrt', 'min', 'max', 'fma', 'float', 'int'):
            self.arity(e, len(types))
            args = [self.expr(a) for a in e.args]
            self.broadcast(args, e.line)
            if any(sg.element(a.ty) != ty for a, ty in zip(args, types)):
                raise SgError('E004', e.line, f"{name} 需要 {types[0]} 分量")
            for i, reg in enumerate(rd):
                parts = ', '.join(a.component(i).reg for a in args)
                self.emit(f'{op} {reg}, {parts}')
            return Value(rd, sg.vector_type(len(rd), result))
        if name in ('warp_sum', 'warp_max') and len(e.args) == 1:
            x = self.typed(e.args[0], 'float')
            seed = 'r0' if name == 'warp_sum' else self.load_int(0xff800000)
            regs = [x, seed]
        else:
            self.arity(e, len(types))
            regs = [self.typed(arg, ty) for arg, ty in zip(e.args, types)]
        prefix = self.pred if op in assembly.WARP_ALU else ''
        self.emit(f"{prefix}{op} {rd}, {', '.join(regs)}")
        return Value(rd, result)

    def condition(self, e):
        """结果放 p1。短路时，跳过右式的 lane 在收敛后仍保有左式的 p1。"""
        self.pred_used = True
        if isinstance(e, sg.Bin) and e.op in ('&&', '||'):
            end = self.new_label('short')
            self.condition(e.lhs)
            self.branch(end, end, e.op == '||')
            self.condition(e.rhs)
            self.label(end)
        elif isinstance(e, sg.Un) and e.op == '!':
            self.condition(e.operand)
            with self.temps():
                # 不直接把 < 换成 >=，否则 NaN 的结果会改变。
                tmp = self.alloc()
                self.emit(f'mov {tmp}, r0')
                self.emit(f'@p1 addi {tmp}, r0, 1')
                self.emit(f'setp.eq p1, {tmp}, r0')
        elif isinstance(e, sg.Bin) and e.op in COMPARE:
            with self.temps():
                a, b = self.promote(self.expr(e.lhs), self.expr(e.rhs))
                if a.ty not in sg.SCALARS.values() or (a.ty == 'bool' and e.op not in ('==', '!=')):
                    raise SgError('E004', e.line, '比较需要数值标量，布尔值仅支持 == 和 !=')
                kind = 'f' if a.ty == 'float' else ''
                self.emit(f'setp.{kind}{COMPARE[e.op]} p1, {a.reg}, {b.reg}')
        else:
            with self.temps():
                cond = self.typed(e, 'bool')
                self.emit(f'setp.ne p1, {cond}, r0')

    def branch(self, target, join, sense=False):
        self.pred_used = True
        prefix = '@p1' if sense else '@!p1'
        self.emit(f'{prefix} br.simt {target}, {join}', '汇编器在分支前插入 ipdom')

    def inline(self, call, rd):
        fn = self.program.functions[call.name]
        self.arity(call, len(fn.params))
        if (rd is None) != (fn.result is None):
            raise SgError('E003', call.line, f"{call.name} 的返回值用法有误")
        # 实参在调用者作用域内从左到右各求值一次。只读形参可直接引用其寄存器。
        local = {'framebuffer': self.vars['framebuffer']}
        varying = self.varying_calls.copy()
        for arg, (name, ty) in zip(call.args, fn.params):
            if ty.endswith('[]'):
                # 保留实参的地址空间、静态长度和 warp 分区，不复制数组。
                array = self.vars.get(arg.name) if isinstance(arg, sg.Var) and arg.index is None else None
                if not isinstance(array, Array) or array.ty != ty[:-2]:
                    raise SgError('E004', arg.line, f"{call.name} 的 {name} 需要 {ty} 数组")
                local[name] = array
                continue
            local[name] = Value(self.typed(arg, ty), ty, readonly=True)
            if not uniform(arg, self.varying):
                varying.add(name)
        outer = self.vars, self.varying, self.path, self.line, self.return_value, self.legacy
        self.legacy = False
        self.vars, self.varying = local, varying_names(fn.body, varying)
        self.path = fn.path
        self.return_value = Value(rd, fn.result) if rd is not None else None
        try:
            self.statements(fn.body)
            return self.return_value
        except SgError as err:
            err.path = err.path or fn.path
            raise
        finally:
            self.vars, self.varying, self.path, self.line, self.return_value, self.legacy = outer

    def assign(self, st):
        t, path = sg.member_path(st.target)
        var = self.vars.get(t.name)
        if st.declaration is not None:
            self.check_name(t.name, t.line)
        if isinstance(var, Array):
            with self.temps():
                addr = self.address(var, t)
                slots, ty = self.layout.select(var.ty, path, writing=True)
                src = self.expr(st.value, want=ty)
                if src.ty != ty:
                    raise SgError('E004', t.line, f"需要 {ty}，得到 {src.ty}")
                for i, reg in zip(self.field_offsets(addr, slots), src.regs):
                    self.emit(f'{self.pred}st.{var.space} {i * WORD}({addr}), {reg}', t.name)
            return
        if t.index is not None:
            raise SgError('E004' if var else 'E009', t.line, f"{t.name} 没有声明为数组")
        if var is None:
            self.check_name(t.name, t.line)
            if self.legacy or path:
                raise SgError('E009', t.line, f"未声明变量 {t.name}")
        elif var.readonly:
            raise SgError('E004', t.line, f"循环变量或函数形参 {t.name} 不能赋值")
        if path:
            var = var.select(*self.layout.select(var.ty, path, writing=True))
        n = self.expr_width(st.value)
        rd = var.reg if var else self.registers(n)
        want = var.ty if var else st.declaration
        with self.temps():
            # 整个向量的逐分量乘加可以直接写回累加器。涉及分量重排时保留快照。
            inplace_fma = (not path and isinstance(st.value, sg.Call) and st.value.name == 'fma'
                           and var is not None and n == len(var.regs)
                           and all(isinstance(a, sg.Var) and a.index is None for a in st.value.args))
            direct = not self.pred and (var is None or (n == 1 and len(var.regs) == 1) or inplace_fma)
            src = self.expr(st.value, dest=rd if direct else None, want=want or None)
            dst = Value(rd, want or src.ty)
            self.copy(dst, src, t.name)
            if var is None:
                self.vars[t.name] = dst

    def effect(self, call):
        name = ALIASES.get(call.name, call.name)
        if name in self.program.functions:
            self.inline(call, None)
            return
        if name in ('stx', 'sts'):
            self.arity(call, 2)
            addr = self.typed(call.args[0], 'int')
            val = self.expr(call.args[1])
            if val.ty not in sg.SCALARS.values():
                raise SgError('E004', call.line, '原始存储只支持标量')
            op = 'st.g' if name == 'stx' else 'st.s'
            self.emit(f'{self.pred}{op} 0({addr}), {val.reg}')
            return
        if name not in ('barrier', 'sm_barrier', 'exit'):
            raise SgError('E003', call.line, f"未知函数或没有使用返回值 {call.name}()")
        self.arity(call, 0)
        if self.divergent:
            raise SgError('E006', call.line, f"{call.name}() 需要所有线程一起执行")
        self.has_barrier |= name != 'exit'
        self.emit({'barrier': 'bar.sync', 'sm_barrier': 'bar.sm', 'exit': 'exit'}[name])

    def loop_value(self, e):
        """循环体可能会改写外层变量，进入循环时先把边界复制到独立寄存器。"""
        rd = self.alloc()
        if self.expr_width(e) != 1:
            raise SgError('E004', e.line, '循环范围必须是整数')
        with self.temps():
            value = self.expr(e, dest=rd)
            if value.ty != 'int':
                raise SgError('E004', e.line, '循环范围必须是整数')
            if value.reg != rd:
                self.emit(f'mov {rd}, {value.reg}')
        return rd

    @contextmanager
    def counted_loop(self, idx, limit, stride, end):
        self.emit(f'setp.lt p1, {idx}, {limit}')
        self.branch(end, end)
        if stride is not None:
            loop = self.new_label('loop')
            self.label(loop)
        with self.scope():
            yield
        if stride is not None:
            # 比较剩余距离，避免最后一次 idx + stride 有符号溢出导致死循环。
            remaining = self.alloc()
            self.emit(f'sub {remaining}, {limit}, {idx}')
            self.emit(f'setp.ltu p1, {stride}, {remaining}')
            self.emit(f'add {idx}, {idx}, {stride}')
            self.branch(loop, end, True)
        self.label(end)

    def parallel2d(self, st):
        """warp 跨行、lane 跨列，循环内部无需除法或取余。"""
        it = st.iterator
        self.arity(it, 3)
        self.check_name(st.name, st.line)
        if not uniform(it, self.varying):
            raise SgError('E005', it.line, 'parallel2d 的宽、高和线程数需要在所有线程间一致')
        step = self.constant(it.args[2])
        if step is not None and (step <= 0 or step % HW['WARP_SIZE']):
            raise SgError('E005', it.line, 'parallel2d 的线程数必须是 WARP_SIZE 的正整数倍')
        with self.scope(divergent=True):
            width, height, threads = [self.loop_value(a) for a in it.args]
            lanes = self.load_int(HW['WARP_SIZE'])
            warps, y = self.alloc(), self.alloc()
            self.emit(f'div {warps}, {threads}, {lanes}')
            end = self.new_label('rows')
            if step is None:
                self.emit(f'setp.gt p1, {warps}, r0')
                self.branch(end, end)
                self.emit(f'mul {y}, {warps}, {lanes}')
                self.emit(f'setp.eq p1, {y}, {threads}')
                self.branch(end, end)
            self.emit(f'wmov {y}, wid')
            with self.counted_loop(y, height, warps, end):
                x = self.alloc()
                self.emit(f'tmov {x}, tid')
                with self.counted_loop(x, width, lanes, self.new_label('cols')):
                    self.vars[st.name] = Value((x, y), 'vec2<int>', readonly=True)
                    self.statements(st.body)

    def for_loop(self, st):
        it = st.iterator
        if it.name == 'parallel2d':
            self.parallel2d(st)
            return
        parallel = it.name == 'parallel'
        if not parallel and it.name != 'range':
            raise SgError('E003', it.line, 'for 需要 range、parallel 或 parallel2d')
        if parallel:
            self.arity(it, 1, 2)
            start, stop = None, it.args[0]
            step = it.args[1] if len(it.args) == 2 else None
        else:
            self.arity(it, 1, 2, 3)
            start = it.args[0] if len(it.args) > 1 else sg.Num(it.line, 0, False)
            stop = it.args[1] if len(it.args) > 1 else it.args[0]
            step = it.args[2] if len(it.args) == 3 else sg.Num(it.line, 1, False)
        uneven = not uniform(it, self.varying)
        if parallel and uneven:
            raise SgError('E005', it.line, 'parallel 的范围和步长需要在所有线程间一致')
        self.check_name(st.name, st.line)
        end = self.new_label('end')
        with self.scope(divergent=parallel or uneven):
            if parallel:
                idx = self.alloc()
                self.thread_id(idx)
            else:
                idx = self.loop_value(start)
            limit = self.loop_value(stop) if step is not None else self.typed(stop, 'int')
            stride = None
            if step is not None:
                step_value = self.constant(step)
                if step_value is not None and step_value <= 0:
                    raise SgError('E005', it.line, '步长必须大于 0')
                stride = self.loop_value(step)
                if step_value is None:
                    self.emit(f'setp.gt p1, {stride}, r0')
                    self.branch(end, end)
            with self.counted_loop(idx, limit, stride, end):
                self.vars[st.name] = Value(idx, 'int', readonly=True)
                self.statements(st.body)

    def statements(self, stmts):
        for st in stmts:
            self.line = st.line
            if self.comments:
                file = '' if self.path == self.program.path else Path(self.path).name + ':'
                source = self.program.sources[self.path][st.line - 1].strip()
                self.out.append(f"; {file}{st.line} | {source}")
            if isinstance(st, sg.Assign):
                self.assign(st)
            elif isinstance(st, sg.VarDecl):
                self.declare_local(st)
            elif isinstance(st, sg.Return):
                if self.return_value is None:
                    raise SgError('E017', st.line, '只有声明返回类型的 fn 才能 return')
                with self.temps():
                    result = self.return_value
                    if self.expr_width(st.value) != len(result.regs):
                        raise SgError('E004', st.line, f"返回值需要 {result.ty}")
                    self.copy(result, self.expr(st.value, dest=result.reg))
            elif isinstance(st, sg.CallStmt):
                with self.temps():
                    self.effect(st.call)
            elif isinstance(st, sg.If):
                end = self.new_label('end')
                other = self.new_label('else') if st.else_body else end
                self.condition(st.cond)
                self.branch(other, end)
                divergent = not uniform(st.cond, self.varying)
                with self.scope(divergent):
                    self.statements(st.then_body)
                if st.else_body:
                    self.emit(f'j {end}')
                    self.label(other)
                    with self.scope(divergent):
                        self.statements(st.else_body)
                self.label(end)
            elif isinstance(st, sg.While):
                if not uniform(st.cond, self.varying):
                    raise SgError('E005', st.line, 'while 条件依赖线程编号或内存读取')
                loop, end = self.new_label('loop'), self.new_label('end')
                self.label(loop)
                self.condition(st.cond)
                self.branch(end, end)
                with self.scope():
                    self.statements(st.body)
                self.emit(f'j {loop}')
                self.label(end)
            elif isinstance(st, sg.For):
                self.for_loop(st)
            elif isinstance(st, sg.AssStmt):
                ins = assembly.assemble(st.text)
                if not ins.instrs or ins.errors:
                    raise SgError('E014', st.line, ' '.join(ins.errors) or '请给出一条指令')
                if any(i.mnemonic in assembly.MUST_P0 for i in ins.instrs):
                    if self.divergent:
                        raise SgError('E006', st.line, "发散路径中不能插入屏障或退出")
                    self.has_barrier |= any(i.mnemonic.startswith('bar.') for i in ins.instrs)
                self.emit(st.text)
            else:
                self.legacy_control(st)

    def uses_predicate(self, node):
        if isinstance(node, sg.Call):
            return node.name == 'normalize' or node.name in self.program.functions
        if isinstance(node, sg.Bin):
            return node.op not in INT_OP
        return isinstance(node, sg.Un) and node.op == '!'

    def legacy_control(self, st):
        """保留旧式 when、goto 与标签。新内核的控制流只由结构化语句生成。"""
        if isinstance(st, sg.LabelStmt):
            if st.name.startswith('__') or st.name in self.labels:
                raise SgError('E008', st.line, f"标签 {st.name} 已声明或是保留名称")
            self.labels[st.name] = st.line
            self.label(st.name)
            self.divergent = False
        elif isinstance(st, sg.Goto):
            self.references.append(st)
            if st.cond is None:
                self.emit(f'j {st.label}')
                return
            join = st.label
            if st.label in self.labels:
                join = next((s.name for s in self.kernel.body
                             if isinstance(s, sg.LabelStmt) and s.line > st.line), st.label)
            self.condition(st.cond)
            self.branch(st.label, join, True)
            self.divergent |= not st.uniform and not uniform(st.cond, self.varying)
        elif isinstance(st, sg.WhenStmt):
            self.condition(st.cond)
            with self.scope(divergent=not uniform(st.cond, self.varying)):
                # 布尔表达式、normalize 和内联函数可能重写 p1，需要显式分支。
                simple = (isinstance(st.body, sg.Assign) or
                          isinstance(st.body, sg.CallStmt) and st.body.call.name in ('stx', 'sts'))
                if simple and not any(self.uses_predicate(n) for n in sg_module.walk(st.body)):
                    self.pred = '@p1 '
                    self.statements([st.body])
                    self.pred = ''
                else:
                    end = self.new_label('end')
                    self.branch(end, end)
                    self.statements([st.body])
                    self.label(end)

    def generate(self):
        if self.comments:
            self.out.append(f"; kernel {self.kernel.name}")
        self.declare()
        self.statements(self.kernel.body)
        if not self.out or self.out[-1].strip() != 'exit':
            self.emit('exit')
        for st in self.references:
            if st.label not in self.labels:
                raise SgError('E007', st.line, f"未定义标签 {st.label}")
        if self.cross_warp and not self.has_barrier:
            a = self.cross_warp[0]
            raise SgError('E013', a.line, f"共享数组 {a.name} 需要 barrier() 或 sm_barrier()")
        return '\n'.join(self.out) + '\n'


def checked_assembly(text):
    asm = assembly.assemble(text)
    if asm.errors:
        raise SgError(None, 0, '汇编器报错\n' + '\n'.join(asm.errors))
    size = HW['IMG_HDR_BYTES'] + WORD * len(asm.instrs)
    if size > HW['INSTR_SRAM_SIZE']:
        raise SgError('E015', 0, f"镜像需要 {size} B，每个 bank 只有 {HW['INSTR_SRAM_SIZE']} B")
    return asm


def compile_kernel(src, global_base=None, comments=True, path='<input>'):
    if global_base is None:
        global_base = HW['DDR_BASE']
    if global_base % WORD or not 0 <= global_base < 1 << 32:
        raise SgError('E010', 1, "全局基址必须为 4 字节对齐的 32 位地址")
    constants = {k: HW[k] for k in HW_CONSTANTS}
    constants['SM_THREADS'] = HW['WARP_SIZE'] * HW['WARPS_PER_SM']
    program = sg_module.Program(src, path, constants, BUILTINS, VARYING | {'tid', 'wid'})
    gen = Generator(program, global_base, comments)
    text = gen.generate()
    asm = checked_assembly(text)
    signature = tuple(d.vtype + ('[]' if d.is_array else '') for d in program.kernel.decls
                      if isinstance(d, sg.ParamDecl))
    info = dict(kernel=program.kernel.name, dependencies=program.dependencies,
                signature=signature if not program.kernel.legacy else None,
                instrs=len(asm.instrs), hist=Counter(i.mnemonic for i in asm.instrs),
                regs=gen.peak, preds=int(gen.pred_used), shared=gen.shared, params=gen.params,
                global_used=gen.global_base - global_base, labels=len(gen.labels))
    return text, info, asm


def compile_source(src, path='<input>', global_base=None, comments=True):
    """供其他 Python 工具使用，返回汇编文本和统计信息。"""
    text, info, _ = compile_kernel(src, global_base, comments, path)
    return text, info


def build_image(asm_text):
    asm = checked_assembly(asm_text)
    return asm.image(), asm.flags()


def write_depfile(path, outputs, dependencies):
    """记录传递导入。空规则让删除或改名后的模块交给 SG 报错。"""
    def escape(p):
        return str(p).replace('$', '$$').replace('#', r'\#').replace(' ', r'\ ')

    targets = ' '.join(escape(p) for p in outputs if p)
    deps = [escape(p) for p in dependencies]
    rules = [f"{targets}: {' '.join(deps)}"] + [f"{dep}:" for dep in deps]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('\n'.join(rules) + '\n', encoding='utf-8')


def main():
    ap = argparse.ArgumentParser(description='SimpleGPU SG 编译器，示例见 sw/sg/')
    ap.add_argument('inputs', nargs='+', type=Path, help='.sg 源文件')
    ap.add_argument('-o', '--output', type=Path, help='输出汇编文件')
    ap.add_argument('--image', type=Path, help='输出 SGK1 镜像')
    ap.add_argument('--depfile', type=Path, help='为单个入口的输出生成 Make 依赖文件')
    ap.add_argument('--asm-dir', type=Path, help='批量写入 DIR/<文件名>.S')
    ap.add_argument('--image-dir', type=Path, help='批量写入 DIR/<文件名>.bin')
    ap.add_argument('--global-base', type=lambda s: int(s, 0), default=HW['DDR_BASE'],
                    help='global 数组的分配基址，默认为 DDR_BASE')
    ap.add_argument('--no-comments', action='store_true', help='省略汇编中的源码注释')
    ap.add_argument('--disasm', action='store_true', help='编译后打印反汇编')
    ap.add_argument('--stats', action='store_true', help='打印参数偏移、资源用量和指令统计')
    ap.add_argument('-q', '--quiet', action='store_true', help='省略编译摘要')
    a = ap.parse_args()
    if a.depfile and (len(a.inputs) != 1 or not (a.output or a.image or a.asm_dir or a.image_dir)):
        ap.error('--depfile 需要单个入口文件及至少一种文件输出')
    if len(a.inputs) > 1 and (a.output or a.image):
        ap.error('批量编译请用 --asm-dir 或 --image-dir')
    if (a.output and a.asm_dir) or (a.image and a.image_dir):
        ap.error('同一种输出只能指定一个文件或目录')

    rc = 0
    for path in a.inputs:
        try:
            src = path.read_text(encoding='utf-8')
            text, info, asm = compile_kernel(src, a.global_base, not a.no_comments, path)
            output = a.asm_dir / (path.stem + '.S') if a.asm_dir else a.output
            image = a.image_dir / (path.stem + '.bin') if a.image_dir else a.image
            if output:
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text(text, encoding='utf-8')
            elif not image:
                sys.stdout.write(text)
            if image:
                image.parent.mkdir(parents=True, exist_ok=True)
                image.write_bytes(asm.image())
            if a.depfile:
                write_depfile(a.depfile, [output, image], [path] + info['dependencies'])
            if not a.quiet or a.stats:
                print(f"[sg] {info['kernel']} 汇编后共 {info['instrs']} 条指令，"
                      f"寄存器 {info['regs']}/{HW['NUM_GPR']-1}，谓词 {info['preds']}/{HW['NUM_PRED']-1}，"
                      f"共享 {info['shared']} B，全局 {info['global_used']} B，flags={asm.flags():#x}",
                      file=sys.stderr)
            if a.stats:
                for name, offset in info['params'].items():
                    print(f"  参数 +{offset:3d} B  {name}", file=sys.stderr)
                for name, count in info['hist'].most_common():
                    print(f"  {name:<16} {count}", file=sys.stderr)
            if a.disasm:
                sys.stderr.write(assembly.disasm_report(asm, asm.flags()))
        except SgError as e:
            print(e.format(str(path)), file=sys.stderr)
            if e.path and e.path != str(path):
                src = Path(e.path).read_text(encoding='utf-8')
            if 0 < e.line <= len(src.splitlines()):
                print('    ' + src.splitlines()[e.line-1].strip(), file=sys.stderr)
            rc = 1
        except (OSError, UnicodeError) as e:
            print(f"{path}: {e}", file=sys.stderr)
            rc = 1
    return rc


if __name__ == '__main__':
    sys.exit(main())
