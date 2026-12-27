"""SG 的值布局。寄存器、主机参数和各地址空间都按同一顺序排列 32 位字。"""
from dataclasses import dataclass
from typing import Tuple, Union

if __package__:
    from . import sg_parser as sg
else:
    import sg_parser as sg


@dataclass
class Value:
    reg: Union[str, Tuple[str, ...]]
    ty: str
    readonly: bool = False

    @property
    def regs(self):
        return self.reg if isinstance(self.reg, tuple) else (self.reg,)

    def component(self, i):
        return Value(self.reg[i], sg.element(self.ty)) if isinstance(self.reg, tuple) else self

    def select(self, slots, ty):
        regs = tuple(self.regs[i] for i in slots)
        return Value(regs[0] if len(regs) == 1 else regs, ty, self.readonly)


def swizzle(ty, member, writing):
    fields = member.fields
    alphabet = 'xyzw' if fields[0] in 'xyzw' else 'rgba'
    n = int(ty[3])
    if len(fields) > 4 or any(c not in alphabet[:n] for c in fields):
        raise sg.SgError('E004', member.line, f"{ty} 没有分量 .{fields}")
    if writing and len(set(fields)) != len(fields):
        raise sg.SgError('E004', member.line, f"写入分量 .{fields} 不能重复")
    return tuple(alphabet.index(c) for c in fields), sg.vector_type(len(fields), sg.element(ty))


class Layout:
    def __init__(self, structs):
        self.structs = structs
        self.widths = {ty: 1 for ty in sg.SCALARS.values()}
        self.fields = {}
        for name in structs:
            self.resolve(name, structs[name].name.line)

    def resolve(self, ty, line):
        if ty in self.widths:
            return self.widths[ty]
        if sg.is_vector(ty):
            return int(ty[3])
        if sg.matrix_size(ty):
            return sg.matrix_size(ty) ** 2
        if ty not in self.structs:
            raise sg.SgError('E004', line, f"未知类型 {ty!r}")
        if ty in self.fields:
            raise sg.SgError('E004', line, f"结构体 {ty} 不能递归包含自身")
        # 先登记正在展开的名字，以便发现跨文件的字段循环。
        fields = self.fields[ty] = {}
        offset = 0
        try:
            for field, subtype in self.structs[ty].fields:
                if field.text in fields:
                    raise sg.SgError('E008', field.line, f"{ty} 的字段 {field.text} 重复")
                width = self.resolve(subtype, field.line)
                fields[field.text] = (range(offset, offset + width), subtype)
                offset += width
                if offset >= 0x40000000:
                    raise sg.SgError('E010', field.line, f"{ty} 超出 32 位地址空间")
        except sg.SgError as err:
            err.path = err.path or self.structs[ty].path
            raise
        self.widths[ty] = offset
        return offset

    def width(self, ty):
        return self.resolve(ty, 0)

    def select(self, ty, path, writing=False):
        """返回最终字段在原始对象中对应的字下标，包含嵌套字段和分量重排。"""
        slots = range(self.width(ty))
        for member in path:
            name = member.fields
            n = sg.matrix_size(ty)
            if sg.is_vector(ty):
                indices, ty = swizzle(ty, member, writing)
            elif n and name in ('row0', 'row1', 'row2', 'row3') and int(name[-1]) < n:
                start = n * int(name[-1])
                indices, ty = range(start, start + n), sg.vector_type(n, 'float')
            elif name in self.fields.get(ty, {}):
                indices, ty = self.fields[ty][name]
            else:
                raise sg.SgError('E004', member.line, f"{ty} 没有字段 .{name}")
            if isinstance(indices, range):
                slots = slots[indices.start:indices.stop]
            else:
                slots = tuple(slots[i] for i in indices)
        return slots, ty
