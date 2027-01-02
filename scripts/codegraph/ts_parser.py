"""Lightweight regex/tokenizer parser for TypeScript, TSX, and JavaScript."""

from __future__ import annotations

import re

from scripts.codegraph.models import ImportRecord, RefRecord, SymbolRecord

TS_KEYWORDS: frozenset[str] = frozenset({
    "abstract", "any", "as", "async", "await", "bigint", "boolean", "break",
    "case", "catch", "class", "const", "constructor", "continue", "debugger",
    "declare", "default", "delete", "do", "else", "enum", "export", "extends",
    "false", "finally", "for", "from", "function", "get", "if", "implements",
    "import", "in", "infer", "instanceof", "interface", "is", "keyof", "let",
    "module", "namespace", "never", "new", "null", "number", "object", "of",
    "override", "package", "private", "protected", "public", "readonly",
    "require", "return", "satisfies", "set", "static", "string", "super",
    "switch", "symbol", "this", "throw", "true", "try", "type", "typeof",
    "undefined", "unique", "unknown", "var", "void", "while", "with", "yield",
    "String", "Number", "Boolean", "Object", "Array", "Promise", "console",
    "Math", "JSON", "Error", "Map", "Set", "Date", "RegExp", "parseInt",
    "parseFloat", "Record", "Partial", "Required", "Readonly", "Pick", "Omit",
    "Exclude", "Extract", "NonNullable", "ReturnType", "Parameters", "Awaited",
    "React", "JSX", "HTMLElement", "Event", "window", "document", "globalThis",
    "Buffer", "process",
})

_IDENT_RE = re.compile(r"\b([A-Za-z_$][A-Za-z0-9_$]*)\b")
_IMPORT_FROM_RE = re.compile(
    r"""^[ \t]*(?P<kw>import|export)\s+(?:type\s+)?(?:[^;'"]*?\s+from\s+)?["'](?P<target>[^"']+)["']""",
    re.MULTILINE | re.DOTALL,
)
_SIDE_EFFECT_IMPORT_RE = re.compile(
    r"""^[ \t]*import\s+["'](?P<target>[^"']+)["']""",
    re.MULTILINE,
)
_DYN_IMPORT_RE = re.compile(
    r"""\b(?:import|require)\s*\(\s*["'](?P<target>[^"']+)["']\s*\)"""
)
_EXPORT_LIST_RE = re.compile(r"^[ \t]*export\s*\{(?P<body>[^}]+)\}", re.MULTILINE)
_EXPORT_DEFAULT_ID_RE = re.compile(
    r"^[ \t]*export\s+default\s+(?P<name>[A-Za-z_$][A-Za-z0-9_$]*)\s*;?",
    re.MULTILINE,
)

_FN_DECL_RE = re.compile(
    r"^[ \t]*(?P<exp>export\s+(?:default\s+)?)?(?:declare\s+)?(?:async\s+)?"
    r"function\*?\s+(?P<name>[A-Za-z_$][A-Za-z0-9_$]*)\b"
)
_TYPE_DECL_RE = re.compile(
    r"^[ \t]*(?P<exp>export\s+(?:default\s+)?)?(?:declare\s+)?(?:abstract\s+)?"
    r"(?P<kind>class|interface|type|enum)\s+(?P<name>[A-Za-z_$][A-Za-z0-9_$]*)\b"
)
_CONST_ENUM_RE = re.compile(
    r"^[ \t]*(?P<exp>export\s+)?(?:declare\s+)?const\s+enum\s+(?P<name>[A-Za-z_$][A-Za-z0-9_$]*)\b"
)
_VAR_DECL_RE = re.compile(
    r"^[ \t]*(?P<exp>export\s+)?(?:declare\s+)?(?P<kind>const|let|var)\s+"
    r"(?P<name>[A-Za-z_$][A-Za-z0-9_$]*)\b"
)
_METHOD_DECL_RE = re.compile(
    r"^[ \t]*(?:(?:public|private|protected|static|readonly|override|async|abstract|get|set)\s+)*"
    r"(?P<name>[A-Za-z_$][A-Za-z0-9_$]*)\s*(?:<[^>]*>\s*)?\([^;]*\)\s*(?::[^{;=]+)?\s*\{"
)

_EXPORT_REEXPORT_RE = re.compile(r"^export\s+(?:type\s+)?(?:\*|\{)")
_HAS_FROM_RE = re.compile(r"\bfrom\b")


_REGEX_PREV_CHARS = set("=(,[!:&|?{};\n")


def _compact_sig(raw_line: str, limit: int = 120) -> str:
    s = " ".join(raw_line.strip().rstrip("{").strip().split())
    if len(s) > limit:
        return s[: limit - 3] + "..."
    return s


def _scan_quoted(text: str, start: int, quote: str) -> int:
    n = len(text)
    i = start + 1
    while i < n:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == quote:
            return i + 1
        if quote != "`" and ch == "\n":
            return i + 1
        i += 1
    return n


def _looks_like_regex_start(text: str, pos: int) -> bool:
    j = pos - 1
    while j >= 0 and text[j] in " \t":
        j -= 1
    if j < 0:
        return True
    if text[j] in _REGEX_PREV_CHARS:
        return True
    tail = text[max(0, j - 6) : j + 1]
    return tail.endswith(("return", "case", "else", "throw", "typeof", "void", "yield", "await"))


def _scan_regex(text: str, start: int) -> int:
    n = len(text)
    i = start + 1
    in_class = False
    while i < n:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "[":
            in_class = True
        elif ch == "]" and in_class:
            in_class = False
        elif ch == "/" and not in_class:
            i += 1
            while i < n and text[i].isalpha():
                i += 1
            return i
        elif ch == "\n":
            return start + 1
        i += 1
    return n


def strip_comments_and_strings(text: str) -> tuple[str, str]:
    """Return ``(no_comments, cleaned)`` preserving exact line numbers and offsets.

    ``no_comments`` blanks ``//`` and ``/* */`` comments while leaving string
    literals intact (used for import/export specifier scanning). ``cleaned``
    additionally blanks string, template, and regex literals.
    """
    n = len(text)
    no_comments = list(text)
    cleaned = list(text)
    i = 0

    def blank(buf: list[str], start: int, end: int) -> None:
        for idx in range(start, min(end, n)):
            if buf[idx] != "\n":
                buf[idx] = " "

    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if ch == "/" and nxt == "/":
            end = text.find("\n", i)
            end = n if end == -1 else end
            blank(no_comments, i, end)
            blank(cleaned, i, end)
            i = end
        elif ch == "/" and nxt == "*":
            end = text.find("*/", i + 2)
            end = n if end == -1 else end + 2
            blank(no_comments, i, end)
            blank(cleaned, i, end)
            i = end
        elif ch in ("'", '"', "`"):
            end = _scan_quoted(text, i, ch)
            blank(cleaned, i, end)
            i = end
        elif ch == "/" and nxt not in ("/", "*") and _looks_like_regex_start(text, i):
            end = _scan_regex(text, i)
            if end > i + 1:
                blank(cleaned, i, end)
            i = end
        else:
            i += 1

    return "".join(no_comments), "".join(cleaned)


def _line_number_at(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def _extract_exports(cleaned: str) -> set[str]:
    exported: set[str] = set()
    for m in _EXPORT_LIST_RE.finditer(cleaned):
        for part in m.group("body").split(","):
            tok = re.sub(r"^type\s+", "", part.strip())
            tok = tok.split(" as ", 1)[0].strip()
            if tok and _IDENT_RE.fullmatch(tok):
                exported.add(tok)
    for m in _EXPORT_DEFAULT_ID_RE.finditer(cleaned):
        name = m.group("name")
        if name not in TS_KEYWORDS:
            exported.add(name)
    return exported


def _extract_imports(no_comments: str) -> list[ImportRecord]:
    imports: list[ImportRecord] = []
    seen: set[tuple[str, int, str]] = set()

    def add(target: str, line: int, kind: str) -> None:
        key = (target, line, kind)
        if key in seen or not target:
            return
        seen.add(key)
        imports.append(
            ImportRecord(
                target=target,
                names=(),
                line=line,
                is_relative=target.startswith("."),
                kind=kind,
            )
        )

    for m in _IMPORT_FROM_RE.finditer(no_comments):
        kind = "reexport" if m.group("kw") == "export" else "import"
        add(m.group("target"), _line_number_at(no_comments, m.start()), kind)
    for m in _SIDE_EFFECT_IMPORT_RE.finditer(no_comments):
        add(m.group("target"), _line_number_at(no_comments, m.start()), "import")
    for m in _DYN_IMPORT_RE.finditer(no_comments):
        add(m.group("target"), _line_number_at(no_comments, m.start()), "dynamic_import")

    imports.sort(key=lambda imp: (imp.line, imp.target))
    return imports


def _next_non_ws_char(line: str, pos: int) -> str:
    n = len(line)
    while pos < n and line[pos] in " \t":
        pos += 1
    return line[pos] if pos < n else ""


def _match_declaration(
    cline: str,
    raw_line: str,
    depth: int,
    scope_stack: list[tuple[str, str, int]],
    exported_names: set[str],
) -> tuple[str, str, str, bool, bool] | None:
    """Return ``(name, qualname, kind, exported, opens_block)`` for a declaration line."""
    parent_qual = scope_stack[-1][0] if scope_stack else ""
    parent_kind = scope_stack[-1][1] if scope_stack else ""

    def qual(name: str) -> str:
        return f"{parent_qual}.{name}" if parent_qual else name

    m = _CONST_ENUM_RE.match(cline)
    if m:
        name = m.group("name")
        return name, qual(name), "enum", bool(m.group("exp") or name in exported_names), True

    m = _TYPE_DECL_RE.match(cline)
    if m:
        name = m.group("name")
        kind = m.group("kind")
        return name, qual(name), kind, bool(m.group("exp") or name in exported_names), kind in ("class", "interface", "enum")

    m = _FN_DECL_RE.match(cline)
    if m:
        name = m.group("name")
        return name, qual(name), "function", bool(m.group("exp") or name in exported_names), True

    if depth == 0:
        m = _VAR_DECL_RE.match(cline)
        if m:
            name = m.group("name")
            if name not in TS_KEYWORDS:
                is_fn = "=>" in cline or bool(re.search(r"=\s*(?:async\s+)?function\b", cline))
                kind = "function" if is_fn else "const"
                return name, qual(name), kind, bool(m.group("exp") or name in exported_names), is_fn
    elif parent_kind == "class":
        m = _METHOD_DECL_RE.match(cline)
        if m:
            name = m.group("name")
            if name not in TS_KEYWORDS:
                return name, qual(name), "method", True, True

    # Arrow functions nested inside module/top-level consts or exported helpers are captured above;
    # keep top-level arrow detection focused and avoid noisy local variables.
    _ = raw_line
    return None


def parse_ts(
    rel_path: str, text: str
) -> tuple[list[SymbolRecord], list[ImportRecord], list[RefRecord]]:
    """Parse TS/TSX/JS source into declarations, imports, and attributed references."""
    _ = rel_path
    no_comments, cleaned = strip_comments_and_strings(text)
    raw_lines = text.splitlines()
    clean_lines = cleaned.splitlines()

    exported_names = _extract_exports(cleaned)
    imports = _extract_imports(no_comments)

    symbols: list[SymbolRecord] = []
    refs: list[RefRecord] = []
    seen_refs: set[tuple[str, int, str]] = set()
    def_sites: set[tuple[str, int]] = set()

    scope_stack: list[tuple[str, str, int]] = []  # (qualname, kind, open_brace_depth)
    pending_scope: tuple[str, str] | None = None
    in_import_block = False
    depth = 0

    for idx, cline in enumerate(clean_lines):
        lineno = idx + 1
        raw_line = raw_lines[idx] if idx < len(raw_lines) else cline
        stripped = cline.strip()
        if not stripped:
            continue

        if in_import_block:
            if ";" in cline or "}" in cline or _HAS_FROM_RE.search(stripped):
                in_import_block = False
            depth = max(0, depth + cline.count("{") - cline.count("}"))
            while scope_stack and depth < scope_stack[-1][2]:
                scope_stack.pop()
            continue

        decl = _match_declaration(cline, raw_line, depth, scope_stack, exported_names)
        if decl is not None:
            name, qualname, kind, exported, opens_block = decl
            def_sites.add((name, lineno))
            symbols.append(
                SymbolRecord(
                    name=name,
                    qualname=qualname,
                    kind=kind,
                    line=lineno,
                    end_line=lineno,
                    signature=_compact_sig(raw_line),
                    exported=exported,
                )
            )
            if opens_block:
                if "{" in cline:
                    scope_stack.append((qualname, kind, depth + 1))
                    pending_scope = None
                elif ";" not in cline:
                    pending_scope = (qualname, kind)
        elif pending_scope is not None:
            if "{" in cline:
                scope_stack.append((pending_scope[0], pending_scope[1], depth + 1))
                pending_scope = None
            elif ";" in cline:
                pending_scope = None

        enclosing = scope_stack[-1][0] if scope_stack else ""
        is_import_head = stripped.startswith("import ") or stripped == "import"
        is_export_reexport = bool(_EXPORT_REEXPORT_RE.match(stripped))
        has_from = bool(_HAS_FROM_RE.search(stripped))
        is_import_stmt = is_import_head or (is_export_reexport and has_from) or stripped.startswith("from ")
        if (is_import_head or is_export_reexport) and "{" in stripped and "}" not in stripped and ";" not in stripped:
            in_import_block = True
            is_import_stmt = True
        if not is_import_stmt:
            for m in _IDENT_RE.finditer(cline):
                tok = m.group(1)
                if len(tok) < 2 or tok in TS_KEYWORDS or (tok, lineno) in def_sites:
                    continue
                key = (tok, lineno, enclosing)
                if key in seen_refs:
                    continue
                seen_refs.add(key)
                ref_kind = "call" if _next_non_ws_char(cline, m.end(1)) == "(" else "ref"
                refs.append(RefRecord(name=tok, line=lineno, kind=ref_kind, enclosing=enclosing))

        depth = max(0, depth + cline.count("{") - cline.count("}"))
        while scope_stack and depth < scope_stack[-1][2]:
            scope_stack.pop()

    return symbols, imports, refs
