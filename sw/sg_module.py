"""解析 SG 文件依赖，合并常量、类型和函数。只有入口文件的 kernel 参与发射。"""
from dataclasses import fields
from pathlib import Path

if __package__:
    from . import sg_parser as sg
    from .sg_types import Layout
else:
    import sg_parser as sg
    from sg_types import Layout


def walk(nodes):
    if isinstance(nodes, list):
        for node in nodes:
            yield from walk(node)
    elif isinstance(nodes, (sg.Stmt, sg.Expr)):
        yield nodes
        for field in fields(nodes):
            yield from walk(getattr(nodes, field.name))


def check_returns(body):
    """返回值必须覆盖每条路径；只在尾部生成各分支结果，不引入运行时返回栈。"""
    for i, st in enumerate(body):
        last = i == len(body) - 1
        if isinstance(st, sg.Return):
            if not last:
                raise sg.SgError('E017', st.line, "return 后有不可达语句")
            return True
        if isinstance(st, (sg.For, sg.While)) and check_returns(st.body):
            raise sg.SgError('E017', st.line, "循环内不能 return，请在循环后返回结果")
        if isinstance(st, sg.If):
            left = check_returns(st.then_body)
            right = check_returns(st.else_body)
            if left and not st.else_body and not last:
                # if ... { return a } 后的语句只需由余下的线程执行。
                st.else_body = body[i+1:]
                del body[i+1:]
                right = check_returns(st.else_body)
                last = True
            if left or right:
                if not (last and left and right):
                    raise sg.SgError('E017', st.line, "返回分支需位于函数末尾，且所有路径都要返回")
                return True
    return False


class Program:
    def __init__(self, src, path, constants, reserved, varying):
        self.constants = dict(constants)
        self.structs = {}
        self.functions = {}
        self.sources = {}
        self.dependencies = []
        self._names = set(reserved) | set(constants)
        self._loading = []
        self.path = str(path)
        self.kernel = self.load(self.path, src)
        if self.kernel is None:
            raise sg.SgError(None, 1, '入口文件需要一个 kernel')
        self.layout = Layout(self.structs)
        self.check_types(self.kernel.decls + self.kernel.body)
        if not self.kernel.legacy:
            offset = 0
            for d in self.kernel.decls:
                if isinstance(d, sg.ParamDecl):
                    d.offset.value = offset
                    offset += 4 if d.is_array else 4 * self.layout.width(d.vtype)
        self.varying = set(varying)
        self.check_functions()

    def define(self, name, line):
        if name in self._names or name.startswith('__'):
            raise sg.SgError('E008', line, f"{name} 重复定义或为保留名称")
        self._names.add(name)

    def load(self, path, src):
        self._loading.append(Path(path).resolve())
        self.sources[path] = src.splitlines()
        try:
            module = sg.Parser(sg.tokenize(src)).parse()
            for line, name in module.imports:
                if Path(name).is_absolute() or Path(name).suffix != '.sg':
                    raise sg.SgError('E016', line, "import 需要相对路径和 .sg 后缀")
                target = (Path(path).parent / name).resolve()
                if target in self._loading:
                    chain = ' → '.join(p.name for p in self._loading + [target])
                    raise sg.SgError('E016', line, f"循环导入 {chain}")
                if target in self.dependencies:
                    continue
                try:
                    content = target.read_text(encoding='utf-8')
                except (OSError, UnicodeError) as err:
                    raise sg.SgError('E016', line, f"无法读取 {target}，{err}") from err
                self.dependencies.append(target)
                self.load(str(target), content)
            for key, value in module.constants:
                self.define(key.text, key.line)
                self.constants[key.text] = value
            for decl in module.structs:
                self.define(decl.name.text, decl.name.line)
                decl.path = path
                self.structs[decl.name.text] = decl
            for fn in module.functions:
                self.define(fn.name, fn.line)
                fn.path = path
                self.functions[fn.name] = fn
            return module.kernel
        except sg.SgError as err:
            err.path = err.path or path
            raise
        finally:
            self._loading.pop()

    def check_types(self, body):
        for st in walk(body):
            if isinstance(st, (sg.ParamDecl, sg.ArrayDecl, sg.VarDecl)):
                self.layout.resolve(st.vtype, st.line)
            elif isinstance(st, sg.Assign) and st.declaration:
                self.layout.resolve(st.declaration, st.line)

    def check_functions(self):
        done = set()
        active = []

        def visit(fn):
            if fn.name in done:
                return
            try:
                if fn.name in active:
                    raise sg.SgError('E017', fn.line, '不支持递归调用 ' + ' → '.join(active + [fn.name]))
                active.append(fn.name)
                for _, ty in fn.params:
                    self.layout.resolve(ty[:-2] if ty.endswith('[]') else ty, fn.line)
                if fn.result:
                    self.layout.resolve(fn.result, fn.line)
                self.check_types(fn.body)
                names = [name for name, _ in fn.params]
                if len(names) != len(set(names)):
                    raise sg.SgError('E008', fn.line, f"{fn.name} 的形参重复")
                for name in names:
                    if name in self.constants or name in ('true', 'false', 'framebuffer') or name.startswith('__'):
                        raise sg.SgError('E008', fn.line, f"形参 {name} 与保留名称或常量冲突")
                if check_returns(fn.body) != bool(fn.result):
                    raise sg.SgError('E017', fn.line, "返回类型与 return 语句不匹配")
                for node in walk(fn.body):
                    if isinstance(node, sg.AssStmt) or (isinstance(node, sg.Call) and
                            node.name in ('exit', 'barrier', 'sm_barrier', 'bar')):
                        raise sg.SgError('E006', node.line, "汇编、同步或退出请直接写在 kernel 中")
                    if isinstance(node, sg.Var) and node.index is not None:
                        self.varying.add(fn.name)
                    if isinstance(node, sg.Call):
                        if node.name in self.functions:
                            visit(self.functions[node.name])
                        if node.name in ('parallel', 'parallel2d') or node.name in self.varying:
                            self.varying.add(fn.name)
                active.pop()
                done.add(fn.name)
            except sg.SgError as err:
                err.path = err.path or fn.path
                raise

        for fn in self.functions.values():
            visit(fn)
