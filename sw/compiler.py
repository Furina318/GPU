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
    from . import assembly, sg_parser as sg
else:
    import assembly
    import sg_parser as sg

SgError = sg.SgError
HW = assembly.HW
WORD = 4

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
ALIASES = {'tid': 'lane_id', 'wid': 'warp_id', 'i2f': 'float', 'f2i': 'int', 'bar': 'barrier'}
VARYING = {'thread_id', 'lane_id', 'warp_id', 'ldx', 'lds', 'warp_sum', 'warp_max'} | set(SHUFFLES)


def signed(n):
    return assembly.sext(n & 0xffffffff, 32)


def uniform(e, varying):
    """常量、参数和仅由它们计算的值对所有线程一致。"""
    if isinstance(e, sg.Var):
        return e.index is None and e.name not in varying
    if isinstance(e, sg.Call):
        return (ALIASES.get(e.name, e.name) not in VARYING
                and all(uniform(arg, varying) for arg in e.args))
    if isinstance(e, sg.Bin):
        return uniform(e.lhs, varying) and uniform(e.rhs, varying)
    if isinstance(e, sg.Un):
        return uniform(e.operand, varying)
    return True


def varying_names(body):
    """保守检查循环回边和条件赋值，防止第二轮才发散的屏障。"""
    varying = set()

    def visit(stmts, divergent=False):
        for st in stmts:
            if isinstance(st, sg.Assign):
                if divergent or not uniform(st.value, varying):
                    varying.add(st.target.name)
            elif isinstance(st, sg.If):
                branch = divergent or not uniform(st.cond, varying)
                visit(st.then_body, branch)
                visit(st.else_body, branch)
            elif isinstance(st, sg.WhenStmt):
                visit([st.body], divergent or not uniform(st.cond, varying))
            elif isinstance(st, sg.While):
                visit(st.body, divergent or not uniform(st.cond, varying))
            elif isinstance(st, sg.For):
                uneven = st.iterator.name == 'parallel' or not uniform(st.iterator, varying)
                if uneven:
                    varying.add(st.name)
                visit(st.body, divergent or uneven)

    while True:
        count = len(varying)
        visit(body)
        if len(varying) == count:
            return varying


@dataclass
class Value:
    reg: str
    ty: str
    readonly: bool = False


@dataclass
class Array:
    ty: str
    space: str                 # g 或 s
    base: int = 0              # 固定地址或共享区字节偏移
    pointer: Optional[str] = None  # 由参数传入的基址寄存器
    length: Optional[int] = None
    per_warp: bool = False


class Generator:
    def __init__(self, kernel, constants, global_base, source, comments):
        self.kernel = kernel
        self.lines = source.splitlines()
        self.comments = comments
        self.out = []
        self.line = 1
        self.seq = 0
        self.labels = {}
        self.references = []
        self.varying = varying_names(kernel.body)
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
        self.constants = {k: HW[k] for k in ('WARP_SIZE', 'WARPS_PER_SM', 'NUM_SM',
                                            'CONST_BASE', 'FB_BASE', 'DDR_BASE')}
        self.constants['SM_THREADS'] = HW['WARP_SIZE'] * HW['WARPS_PER_SM']
        for name, val in constants.items():
            self.check_name(name, 1)
            self.constants[name] = val

    def emit(self, text, comment=''):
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
        if name in self.vars or name in self.constants or name.startswith('__'):
            raise SgError('E008', line, f"{name} 已声明或是保留名称")

    def constant(self, e):
        """仅折叠纯整数运算。除法、余数交给 GPU，保留其舍入及除零语义。"""
        if isinstance(e, sg.Num) and not e.is_float:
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

    def declare(self):
        for d in self.kernel.decls:
            self.line = d.line
            if isinstance(d, sg.VarDecl):
                for n in d.names:
                    self.check_name(n, d.line)
                    self.vars[n] = Value(self.alloc(), d.vtype)
            elif isinstance(d, sg.ArrayDecl):
                self.check_name(d.name, d.line)
                length = self.constant(d.length)
                if length is None or length < 1:
                    raise SgError('E010', d.line, "数组长度必须是正整数常量")
                if d.space == 'shared':
                    private = d.scope == 'per_warp'
                    a = Array(d.vtype, 's', self.shared, length=length, per_warp=private)
                    self.shared += length * WORD * (HW['WARPS_PER_SM'] if private else 1)
                    if self.shared > HW['SHARED_MEM_SIZE']:
                        raise SgError('E011', d.line, f"需要 {self.shared} B，每个 SM 只有 "
                                      f"{HW['SHARED_MEM_SIZE']} B")
                    if not private:
                        self.cross_warp.append(d)
                else:
                    a = Array(d.vtype, 'g', self.global_base, length=length)
                    self.global_base += length * WORD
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
            if self.kernel.legacy and d.name in self.vars:
                old = self.vars[d.name]
                if not isinstance(old, Value) or old.ty != d.vtype:
                    raise SgError('E004', d.line, f"参数 {d.name} 与原声明不一致")
                reg = old.reg
            else:
                self.check_name(d.name, d.line)
                reg = self.alloc()
                self.vars[d.name] = (Array(d.vtype, 'g', pointer=reg) if d.is_array
                                     else Value(reg, d.vtype))
            base, off = self.parameter_address(d.base, d.offset)
            self.params[d.name] = off
            loads.append((d, reg, base + off, off))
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
            size = self.load_int(a.length * WORD)
            self.emit(f'imad {slot}, {slot}, {size}, {base}', f'{target.name} 的 warp 分区')
            base = slot
        self.emit(f'slli {addr}, {i}, 2', '字下标转为字节偏移')
        if base != 'r0':
            self.emit(f'add {addr}, {base}, {addr}', f'{target.name} 的元素地址')
        return addr

    def typed(self, e, ty):
        v = self.expr(e, want=ty)
        if v.ty != ty:
            raise SgError('E004', e.line, f"需要 {ty}，得到 {v.ty}")
        return v.reg

    def expr(self, e, dest=None, want=None):
        """want 仅解释旧语法的无类型读。数组始终使用声明中的元素类型。"""
        if isinstance(e, sg.Var) and e.name not in self.constants:
            var = self.vars.get(e.name)
            if var is None:
                raise SgError('E009', e.line, f"请先给 {e.name} 赋值或声明为参数")
            if isinstance(var, Value):
                if e.index is not None:
                    raise SgError('E004', e.line, f"{e.name} 是标量，不能加下标")
                return var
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

        rd = dest or self.alloc()
        with self.temps():
            if isinstance(e, sg.Var):
                a = self.vars.get(e.name)
                if not isinstance(a, Array):
                    raise SgError('E004', e.line, f"{e.name} 不是数组")
                if self.kernel.legacy and e.index is None:
                    addr = self.address(a, sg.Var(e.line, e.name, sg.Num(e.line, 0, False)))
                    self.emit(f'mov {rd}, {addr}')
                    return Value(rd, 'int')
                addr = self.address(a, e)
                self.emit(f'{self.pred}ld.{a.space} {rd}, 0({addr})', e.name)
                return Value(rd, a.ty)
            if isinstance(e, sg.Sym):
                base, off = self.parameter_address(e.name, e.off)
                addr = self.load_int(base + off)
                self.emit(f'{self.pred}ld.g {rd}, 0({addr})')
                return Value(rd, want or 'int')
            if isinstance(e, sg.Bin) and e.op in INT_OP:
                return self.binary(e, rd)
            if isinstance(e, sg.Un) and e.op in ('~', '-'):
                x = self.expr(e.operand, want=want)
                if e.op == '~':
                    if x.ty != 'int':
                        raise SgError('E004', e.line, '~ 只支持 int')
                    self.emit(f'not {rd}, {x.reg}')
                elif x.ty == 'int':
                    self.emit(f'neg {rd}, {x.reg}')
                else:
                    mask = self.load_int(0x80000000)
                    self.emit(f'xor {rd}, {x.reg}, {mask}', '翻转 FP32 符号位')
                return Value(rd, x.ty)
            if isinstance(e, sg.Call):
                return self.call(e, rd, want)
        raise SgError('E004', e.line, '比较和逻辑运算只能用在条件中')

    def promote(self, left, right):
        if left.ty == right.ty:
            return left, right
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
        left, right = self.promote(left, self.expr(e.rhs))
        ops = FP_OP if left.ty == 'float' else INT_OP
        if e.op == '%' and left.ty == 'float':
            raise SgError('E012', e.line, '% 只支持 int')
        if e.op not in ops:
            raise SgError('E004', e.line, f"{e.op} 只支持 int")
        self.emit(f'{ops[e.op]} {rd}, {left.reg}, {right.reg}')
        return Value(rd, left.ty)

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
            lane = self.typed(e.args[1], 'int')
            self.emit(f'{self.pred}{SHUFFLES[name]} {rd}, {x.reg}, {lane}')
            return Value(rd, x.ty)
        if name not in FUNCTIONS:
            raise SgError('E003', e.line, f"表达式中不能调用 {e.name}()")
        op, result, types = FUNCTIONS[name]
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
                kind = 'f' if a.ty == 'float' else ''
                self.emit(f'setp.{kind}{COMPARE[e.op]} p1, {a.reg}, {b.reg}')
        else:
            raise SgError('E004', e.line, '条件需要比较式，如 i < n')

    def branch(self, target, join, sense=False):
        self.pred_used = True
        prefix = '@p1' if sense else '@!p1'
        self.emit(f'{prefix} br.simt {target}, {join}', '汇编器在分支前插入 ipdom')

    def assign(self, st):
        t = st.target
        var = self.vars.get(t.name)
        if isinstance(var, Array):
            with self.temps():
                addr = self.address(var, t)
                src = self.typed(st.value, var.ty)
                self.emit(f'{self.pred}st.{var.space} 0({addr}), {src}', t.name)
            return
        if t.index is not None:
            raise SgError('E004' if var else 'E009', t.line, f"{t.name} 没有声明为数组")
        if var is None:
            self.check_name(t.name, t.line)
            if self.kernel.legacy:
                raise SgError('E009', t.line, f"未声明变量 {t.name}")
        elif var.readonly:
            raise SgError('E004', t.line, f"循环变量 {t.name} 不能赋值")
        rd = var.reg if var else self.alloc()
        with self.temps():
            src = self.expr(st.value, dest=None if self.pred else rd,
                            want=var.ty if var else None)
            if var and src.ty != var.ty:
                raise SgError('E004', t.line, f"{t.name} 是 {var.ty}，右侧是 {src.ty}，"
                              f"请用 {var.ty}(...) 显式转换")
            if rd != src.reg:
                self.emit(f'{self.pred}mov {rd}, {src.reg}', t.name)
            if var is None:
                self.vars[t.name] = Value(rd, src.ty)

    def effect(self, call):
        name = ALIASES.get(call.name, call.name)
        if name in ('stx', 'sts'):
            self.arity(call, 2)
            addr = self.typed(call.args[0], 'int')
            val = self.expr(call.args[1])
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
        value = self.expr(e, dest=rd)
        if value.ty != 'int':
            raise SgError('E004', e.line, '循环范围必须是整数')
        if value.reg != rd:
            self.emit(f'mov {rd}, {value.reg}')
        return rd

    def for_loop(self, st):
        it = st.iterator
        parallel = it.name == 'parallel'
        if not parallel and it.name != 'range':
            raise SgError('E003', it.line, 'for 需要 range(...) 或 parallel(...)')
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
            if step is not None:
                step_value = self.constant(step)
                if step_value is not None and step_value <= 0:
                    raise SgError('E005', it.line, '步长必须大于 0')
                stride = self.loop_value(step)
                if step_value is None:
                    self.emit(f'setp.gt p1, {stride}, r0')
                    self.branch(end, end)
            self.emit(f'setp.lt p1, {idx}, {limit}')
            self.branch(end, end)
            if step is not None:
                loop = self.new_label('loop')
                self.label(loop)
            self.vars[st.name] = Value(idx, 'int', readonly=True)
            with self.scope():
                self.statements(st.body)
            if step is not None:
                # 比较剩余距离，避免最后一次 idx + stride 有符号溢出导致死循环。
                remaining = self.alloc()
                self.emit(f'sub {remaining}, {limit}, {idx}')
                self.emit(f'setp.ltu p1, {stride}, {remaining}')
                self.emit(f'add {idx}, {idx}, {stride}')
                self.branch(loop, end, True)
        self.label(end)

    def statements(self, stmts):
        for st in stmts:
            self.line = st.line
            if self.comments:
                self.out.append(f"; {st.line} | {self.lines[st.line - 1].strip()}")
            if isinstance(st, sg.Assign):
                self.assign(st)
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
                if (isinstance(st.body, sg.Assign) or
                        isinstance(st.body, sg.CallStmt) and st.body.call.name in ('stx', 'sts')):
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


def compile_kernel(src, global_base=None, comments=True):
    if global_base is None:
        global_base = HW['DDR_BASE']
    if global_base % WORD or not 0 <= global_base < 1 << 32:
        raise SgError('E010', 1, "全局基址必须为 4 字节对齐的 32 位地址")
    constants, kernel = sg.Parser(sg.tokenize(src)).parse()
    gen = Generator(kernel, constants, global_base, src, comments)
    text = gen.generate()
    asm = checked_assembly(text)
    info = dict(kernel=kernel.name, instrs=len(asm.instrs), hist=Counter(i.mnemonic for i in asm.instrs),
                regs=gen.peak, preds=int(gen.pred_used), shared=gen.shared, params=gen.params,
                global_used=gen.global_base - global_base, labels=len(gen.labels))
    return text, info, asm


def compile_source(src, path='<input>', global_base=None, comments=True):
    """供其他 Python 工具使用，返回汇编文本和统计信息。"""
    text, info, _ = compile_kernel(src, global_base, comments)
    return text, info


def build_image(asm_text):
    asm = checked_assembly(asm_text)
    return asm.image(), asm.flags()


def main():
    ap = argparse.ArgumentParser(description='SimpleGPU SG 编译器，示例见 sw/sg/')
    ap.add_argument('inputs', nargs='+', type=Path, help='.sg 源文件')
    ap.add_argument('-o', '--output', type=Path, help='输出汇编文件')
    ap.add_argument('--image', type=Path, help='输出 SGK1 镜像')
    ap.add_argument('--asm-dir', type=Path, help='批量写入 DIR/<文件名>.S')
    ap.add_argument('--image-dir', type=Path, help='批量写入 DIR/<文件名>.bin')
    ap.add_argument('--global-base', type=lambda s: int(s, 0), default=HW['DDR_BASE'],
                    help='global 数组的分配基址，默认为 DDR_BASE')
    ap.add_argument('--no-comments', action='store_true', help='省略汇编中的源码注释')
    ap.add_argument('--disasm', action='store_true', help='编译后打印反汇编')
    ap.add_argument('--stats', action='store_true', help='打印参数偏移、资源用量和指令统计')
    ap.add_argument('-q', '--quiet', action='store_true', help='省略编译摘要')
    a = ap.parse_args()
    if len(a.inputs) > 1 and (a.output or a.image):
        ap.error('批量编译请用 --asm-dir 或 --image-dir')
    if (a.output and a.asm_dir) or (a.image and a.image_dir):
        ap.error('同一种输出只能指定一个文件或目录')

    rc = 0
    for path in a.inputs:
        try:
            src = path.read_text(encoding='utf-8')
            text, info, asm = compile_kernel(src, a.global_base, not a.no_comments)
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
            if 0 < e.line <= len(src.splitlines()):
                print('    ' + src.splitlines()[e.line-1].strip(), file=sys.stderr)
            rc = 1
        except (OSError, UnicodeError) as e:
            print(f"{path}: {e}", file=sys.stderr)
            rc = 1
    return rc


if __name__ == '__main__':
    sys.exit(main())
