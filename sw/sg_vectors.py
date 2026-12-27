"""SG 向量和矩阵运算。每个分量属于同一线程，生成现有的标量指令。"""
if __package__:
    from . import sg_parser as sg
    from .sg_types import Value
else:
    import sg_parser as sg
    from sg_types import Value

SgError = sg.SgError
VECTOR_OPS = {'dot', 'length', 'distance', 'normalize', 'reflect', 'mix'}


def construct(gen, e, rd):
    n = int(e.name[3])
    parts = []
    for arg in e.args:
        value = gen.expr(arg)
        if sg.element(value.ty) not in ('float', 'int'):
            raise SgError('E004', arg.line, f"{e.name} 需要数值标量或向量")
        parts.extend(value.component(i) for i in range(len(value.regs)))
    if len(parts) == 1:
        parts *= n
    if len(parts) != n:
        raise SgError('E003', e.line, f"{e.name} 需要 1 或 {n} 个分量，得到 {len(parts)}")
    scalar = sg.element(e.name) if '<' in e.name else parts[0].ty
    if scalar not in ('float', 'int') or any(p.ty != scalar for p in parts):
        raise SgError('E004', e.line, f"{e.name} 的分量需要同一数值类型，请显式转换")
    for dst, src in zip(rd, parts):
        gen.copy(Value(dst, scalar), src)
    return Value(rd, sg.vector_type(n, scalar))


def vector_call(gen, e, rd):
    name = e.name
    count = {'mix': 3, 'length': 1, 'normalize': 1}.get(name, 2)
    gen.arity(e, count)
    args = [gen.expr(a) for a in e.args]
    a = args[0]
    b = args[1] if count > 1 else a
    if a.ty != b.ty or sg.element(a.ty) != 'float':
        raise SgError('E004', e.line, f"{name} 需要同类型的浮点参数")
    if name == 'mix':
        t = args[2]
        if t.ty not in (a.ty, 'float'):
            raise SgError('E004', e.line, "mix 权重需要 f32 或与输入相同的类型")
        result = Value(rd, a.ty)
        tmp = gen.alloc()
        for i, (x, y, out) in enumerate(zip(a.regs, b.regs, result.regs)):
            gen.emit(f'fsub {tmp}, {y}, {x}')
            gen.emit(f'fmul {tmp}, {tmp}, {t.component(i).reg}')
            gen.emit(f'fadd {out}, {x}, {tmp}')
        return result

    if len(a.regs) == 1:
        raise SgError('E004', e.line, f"{name} 需要向量")

    # 点积、长度、反射共用一段标量乘加，分别舍入。累加器不能覆盖输入分量。
    acc, tmp = gen.alloc(), gen.alloc()
    for i, (x, y) in enumerate(zip(a.regs, b.regs)):
        if name == 'distance':
            gen.emit(f'fsub {tmp}, {x}, {y}')
            x = y = tmp
        gen.emit(f'fmul {acc if i == 0 else tmp}, {x}, {y}')
        if i:
            gen.emit(f'fadd {acc}, {acc}, {tmp}')
    if name == 'dot':
        gen.emit(f'mov {rd}, {acc}')
        return Value(rd, 'float')
    if name in ('length', 'distance'):
        gen.emit(f'fsqrt {rd}, {acc}')
        return Value(rd, 'float')
    if name == 'normalize':
        gen.emit(f'fsqrt {acc}, {acc}')
        # 零向量保持零，避免 0/0。
        one = gen.load_int(0x3f800000)
        gen.pred_used = True
        gen.emit(f'setp.feq p1, {acc}, r0')
        gen.emit(f'@p1 mov {acc}, {one}')
        for dst, x in zip(rd, a.regs):
            gen.emit(f'fdiv {dst}, {x}, {acc}')
    else:  # reflect(I, N) = I - 2 * dot(I, N) * N
        gen.emit(f'fadd {acc}, {acc}, {acc}')
        for dst, x, y in zip(rd, a.regs, b.regs):
            gen.emit(f'fmul {tmp}, {acc}, {y}')
            gen.emit(f'fsub {dst}, {x}, {tmp}')
    return Value(rd, a.ty)


def construct_matrix(gen, e, rd):
    n = sg.matrix_size(e.name)
    result = Value(rd, f'mat{n}<float>')
    gen.arity(e, 1, n, n * n)
    if len(e.args) == 1:
        diagonal = gen.typed(e.args[0], 'float')
        for i, dst in enumerate(rd):
            src = diagonal if i % (n + 1) == 0 else 'r0'
            gen.emit(f'mov {dst}, {src}')
    else:
        # 每一行写入结果后立即回收临时值，mat4 的 16 个分量无需再存一遍。
        size = n if len(e.args) == n else 1
        ty = sg.vector_type(size, 'float')
        for i, arg in enumerate(e.args):
            with gen.temps():
                dst = result.select(range(i * size, (i + 1) * size), ty)
                gen.copy(dst, gen.expr(arg))
    return result


def transpose(value, line):
    n = sg.matrix_size(value.ty)
    if not n:
        raise SgError('E004', line, 'transpose 需要浮点矩阵')
    return value.select((j * n + i for i in range(n) for j in range(n)), value.ty)


def matrix_result(e, lhs, rhs):
    """两个操作数中至少有一个矩阵。乘法按行、列做内积。"""
    n = sg.matrix_size(lhs) or sg.matrix_size(rhs)
    vec = sg.vector_type(n, 'float')
    mat = f'mat{n}<float>'
    if lhs == rhs and e.op in ('+', '-', '*'):
        return mat
    if e.op == '*' and {lhs, rhs} == {mat, vec}:
        return vec
    if (lhs == mat and rhs == 'float' and e.op in ('*', '/')) or (
            lhs == 'float' and rhs == mat and e.op == '*'):
        return mat
    raise SgError('E004', e.line, f"矩阵运算维度或类型不匹配，{lhs} {e.op} {rhs}")


def matrix_binary(gen, e, rd, left, right):
    ty = matrix_result(e, left.ty, right.ty)
    result = Value(rd, ty)
    if e.op != '*' or 'float' in (left.ty, right.ty):
        for i, dst in enumerate(rd):
            gen.binary_part(e, dst, Value(left.component(i).reg, 'float'),
                            Value(right.component(i).reg, 'float'))
        return result

    n = sg.matrix_size(left.ty) or sg.matrix_size(right.ty)
    rows = n if sg.matrix_size(left.ty) else 1
    cols = n if sg.matrix_size(right.ty) else 1
    tmp = gen.alloc()
    for i in range(rows):
        for j in range(cols):
            dst = rd[i * cols + j]
            for k in range(n):
                x, y = left.regs[i * n + k], right.regs[k * cols + j]
                gen.emit(f'fmul {tmp if k else dst}, {x}, {y}')
                if k:
                    gen.emit(f'fadd {dst}, {dst}, {tmp}')
    return result
