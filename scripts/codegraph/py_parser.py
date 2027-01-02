"""Python AST parser for CodeGraph definitions, imports, and attributed references."""

from __future__ import annotations

import ast

from scripts.codegraph.models import ImportRecord, RefRecord, SymbolRecord

_SKIP_NAMES: frozenset[str] = frozenset({
    "self", "cls", "len", "str", "int", "float", "bool", "bytes", "dict", "list",
    "set", "tuple", "frozenset", "object", "type", "super", "range", "enumerate",
    "zip", "map", "filter", "any", "all", "min", "max", "sum", "abs", "round",
    "sorted", "reversed", "isinstance", "issubclass", "hasattr", "getattr",
    "setattr", "delattr", "callable", "repr", "ascii", "ord", "chr", "hex",
    "id", "hash", "iter", "next", "open", "print", "property", "staticmethod",
    "classmethod", "Exception", "BaseException", "ValueError", "TypeError",
    "KeyError", "IndexError", "AttributeError", "RuntimeError", "OSError",
    "FileNotFoundError", "ImportError", "NotImplementedError", "StopIteration",
    "AssertionError",
})


def compact_snippet(raw: str, limit: int = 120) -> str:
    collapsed = " ".join(raw.strip().split())
    if len(collapsed) > limit:
        return collapsed[: limit - 3] + "..."
    return collapsed


def _format_args(args: ast.arguments) -> str:
    parts: list[str] = [a.arg for a in args.posonlyargs]
    if args.posonlyargs:
        parts.append("/")
    parts.extend(a.arg for a in args.args)
    if args.vararg is not None:
        parts.append(f"*{args.vararg.arg}")
    elif args.kwonlyargs:
        parts.append("*")
    parts.extend(a.arg for a in args.kwonlyargs)
    if args.kwarg is not None:
        parts.append(f"**{args.kwarg.arg}")
    return ", ".join(parts)


def _module_identity(rel_path: str) -> tuple[str, str]:
    no_ext = rel_path[:-3] if rel_path.endswith(".py") else rel_path
    dotted = no_ext.replace("/", ".")
    if dotted.endswith(".__init__"):
        dotted = dotted[: -len(".__init__")]
    elif dotted == "__init__":
        dotted = "__init__"
    short = dotted.rsplit(".", 1)[-1]
    return short, dotted


def _node_name(expr: ast.expr) -> str:
    if isinstance(expr, ast.Name):
        return expr.id
    if isinstance(expr, ast.Attribute):
        left = _node_name(expr.value)
        return f"{left}.{expr.attr}" if left else expr.attr
    if isinstance(expr, ast.Subscript):
        return _node_name(expr.value)
    return "..."


def _collect_target_names(target: ast.expr, out: set[str]) -> None:
    if isinstance(target, ast.Name):
        out.add(target.id)
    elif isinstance(target, (ast.Tuple, ast.List)):
        for elt in target.elts:
            _collect_target_names(elt, out)
    elif isinstance(target, ast.Starred):
        _collect_target_names(target.value, out)


def _collect_local_names(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> frozenset[str]:
    """Collect parameter and locally-assigned names inside *fn* (excluding globals)."""
    locals_set: set[str] = {
        a.arg for a in (*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs)
    }
    if fn.args.vararg is not None:
        locals_set.add(fn.args.vararg.arg)
    if fn.args.kwarg is not None:
        locals_set.add(fn.args.kwarg.arg)
    non_locals: set[str] = set()

    stack: list[ast.AST] = list(fn.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            locals_set.add(node.name)
            continue
        if isinstance(node, (ast.Global, ast.Nonlocal)):
            non_locals.update(node.names)
        elif isinstance(node, ast.Assign):
            for tgt in node.targets:
                _collect_target_names(tgt, locals_set)
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            _collect_target_names(node.target, locals_set)
        elif isinstance(node, (ast.For, ast.AsyncFor)):
            _collect_target_names(node.target, locals_set)
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                if item.optional_vars is not None:
                    _collect_target_names(item.optional_vars, locals_set)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            locals_set.add(node.name)
        elif isinstance(node, ast.NamedExpr):
            locals_set.add(node.target.id)
        elif isinstance(node, ast.comprehension):
            _collect_target_names(node.target, locals_set)
        stack.extend(ast.iter_child_nodes(node))

    return frozenset(locals_set - non_locals)


class _PythonVisitor(ast.NodeVisitor):
    """Collect symbols, imports, and enclosing-scope references from one AST."""

    def __init__(self, mod_qual: str) -> None:
        self.mod_qual = mod_qual
        self.scope: list[tuple[str, str]] = []
        self.local_stack: list[frozenset[str]] = [frozenset()]
        self.symbols: list[SymbolRecord] = []
        self.imports: list[ImportRecord] = []
        self._refs: dict[tuple[str, int, str], str] = {}

    def _enclosing(self) -> str:
        return ".".join(name for name, _ in self.scope) if self.scope else self.mod_qual

    def _qual(self, name: str) -> str:
        return ".".join([*(n for n, _ in self.scope), name]) if self.scope else name

    def _add_ref(self, name: str, lineno: int, kind: str, *, allow_local: bool = False) -> None:
        if len(name) < 2 or name in _SKIP_NAMES:
            return
        if not allow_local and name in self.local_stack[-1]:
            return
        key = (name, lineno, self._enclosing())
        prev = self._refs.get(key)
        if prev != "call":
            self._refs[key] = kind

    def refs(self) -> list[RefRecord]:
        return [
            RefRecord(name=name, line=line, kind=kind, enclosing=enclosing)
            for (name, line, enclosing), kind in self._refs.items()
        ]

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        for dec in node.decorator_list:
            self.visit(dec)
        for base in node.bases:
            self.visit(base)
        for kw in node.keywords:
            self.visit(kw.value)

        bases = [_node_name(b) for b in node.bases]
        sig = f"class {node.name}({', '.join(bases)})" if bases else f"class {node.name}"
        self.symbols.append(
            SymbolRecord(
                name=node.name,
                qualname=self._qual(node.name),
                kind="class",
                line=node.lineno,
                end_line=node.end_lineno or node.lineno,
                signature=compact_snippet(sig),
                exported=not node.name.startswith("_"),
            )
        )
        self.scope.append((node.name, "class"))
        self.local_stack.append(frozenset())
        for stmt in node.body:
            self.visit(stmt)
        self.local_stack.pop()
        self.scope.pop()

    def _visit_func(self, node: ast.FunctionDef | ast.AsyncFunctionDef, is_async: bool) -> None:
        for dec in node.decorator_list:
            self.visit(dec)
        for default in (*node.args.defaults, *(d for d in node.args.kw_defaults if d is not None)):
            self.visit(default)
        for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs):
            if arg.annotation is not None:
                self.visit(arg.annotation)
        for opt in (node.args.vararg, node.args.kwarg):
            if opt is not None and opt.annotation is not None:
                self.visit(opt.annotation)
        if node.returns is not None:
            self.visit(node.returns)

        kind = "method" if self.scope and self.scope[-1][1] == "class" else "function"
        prefix = "async def " if is_async else "def "
        sig = f"{prefix}{node.name}({_format_args(node.args)})"
        self.symbols.append(
            SymbolRecord(
                name=node.name,
                qualname=self._qual(node.name),
                kind=kind,
                line=node.lineno,
                end_line=node.end_lineno or node.lineno,
                signature=compact_snippet(sig),
                exported=not node.name.startswith("_"),
            )
        )
        self.scope.append((node.name, "function"))
        self.local_stack.append(_collect_local_names(node))
        for stmt in node.body:
            self.visit(stmt)
        self.local_stack.pop()
        self.scope.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_func(node, is_async=False)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_func(node, is_async=True)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self.imports.append(
                ImportRecord(
                    target=alias.name,
                    names=(alias.name,),
                    line=node.lineno,
                    is_relative=False,
                    kind="import",
                )
            )

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        level = node.level or 0
        target = ("." * level) + (node.module or "")
        names = tuple(alias.name for alias in node.names)
        self.imports.append(
            ImportRecord(
                target=target,
                names=names,
                line=node.lineno,
                is_relative=level > 0,
                kind="from_import",
            )
        )

    def visit_Call(self, node: ast.Call) -> None:
        if isinstance(node.func, ast.Name):
            self._add_ref(node.func.id, node.lineno, "call")
        elif isinstance(node.func, ast.Attribute):
            self._add_ref(node.func.attr, node.lineno, "call", allow_local=True)
        self.generic_visit(node)

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Load):
            self._add_ref(node.id, node.lineno, "ref")

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if isinstance(node.ctx, ast.Load):
            self._add_ref(node.attr, node.lineno, "ref", allow_local=True)
        self.generic_visit(node)


def parse_python(
    rel_path: str, text: str
) -> tuple[list[SymbolRecord], list[ImportRecord], list[RefRecord], str | None]:
    """Parse Python source into definitions, imports, and attributed references.

    Returns ``([], [], [], error_message)`` when ``ast.parse`` fails.
    """
    try:
        tree = ast.parse(text, filename=rel_path)
    except (SyntaxError, ValueError) as exc:
        return [], [], [], f"{type(exc).__name__}: {exc}"

    mod_short, mod_qual = _module_identity(rel_path)
    line_count = max(1, text.count("\n") + (0 if text.endswith("\n") else 1))
    visitor = _PythonVisitor(mod_qual)
    visitor.symbols.append(
        SymbolRecord(
            name=mod_short,
            qualname=mod_qual,
            kind="module",
            line=1,
            end_line=line_count,
            signature=f"module {mod_qual}",
            exported=not mod_short.startswith("_"),
        )
    )
    visitor.visit(tree)
    return visitor.symbols, visitor.imports, visitor.refs(), None
