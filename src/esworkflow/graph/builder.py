"""Pass 1: parse one Python file into nodes, scope bindings and raw references.

Files are read as text and parsed with `ast`. Nothing from the indexed repository is imported or
executed.
"""

from __future__ import annotations

import ast
import re
import tokenize
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath

from esworkflow.graph.model import Binding, Node, ParsedFile, RawRef, content_hash

_WS = re.compile(r"\s+")
_LINE = re.compile(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+$")


def split_lines(source: str) -> list[str]:
    """Lines with their endings, split only on \\n, \\r\\n and \\r, as `ast` counts them
    (str.splitlines would also split on form feeds and other characters)."""
    return _LINE.findall(source)


_FUNC_TYPES = (ast.FunctionDef, ast.AsyncFunctionDef)
_COMP_TYPES = (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)


def module_id_for(rel_path: str, source_roots: list[str] | tuple[str, ...], scopes=()) -> str:
    """Module id of a repo-relative file path.

    The path relative to the first matching source root, without `.py`, `/` replaced by `.`.
    `pkg/__init__.py` becomes `pkg`. Files outside every source root use their path relative to
    the scope directory that contains them, or to the repository root.
    """
    path = PurePosixPath(rel_path)

    def relative_to(root: str) -> PurePosixPath | None:
        if root in (".", ""):
            return path
        try:
            return path.relative_to(root)
        except ValueError:
            return None

    rel = None
    for root in source_roots:
        rel = relative_to(root)
        if rel is not None:
            break
    if rel is None:
        for scope in scopes:
            rel = relative_to(scope)
            if rel is not None:
                break
    if rel is None:
        rel = path
    parts = list(rel.with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    if not parts:  # a root-level __init__.py
        parts = [PurePosixPath(rel_path).parent.name or "__init__"]
    return ".".join(parts)


def _chain(expr: ast.AST) -> list[str] | None:
    """`a.b.c` -> ['a', 'b', 'c']; None when the expression is not a plain dotted name."""
    parts: list[str] = []
    while isinstance(expr, ast.Attribute):
        parts.append(expr.attr)
        expr = expr.value
    if isinstance(expr, ast.Name):
        parts.append(expr.id)
        return parts[::-1]
    return None


def _first_doc_line(node: ast.AST) -> str | None:
    try:
        doc = ast.get_docstring(node)  # type: ignore[arg-type]
    except TypeError:
        return None
    if not doc:
        return None
    first = doc.strip().splitlines()[0].strip()
    return first or None


@dataclass(frozen=True)
class _Ctx:
    owner: str  # node id that owns the code here: source of calls and references
    bind: str  # scope key where new names are bound
    chain: tuple[str, ...]  # scope keys for lookup, innermost first
    cls_id: str | None  # class that `self`, `cls` and `super()` refer to
    kind: str  # 'module' | 'class' | 'function' | 'pseudo'


class _Builder:
    def __init__(self, source: str, rel_path: str, module_id: str):
        self.source = source
        self.lines = split_lines(source)
        self.path = rel_path
        self.module_id = module_id
        is_package = PurePosixPath(rel_path).name == "__init__.py"
        self.package: str | None = module_id if is_package else module_id.rpartition(".")[0]
        self.nodes: dict[str, Node] = {}
        self.refs: list[RawRef] = []
        self.bindings: dict[str, dict[str, Binding]] = {module_id: {}}
        self.assigns: dict[str, dict[str, list]] = {}
        self.local_defs: dict[str, dict[str, str]] = {}
        self.globals: dict[str, set[str]] = {}
        self.collisions = 0
        self._pseudo = 0

    # ---- helpers -------------------------------------------------------------------------

    def _segment(self, expr: ast.AST) -> str | None:
        """Source text of a node. Column offsets are UTF-8 byte offsets."""
        try:
            first, last = expr.lineno - 1, expr.end_lineno - 1  # type: ignore[attr-defined]
            col, end_col = expr.col_offset, expr.end_col_offset  # type: ignore[attr-defined]
        except AttributeError:
            return None
        if first < 0 or last >= len(self.lines) or end_col is None:
            return None
        if first == last:
            return self.lines[first].encode()[col:end_col].decode("utf-8", "replace")
        head = self.lines[first].encode()[col:].decode("utf-8", "replace")
        tail = self.lines[last].encode()[:end_col].decode("utf-8", "replace")
        return head + "".join(self.lines[first + 1 : last]) + tail

    def _text(self, expr: ast.AST) -> str:
        seg = self._segment(expr)
        if seg is None:
            try:
                seg = ast.unparse(expr)
            except Exception:  # pragma: no cover - defensive
                seg = type(expr).__name__
        return _WS.sub(" ", seg).strip()

    def _ref(self, kind: str, ctx: _Ctx, form: str, parts, text: str, line: int, source=None):
        self.refs.append(
            RawRef(
                kind=kind,
                source=source or ctx.owner,
                form=form,
                parts=tuple(parts),
                text=text,
                scopes=ctx.chain,
                line=line,
                cls_id=ctx.cls_id,
            )
        )

    def _add_node(self, node: Node) -> None:
        if node.id in self.nodes:
            self.collisions += 1
            del self.nodes[node.id]
        self.nodes[node.id] = node

    def _bind_id(self, name: str, value: str, ctx: _Ctx) -> None:
        if ctx.kind == "function":
            if name in self.globals.get(ctx.bind, ()):
                self.bindings[self.module_id][name] = Binding("id", value)
            else:
                self.local_defs[ctx.bind][name] = value
        else:
            self.bindings[ctx.bind][name] = Binding("id", value)

    def _assign(self, name: str, ctx: _Ctx, value: ast.expr | None) -> None:
        if ctx.kind == "module":
            self.bindings[self.module_id][name] = Binding("const", self.module_id)
        elif ctx.kind in ("class", "pseudo"):
            self.bindings[ctx.bind][name] = Binding("local")
        elif name in self.globals.get(ctx.bind, ()):
            self.bindings[self.module_id][name] = Binding("const", self.module_id)
        else:
            entry = self.assigns[ctx.bind].setdefault(name, [0, None])
            entry[0] += 1
            entry[1] = value

    def _finish_function(self, key: str) -> None:
        table = self.bindings[key]
        for name, (count, value) in self.assigns[key].items():
            func_chain = _chain(value.func) if isinstance(value, ast.Call) else None
            if count == 1 and func_chain is not None:
                table[name] = Binding("inst", ".".join(func_chain))
            else:
                table[name] = Binding("local")
        for name, value in self.local_defs[key].items():
            if name not in self.assigns[key]:
                table[name] = Binding("id", value)

    # ---- statements ----------------------------------------------------------------------

    def run(self, tree: ast.Module) -> None:
        ctx = _Ctx(
            owner=self.module_id,
            bind=self.module_id,
            chain=(self.module_id,),
            cls_id=None,
            kind="module",
        )
        self._stmts(tree.body, ctx)
        self._module_node(tree)

    def _stmts(self, body, ctx: _Ctx) -> None:
        for stmt in body:
            self._stmt(stmt, ctx)

    def _stmt(self, s: ast.stmt, ctx: _Ctx) -> None:
        if isinstance(s, _FUNC_TYPES):
            self._function(s, ctx)
        elif isinstance(s, ast.ClassDef):
            self._class(s, ctx)
        elif isinstance(s, ast.Import):
            self._import(s, ctx)
        elif isinstance(s, ast.ImportFrom):
            self._import_from(s, ctx)
        elif isinstance(s, ast.Assign):
            single = len(s.targets) == 1 and isinstance(s.targets[0], ast.Name)
            for target in s.targets:
                self._target(target, ctx, s.value if single else None)
            self._expr(s.value, ctx)
        elif isinstance(s, ast.AnnAssign):
            self._target(s.target, ctx, s.value)
            self._expr(s.annotation, ctx)
            self._expr(s.value, ctx)
        elif isinstance(s, ast.AugAssign):
            self._target(s.target, ctx, None)
            self._expr(s.value, ctx)
        elif isinstance(s, (ast.For, ast.AsyncFor)):
            self._target(s.target, ctx, None)
            self._expr(s.iter, ctx)
            self._stmts(s.body, ctx)
            self._stmts(s.orelse, ctx)
        elif isinstance(s, (ast.With, ast.AsyncWith)):
            for item in s.items:
                self._expr(item.context_expr, ctx)
                if item.optional_vars is not None:
                    self._target(item.optional_vars, ctx, None)
            self._stmts(s.body, ctx)
        elif isinstance(s, (ast.Global, ast.Nonlocal)):
            if ctx.kind == "function" and isinstance(s, ast.Global):
                self.globals.setdefault(ctx.bind, set()).update(s.names)
        elif isinstance(s, ast.Try) or s.__class__.__name__ == "TryStar":
            self._stmts(s.body, ctx)
            for handler in s.handlers:
                self._expr(handler.type, ctx)
                if handler.name:
                    self._assign(handler.name, ctx, None)
                self._stmts(handler.body, ctx)
            self._stmts(s.orelse, ctx)
            self._stmts(s.finalbody, ctx)
        elif isinstance(s, ast.Match):
            self._expr(s.subject, ctx)
            for case in s.cases:
                self._pattern(case.pattern, ctx)
                self._expr(case.guard, ctx)
                self._stmts(case.body, ctx)
        else:
            self._generic(s, ctx)

    def _pattern(self, pattern: ast.AST, ctx: _Ctx) -> None:
        for node in ast.walk(pattern):
            name = getattr(node, "name", None) or getattr(node, "rest", None)
            if isinstance(name, str):
                self._assign(name, ctx, None)
            if isinstance(node, ast.MatchValue):
                self._expr(node.value, ctx)
            elif isinstance(node, ast.MatchClass):
                self._expr(node.cls, ctx)

    def _generic(self, node: ast.AST, ctx: _Ctx) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.stmt):
                self._stmt(child, ctx)
            elif isinstance(child, ast.expr):
                self._expr(child, ctx)
            else:
                self._generic(child, ctx)

    def _target(self, t: ast.expr, ctx: _Ctx, value: ast.expr | None) -> None:
        if isinstance(t, ast.Name):
            self._assign(t.id, ctx, value)
        elif isinstance(t, (ast.Tuple, ast.List)):
            for elt in t.elts:
                self._target(elt, ctx, None)
        elif isinstance(t, ast.Starred):
            self._target(t.value, ctx, None)
        elif isinstance(t, ast.Attribute):
            self._expr(t.value, ctx)
        elif isinstance(t, ast.Subscript):
            self._expr(t.value, ctx)
            self._expr(t.slice, ctx)

    def _def_span(self, s) -> tuple[int, int]:
        start = min([s.lineno, *(d.lineno for d in s.decorator_list)])
        return start, s.end_lineno or s.lineno

    def _def_node(self, s, ctx: _Ctx, kind: str) -> Node:
        nid = f"{ctx.owner}.{s.name}"
        start, end = self._def_span(s)
        text = "".join(self.lines[start - 1 : end])
        node = Node(
            id=nid,
            kind=kind,
            path=self.path,
            start_line=start,
            end_line=end,
            text=text,
            doc=_first_doc_line(s),
            content_hash=content_hash(text),
            parent=ctx.owner,
        )
        self._add_node(node)
        self._bind_id(s.name, nid, ctx)
        return node

    def _decorators(self, s, ctx: _Ctx, nid: str) -> None:
        for dec in s.decorator_list:
            target = dec.func if isinstance(dec, ast.Call) else dec
            parts = _chain(target)
            if parts is not None:
                self._ref("decorator", ctx, "chain", parts, self._text(target), dec.lineno, nid)
            if isinstance(dec, ast.Call):
                self._expr(dec, ctx)
            elif parts is None:
                self._expr(dec, ctx)

    def _function(self, s, ctx: _Ctx) -> None:
        kind = "method" if ctx.kind == "class" else "function"
        node = self._def_node(s, ctx, kind)
        nid = node.id
        self._decorators(s, ctx, nid)
        args = s.args
        for default in [*args.defaults, *args.kw_defaults]:
            self._expr(default, ctx)
        ann_ctx = replace(ctx, owner=nid)
        all_args = [*args.posonlyargs, *args.args, *args.kwonlyargs]
        all_args += [a for a in (args.vararg, args.kwarg) if a is not None]
        for arg in all_args:
            self._expr(arg.annotation, ann_ctx)
        self._expr(s.returns, ann_ctx)

        enclosing = ctx.chain[1:] if ctx.kind == "class" else ctx.chain
        inner = _Ctx(
            owner=nid,
            bind=nid,
            chain=(nid, *enclosing),
            cls_id=ctx.owner if ctx.kind == "class" else ctx.cls_id,
            kind="function",
        )
        self.bindings[nid] = {}
        self.assigns[nid] = {}
        self.local_defs[nid] = {}
        self.globals.setdefault(nid, set())
        for stmt in s.body:  # `global` applies to the whole function body
            if isinstance(stmt, ast.Global):
                self.globals[nid].update(stmt.names)
        for arg in all_args:
            self._assign(arg.arg, inner, None)
        self._stmts(s.body, inner)
        self._finish_function(nid)

    def _class(self, s: ast.ClassDef, ctx: _Ctx) -> None:
        node = self._def_node(s, ctx, "class")
        nid = node.id
        self._decorators(s, ctx, nid)
        base_ctx = replace(ctx, owner=nid)
        for base in s.bases:
            parts = _chain(base)
            if parts is not None:
                self._ref("inherits", base_ctx, "chain", parts, self._text(base), base.lineno)
            else:
                self._ref("inherits", base_ctx, "opaque", (), self._text(base), base.lineno)
                self._expr(base, base_ctx)
        for keyword in s.keywords:
            self._expr(keyword.value, base_ctx)
        inner = _Ctx(owner=nid, bind=nid, chain=(nid, *ctx.chain), cls_id=nid, kind="class")
        self.bindings[nid] = {}
        self._stmts(s.body, inner)

    def _import(self, s: ast.Import, ctx: _Ctx) -> None:
        for alias in s.names:
            name = alias.name
            if alias.asname:
                self._bind_id(alias.asname, name, ctx)
            else:
                first = name.split(".")[0]
                self._bind_id(first, first, ctx)
            self._ref("import", ctx, "module", (name,), name, s.lineno, self.module_id)

    def _import_from(self, s: ast.ImportFrom, ctx: _Ctx) -> None:
        base: str | None
        if s.level:
            pkg = self.package
            for _ in range(s.level - 1):
                if not pkg:
                    pkg = None
                    break
                pkg = pkg.rpartition(".")[0]
            if pkg is None:
                base = None
            elif s.module:
                base = f"{pkg}.{s.module}" if pkg else s.module
            else:
                base = pkg or None
        else:
            base = s.module
        if base == "__future__":
            return  # a compiler directive, not a dependency
        if base is None:
            text = "." * s.level + (s.module or "")
            self._ref("import", ctx, "opaque", (), text, s.lineno, self.module_id)
            return
        for alias in s.names:
            if alias.name == "*":
                self._ref("import", ctx, "module", (base,), base, s.lineno, self.module_id)
                continue
            full = f"{base}.{alias.name}"
            self._bind_id(alias.asname or alias.name, full, ctx)
            self._ref("import", ctx, "module", (full, base), base, s.lineno, self.module_id)

    # ---- expressions ---------------------------------------------------------------------

    def _expr(self, e: ast.AST | None, ctx: _Ctx) -> None:
        if e is None:
            return
        if isinstance(e, ast.Call):
            self._call(e, ctx)
            return
        if isinstance(e, (ast.Name, ast.Attribute)):
            if not isinstance(e.ctx, ast.Load):
                if isinstance(e, ast.Attribute):
                    self._expr(e.value, ctx)
                return
            parts = _chain(e)
            if parts is None:  # attribute of something that is not a plain name
                self._expr(e.value, ctx)  # type: ignore[union-attr]
                return
            self._name_ref("reference", parts, e, ctx)
            return
        if isinstance(e, ast.Lambda):
            for default in [*e.args.defaults, *e.args.kw_defaults]:
                self._expr(default, ctx)
            inner = self._pseudo_scope(ctx)
            for arg in [*e.args.posonlyargs, *e.args.args, *e.args.kwonlyargs]:
                self.bindings[inner.bind][arg.arg] = Binding("local")
            for arg in (e.args.vararg, e.args.kwarg):
                if arg is not None:
                    self.bindings[inner.bind][arg.arg] = Binding("local")
            self._expr(e.body, inner)
            return
        if isinstance(e, _COMP_TYPES):
            inner = self._pseudo_scope(ctx)
            for gen in e.generators:
                self._expr(gen.iter, inner)
                self._target(gen.target, inner, None)
                for cond in gen.ifs:
                    self._expr(cond, inner)
            if isinstance(e, ast.DictComp):
                self._expr(e.key, inner)
                self._expr(e.value, inner)
            else:
                self._expr(e.elt, inner)
            return
        if isinstance(e, ast.NamedExpr):
            self._target(e.target, ctx, None)
            self._expr(e.value, ctx)
            return
        self._generic(e, ctx)

    def _pseudo_scope(self, ctx: _Ctx) -> _Ctx:
        self._pseudo += 1
        key = f"{ctx.owner}#{self._pseudo}"
        self.bindings[key] = {}
        return _Ctx(
            owner=ctx.owner, bind=key, chain=(key, *ctx.chain), cls_id=ctx.cls_id, kind="pseudo"
        )

    def _name_ref(self, kind: str, parts: list[str], e: ast.AST, ctx: _Ctx) -> None:
        line = getattr(e, "lineno", 0)
        if parts[0] in ("self", "cls") and ctx.cls_id and len(parts) == 2:
            self._ref(kind, ctx, "self", parts, f"{parts[0]}.{parts[1]}", line)
        else:
            self._ref(kind, ctx, "chain", parts, self._text(e), line)

    def _call(self, e: ast.Call, ctx: _Ctx) -> None:
        func = e.func
        parts = _chain(func)
        if parts is not None:
            self._name_ref("call", parts, func, ctx)
        elif (
            isinstance(func, ast.Attribute)
            and isinstance(func.value, ast.Call)
            and _chain(func.value.func) == ["super"]
        ):
            self._ref("call", ctx, "super", (func.attr,), f"super().{func.attr}", e.lineno)
            self._call(func.value, ctx)
        else:
            self._ref("call", ctx, "opaque", (), self._text(func), e.lineno)
            self._expr(func, ctx)
        for arg in e.args:
            self._expr(arg, ctx)
        for keyword in e.keywords:
            self._expr(keyword.value, ctx)

    # ---- module node ---------------------------------------------------------------------

    def _module_node(self, tree: ast.Module) -> None:
        covered: set[int] = set()
        for node in self.nodes.values():
            if node.parent == self.module_id:
                covered.update(range(node.start_line, node.end_line + 1))
        # Blank lines are left out, so that moving code around does not change the module.
        text = "".join(
            line
            for number, line in enumerate(self.lines, start=1)
            if number not in covered and line.strip()
        )
        module = Node(
            id=self.module_id,
            kind="module",
            path=self.path,
            start_line=1,
            end_line=max(1, len(self.lines)),
            text=text,
            doc=_first_doc_line(tree),
            content_hash=content_hash(text),
            parent=None,
        )
        # The module node goes first so that callers can rely on it.
        self.nodes = {module.id: module, **self.nodes}


def parse_source(source: str, rel_path: str, module_id: str) -> ParsedFile:
    """Parse source text that is already in memory (for example a file at HEAD)."""
    try:
        tree = ast.parse(source, filename=rel_path)
    except (SyntaxError, ValueError) as exc:
        return ParsedFile(rel_path, module_id, [], [], f"{type(exc).__name__}: {exc}")
    builder = _Builder(source, rel_path, module_id)
    builder.run(tree)
    return ParsedFile(
        path=rel_path,
        module_id=module_id,
        nodes=list(builder.nodes.values()),
        raw_refs=builder.refs,
        error=None,
        bindings=builder.bindings,
        collisions=builder.collisions,
    )


def decode_source(data: bytes) -> str:
    """Decode file bytes honoring the encoding declaration (PEP 263) and a BOM."""
    import io

    encoding, _ = tokenize.detect_encoding(io.BytesIO(data).readline)
    text = data.decode(encoding)
    return text.removeprefix("\ufeff")


def read_source(path: Path) -> str:
    """Read a Python file honoring its encoding declaration."""
    with tokenize.open(path) as fh:
        return fh.read()


def parse_file(path: Path, rel_path: str, module_id: str) -> ParsedFile:
    try:
        source = read_source(path)
    except (SyntaxError, UnicodeDecodeError, LookupError) as exc:
        return ParsedFile(rel_path, module_id, [], [], f"{type(exc).__name__}: {exc}")
    return parse_source(source, rel_path, module_id)
