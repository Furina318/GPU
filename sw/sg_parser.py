"""SG 词法、语法树和递归下降解析器。新旧写法共用表达式和语句节点。"""
import re
from dataclasses import dataclass
from typing import List, Optional


ERRORS = {
    'E001': '寄存器溢出', 'E002': '谓词溢出', 'E003': '未知函数或参数错误',
    'E004': '类型不匹配', 'E005': '循环范围不一致', 'E006': '发散路径里的同步或退出',
    'E007': '未定义标签', 'E008': '重复定义', 'E009': '未定义符号',
    'E010': '地址或下标无效', 'E011': '共享内存溢出', 'E012': '不支持浮点取余',
    'E013': '共享内存跨 warp 未同步', 'E014': '插入指令非法', 'E015': '镜像超出容量',
    'E016': '模块导入错误', 'E017': '函数定义错误',
}


class SgError(Exception):
    def __init__(self, code: Optional[str], line: int, msg: str):
        self.code, self.line, self.msg = code, line, msg
        self.path = None
        super().__init__(f"{code}: {msg}" if code else msg)

    def format(self, path: str) -> str:
        tag = f"{self.code} {ERRORS[self.code]}" if self.code else "语法错误"
        return f"{self.path or path}:{self.line}: {tag}: {self.msg}"


# 括号里的换行只用于排版。其余行保留缩进，交给 parse_block 检查。
SYMBOLS = ('-:', '->', '==', '!=', '<=', '>=', '&&', '||', '>>>', '<<', '>>',
           '+=', '-=', '*=', '/=', '=', '+', '-', '*', '/', '%', '&', '|', '^',
           '~', '<', '>', '(', ')', '[', ']', ',', ':', '@', '!', '.',
           '{', '}', '『', '』', ';')
BRACES = {'{': '}', '『': '』'}
SCALARS = {'int': 'int', 'float': 'float', 'i32': 'int', 'f32': 'float', 'bool': 'bool'}
VECTORS = ('vec2', 'vec3', 'vec4')
MATRICES = ('mat2', 'mat3', 'mat4')


def is_vector(ty):
    return ty.split('<')[0] in VECTORS


def matrix_size(ty):
    return int(ty[3]) if ty.split('<')[0] in MATRICES else 0


def element(ty):
    return ty[5:-1] if is_vector(ty) else ty


def vector_type(n, scalar):
    return f'vec{n}<{scalar}>' if n > 1 else scalar


NUM_RE = re.compile(r'0[xX][0-9a-fA-F]+|(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?[fF]?')
ID_RE = re.compile(r'[A-Za-z_]\w*')


@dataclass
class Token:
    kind: str
    text: str
    line: int
    indent: int
    value: object = None


def tokenize(src: str) -> List[Token]:
    tokens = []
    lines = src.splitlines()
    depth = 0
    for number, raw in enumerate(lines, 1):
        line = raw.expandtabs(4).rstrip()
        if not line:
            continue
        indent = i = len(line) - len(line.lstrip())
        while i < len(line):
            if line[i] == '#' or line.startswith('//', i):
                break
            if line[i].isspace():
                i += 1
                continue
            number_match = NUM_RE.match(line, i)
            name_match = ID_RE.match(line, i)
            value = None
            if line[i] == '"':
                end = line.find('"', i + 1)
                if end == -1:
                    raise SgError(None, number, '导入路径缺少右引号')
                kind, text = 'PATH', line[i:end+1]
            elif number_match:
                text = number_match[0]
                is_hex = text.lower().startswith('0x')
                is_float = not is_hex and any(c in text.lower() for c in '.fe')
                kind = 'FLOAT' if is_float else 'NUM'
                try:
                    value = float(text.rstrip('fF')) if is_float else int(text, 16 if is_hex else 10)
                except ValueError:
                    raise SgError('E004', number, "数字太长或格式错误")
            elif name_match:
                kind, text = 'ID', name_match[0]
                if text == 'ass' and i == indent:  # 保留含点号和谓词的原始指令
                    inst = re.split(r'#|//', line[name_match.end():], maxsplit=1)[0].strip()
                    tokens.append(Token('ASM', inst, number, indent))
                    break
                text_op = {'and': '&&', 'or': '||', 'not': 'not'}.get(text)
                if text_op:
                    tokens.append(Token('SYM', text_op, number, indent))
                    i = name_match.end()
                    continue
            else:
                kind = 'SYM'
                text = next((s for s in SYMBOLS if line.startswith(s, i)), None)
                if text is None:
                    raise SgError(None, number, f"无法识别的字符 {line[i]!r}")
                if text in ('(', '['):
                    depth += 1
                elif text in (')', ']'):
                    depth -= 1
                    if depth < 0:
                        raise SgError(None, number, f"多余的 {text}")
            tokens.append(Token(kind, text, number, indent, value))
            i += len(text)
        if not depth and tokens and tokens[-1].line == number:
            tokens.append(Token('NEWLINE', '', number, indent))
    if depth:
        raise SgError(None, len(lines), "缺少右括号")
    tokens.append(Token('EOF', '', len(lines) + 1, 0))
    return tokens


# ────────────────────────────── 语法树 ──────────────────────────────

@dataclass
class Expr:
    line: int


@dataclass
class Num(Expr):
    value: object
    is_float: bool


@dataclass
class Sym(Expr):            # @name / @name[off]
    name: str
    off: Optional[Expr] = None


@dataclass
class Var(Expr):
    name: str
    index: Optional[Expr] = None


@dataclass
class Member(Expr):
    base: Expr
    fields: str


def member_path(expr):
    """将 vertices[i].color.rgb 拆成数组元素和有序的两级字段。"""
    path = []
    while isinstance(expr, Member):
        path.append(expr)
        expr = expr.base
    return expr, path[::-1]


@dataclass
class Call(Expr):
    name: str
    args: List[Expr]


@dataclass
class Bin(Expr):
    op: str
    lhs: Expr
    rhs: Expr


@dataclass
class Un(Expr):
    op: str
    operand: Expr


@dataclass
class Stmt:
    line: int


@dataclass
class Assign(Stmt):
    target: Expr
    value: Expr
    declaration: Optional[str] = None  # '' 表示 var 自动推断


@dataclass
class Return(Stmt):
    value: Expr


@dataclass
class CallStmt(Stmt):
    call: Call


@dataclass
class Goto(Stmt):
    label: str
    cond: Optional[Expr] = None
    uniform: bool = False


@dataclass
class WhenStmt(Stmt):
    cond: Expr
    body: Stmt


@dataclass
class If(Stmt):
    cond: Expr
    then_body: List[Stmt]
    else_body: List[Stmt]


@dataclass
class While(Stmt):
    cond: Expr
    body: List[Stmt]


@dataclass
class LabelStmt(Stmt):
    name: str


@dataclass
class AssStmt(Stmt):
    text: str


@dataclass
class VarDecl(Stmt):
    names: List[str]
    vtype: str


@dataclass
class ParamDecl(Stmt):
    name: str
    vtype: str
    base: str
    offset: Expr
    is_array: bool = False


@dataclass
class ArrayDecl(Stmt):
    name: str
    vtype: str
    length: Expr
    scope: str          # per_warp | shared
    space: str          # shared | global


@dataclass
class For(Stmt):
    name: str
    iterator: Call
    body: List[Stmt]


@dataclass
class Kernel:
    name: str
    decls: List[Stmt]
    body: List[Stmt]
    legacy: bool


@dataclass
class Function:
    line: int
    name: str
    params: list
    result: Optional[str]
    body: List[Stmt]
    path: str = ''


@dataclass
class Struct:
    name: Token
    fields: list
    path: str = ''


@dataclass
class Module:
    imports: list
    constants: list
    structs: List[Struct]
    functions: List[Function]
    kernel: Optional[Kernel] = None


class Parser:
    def __init__(self, toks: List[Token]):
        self.toks = toks
        self.pos = 0
        self.legacy = False

    def peek(self, k=0) -> Token:
        return self.toks[min(self.pos + k, len(self.toks) - 1)]

    def next(self) -> Token:
        t = self.peek()
        self.pos += 1
        return t

    def at(self, text: str) -> bool:
        return self.peek().text == text

    def accept(self, text: str) -> bool:
        if not self.at(text):
            return False
        self.next()
        return True

    def expect(self, text: str) -> Token:
        t = self.next()
        if t.text != text:
            raise SgError(None, t.line, f"期望 {text!r}，实际 {t.text!r}")
        return t

    def expect_id(self) -> Token:
        t = self.next()
        if t.kind != 'ID':
            raise SgError(None, t.line, f"期望标识符，实际 {t.text!r}")
        return t

    def numeric_suffix(self, t):
        self.expect('<')
        scalar = self.expect_id()
        ty = SCALARS.get(scalar.text)
        if t.text in MATRICES and ty != 'float':
            raise SgError('E004', scalar.line, "矩阵分量需要 f32")
        if ty not in ('int', 'float'):
            raise SgError('E004', scalar.line, "向量分量需要 i32 或 f32")
        if self.at('>='):  # vec4<f32>=... 中的 > 属于类型
            self.peek().text = '='
        else:
            self.expect('>')
        return f'{t.text}<{ty}>'

    def parse_type(self) -> str:
        t = self.expect_id()
        if t.text in VECTORS + MATRICES:
            return self.numeric_suffix(t)
        # 自定义类型可以来自导入的文件，在模块合并之后解析。
        return SCALARS.get(t.text, t.text)

    def skip_lines(self):
        while self.peek().kind == 'NEWLINE' or self.at(';'):
            self.next()

    def newline(self):
        if self.peek().kind != 'NEWLINE' and not self.at(';') and self.peek().text not in BRACES.values():
            t = self.peek()
            raise SgError(None, t.line, f"期望换行或分号，实际 {t.text!r}")
        self.skip_lines()

    def parse(self) -> Module:
        module = Module([], [], [], [])
        while self.peek().kind != 'EOF':
            if self.at('kernel'):
                if module.kernel:
                    raise SgError(None, self.peek().line, "每个文件只允许一个 kernel")
                module.kernel = self.parse_kernel()
                self.legacy = False
                continue
            if self.at('fn'):
                module.functions.append(self.parse_function())
                continue
            if self.at('struct'):
                module.structs.append(self.parse_struct())
                continue
            key = self.expect_id()
            if key.text == 'import':
                if self.peek().kind == 'PATH':
                    path = self.next().text[1:-1]
                else:
                    path = self.expect_id().text
                    self.expect('.')
                    self.expect('sg')
                    path += '.sg'
                module.imports.append((key.line, path))
                self.newline()
                continue
            if key.text == 'const' and not self.at('-:'):
                key = self.expect_id()
                self.expect('=')
            else:
                self.expect('-:')
            val = self.next()
            if val.kind != 'NUM':
                raise SgError('E004', val.line, "常量定义需要整数")
            if val.value > 0xffffffff:
                raise SgError('E004', val.line, "常量超出 32 位")
            module.constants.append((key, val.value))
            self.newline()
        return module

    def parse_struct(self):
        head = self.expect('struct')
        name = self.expect_id()
        fields = []
        if self.accept(':'):
            self.newline()
            close, indent = None, self.peek().indent
        else:
            self.skip_lines()
            if self.peek().text not in BRACES:
                raise SgError(None, head.line, "struct 需要冒号加缩进、{ } 或 『 』")
            close = BRACES[self.next().text]
            self.skip_lines()
        while self.peek().kind != 'EOF':
            if close and self.at(close):
                break
            if not close:
                if self.peek().indent <= head.indent:
                    break
                if self.peek().indent != indent:
                    raise SgError(None, self.peek().line, "struct 字段缩进必须一致")
            field = self.expect_id()
            self.expect(':')
            fields.append((field, self.parse_type()))
            if self.accept(','):
                self.skip_lines()
            else:
                self.newline()
        if close:
            self.expect(close)
            self.skip_lines()
        if not fields:
            raise SgError('E004', head.line, "struct 至少需要一个字段")
        return Struct(name, fields)

    def parse_function(self):
        head = self.expect('fn')
        name = self.expect_id().text
        self.expect('(')
        params = []
        while not self.at(')'):
            arg = self.expect_id()
            self.expect(':')
            ty = self.parse_type()
            if self.accept('['):
                self.expect(']')
                ty += '[]'
            params.append((arg.text, ty))
            if not self.accept(','):
                break
        self.expect(')')
        result = self.parse_type() if self.accept('->') else None
        body = self.parse_block(head)
        return Function(head.line, name, params, result, body)

    def parse_kernel(self):
        head = self.expect('kernel')
        name = self.expect_id().text
        self.legacy = not self.accept('(')
        decls = []
        if not self.legacy:
            while not self.at(')'):
                arg = self.expect_id()
                self.expect(':')
                ty = self.parse_type()
                array = self.accept('[')
                if array:
                    self.expect(']')
                # 完成模块解析后，按字段布局依次填入参数偏移。
                offset = Num(arg.line, 0, False)
                decls.append(ParamDecl(arg.line, arg.text, ty, 'CONST_BASE', offset, array))
                if not self.accept(','):
                    break
            self.expect(')')
        body = self.parse_block(head, decls)
        self.end_block()
        return Kernel(name, decls, body, self.legacy)

    def parse_block(self, head: Token, decls=None) -> List[Stmt]:
        close = None
        if self.legacy or self.at(':'):
            if not (self.legacy and head.text == 'kernel'):
                self.expect(':')
            self.newline()
            indent = self.peek().indent
            if not self.legacy and indent <= head.indent:
                raise SgError(None, head.line, "冒号后的语句块需要缩进")
        else:
            self.skip_lines()
            if self.peek().text not in BRACES:
                raise SgError(None, head.line, "语句块需要冒号加缩进、{ } 或 『 』")
            close = BRACES[self.next().text]
            self.skip_lines()

        body = []
        while True:
            t = self.peek()
            if close:
                if self.accept(close):
                    self.skip_lines()
                    break
                if t.kind == 'EOF' or t.text in BRACES.values():
                    raise SgError(None, t.line, f"第 {head.line} 行的语句块需要 {close}")
            elif self.legacy:
                if t.kind == 'EOF':
                    raise SgError(None, head.line, "旧式语句块缺少 end")
                if t.text in ('else', 'end'):
                    break
            elif t.kind == 'EOF' or t.indent <= head.indent:
                break
            elif t.indent != indent:
                raise SgError(None, t.line, "同一语句块的缩进必须一致")
            if t.text in ('shared', 'per_warp', 'global', '__shared__', '__global__',
                          'param') or (self.legacy and t.text == 'var'):
                if decls is None:
                    raise SgError(None, t.line, "请在 kernel 最外层声明数组或参数")
                decls.extend(self.parse_decl())
                self.newline()
            else:
                body.append(self.parse_statement())
        return body

    def end_block(self):
        if self.legacy:
            self.expect('end')
            self.newline()

    def parse_decl(self) -> List[Stmt]:
        t = self.next()
        if t.text == 'var':
            names = [self.expect_id().text]
            while self.accept(','):
                names.append(self.expect_id().text)
            ty = self.parse_type() if self.accept(':') else 'int'
            return [VarDecl(t.line, names, ty)]
        if t.text == 'param':
            if not self.legacy:
                raise SgError(None, t.line, "请把参数写在 kernel 的括号中")
            params = []
            while True:
                name = self.expect_id().text
                self.expect(':')
                ty = self.parse_type()
                self.expect('@')
                base = self.expect_id().text
                offset = self.index() or Num(t.line, 0, False)
                params.append(ParamDecl(t.line, name, ty, base, offset))
                if not self.accept(','):
                    return params
        name = self.expect_id().text
        self.expect(':')
        ty = self.parse_type()
        size = self.index()
        if size is None:
            raise SgError(None, t.line, "请写明数组长度，如 float[32]")
        space = 'global' if t.text in ('global', '__global__') else 'shared'
        scope = 'shared' if t.text == 'shared' else 'per_warp'
        if t.text == '__shared__' and self.peek().text in ('per_warp', 'shared'):
            scope = self.next().text
        return [ArrayDecl(t.line, name, ty, size, scope, space)]

    def parse_statement(self) -> Stmt:
        t = self.next()
        if t.kind == 'ASM':
            st = AssStmt(t.line, t.text)
        elif t.kind != 'ID':
            raise SgError(None, t.line, f"需要语句，实际 {t.text!r}")
        elif t.text in ('if', 'while', 'for'):
            if t.text == 'for':
                name = self.expect_id().text
                self.expect('in')
                it = self.expect_id()
                iterator = self.parse_call(it.text, it.line)
            else:
                cond = self.parse_expr()
            braced = not self.legacy and not self.at(':')
            body = self.parse_block(t)
            if t.text == 'if':
                other = []
                if self.at('else') and (braced or self.legacy or self.peek().indent == t.indent):
                    alt = self.next()
                    if self.at('if') and not self.legacy:
                        other = [self.parse_statement()]
                    else:
                        other = self.parse_block(alt)
                st = If(t.line, cond, body, other)
            elif t.text == 'while':
                st = While(t.line, cond, body)
            else:
                st = For(t.line, name, iterator, body)
            self.end_block()
            return st
        elif t.text == 'var':
            name = self.expect_id()
            names = [name.text]
            while self.accept(','):
                names.append(self.expect_id().text)
            ty = self.parse_type() if self.accept(':') else ''
            if len(names) == 1 and self.accept('='):
                st = Assign(t.line, Var(name.line, name.text), self.parse_expr(), ty)
            else:
                st = VarDecl(t.line, names, ty or 'int')
        elif t.text == 'return':
            st = Return(t.line, self.parse_expr())
        elif self.legacy and self.accept(':'):
            if self.peek().kind == 'NEWLINE':
                self.next()
            return LabelStmt(t.line, t.text)
        elif self.legacy and t.text in ('goto', 'when', 'uniform'):
            cond = None
            if t.text != 'goto':
                if t.text == 'uniform':
                    self.expect('when')
                cond = self.parse_expr()
                if self.accept(':'):
                    return WhenStmt(t.line, cond, self.parse_statement())
                self.expect('goto')
            st = Goto(t.line, self.expect_id().text, cond, t.text == 'uniform')
        elif t.text == 'exit' and not self.at('('):
            st = CallStmt(t.line, Call(t.line, 'exit', []))
        elif self.at('('):
            st = CallStmt(t.line, self.parse_call(t.text, t.line))
        else:
            target = Var(t.line, t.text, self.index())
            while self.accept('.'):
                target = Member(t.line, target, self.expect_id().text)
            op = self.next()
            if op.text not in ('=', '+=', '-=', '*=', '/='):
                raise SgError(None, t.line, f"请给 {t.text} 赋值，期望 =")
            value = self.parse_expr()
            if op.text != '=':
                value = Bin(t.line, op.text[0], target, value)
            st = Assign(t.line, target, value)
        self.newline()
        return st

    def index(self) -> Optional[Expr]:
        if not self.accept('['):
            return None
        e = self.parse_expr()
        self.expect(']')
        return e

    def parse_call(self, name: str, line: int) -> Call:
        self.expect('(')
        args = []
        while not self.at(')'):
            args.append(self.parse_expr())
            if not self.accept(','):
                break
        self.expect(')')
        return Call(line, name, args)

    # 新语法中 i & 1 == 0 和 not x < y 按 Python 的优先级解释。
    BITS = [('|',), ('^',), ('&',)]
    COMPARE = [('==', '!='), ('<', '<=', '>', '>=')]
    ARITH = [('<<', '>>', '>>>'), ('+', '-'), ('*', '/', '%')]
    PRECEDENCE = [('||',), ('&&',)] + COMPARE + BITS + ARITH
    LEGACY_PRECEDENCE = [('||',), ('&&',)] + BITS + COMPARE + ARITH

    def parse_expr(self, level=0) -> Expr:
        precedence = self.LEGACY_PRECEDENCE if self.legacy else self.PRECEDENCE
        if level == 2 and self.at('not'):
            return Un(self.next().line, '!', self.parse_expr(level))
        if level == len(precedence):
            return self.parse_unary()
        lhs = self.parse_expr(level + 1)
        while self.peek().text in precedence[level]:
            op = self.next()
            lhs = Bin(op.line, op.text, lhs, self.parse_expr(level + 1))
        return lhs

    def parse_unary(self) -> Expr:
        t = self.next()
        if t.text in ('-', '+', '!', '~'):
            operand = self.parse_unary()
            if isinstance(operand, Num) and isinstance(operand.value, bool) and t.text in ('-', '+'):
                raise SgError('E004', t.line, '布尔值没有正负号')
            if t.text == '-' and isinstance(operand, Num):
                return Num(t.line, -operand.value, operand.is_float)
            return operand if t.text == '+' else Un(t.line, t.text, operand)
        if t.kind in ('NUM', 'FLOAT'):
            e = Num(t.line, t.value, t.kind == 'FLOAT')
        elif t.text == '@':
            e = Sym(t.line, self.expect_id().text, self.index())
        elif t.text == '(':
            e = self.parse_expr()
            self.expect(')')
        elif t.kind == 'ID':
            if t.text in VECTORS + MATRICES and self.at('<'):
                e = self.parse_call(self.numeric_suffix(t), t.line)
            elif self.at('('):
                e = self.parse_call(t.text, t.line)
            elif t.text in ('true', 'false') and not self.legacy:
                e = Num(t.line, t.text == 'true', False)
            else:
                e = Var(t.line, t.text, self.index())
        else:
            raise SgError(None, t.line, f"期望表达式，实际 {t.text!r}")
        while self.accept('.'):
            e = Member(t.line, e, self.expect_id().text)
        return e
