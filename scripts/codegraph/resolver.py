"""Import specifier resolution for Python and TypeScript/JavaScript files."""

from __future__ import annotations

import json
import os
import posixpath
import re
import tomllib
from pathlib import Path, PurePosixPath
from typing import Any

from scripts.codegraph.ts_parser import strip_comments_and_strings

_TS_EXTS: tuple[str, ...] = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
_JS_SWAP_EXTS: frozenset[str] = frozenset({".js", ".jsx", ".mjs", ".cjs"})


def _normalize_posix(path: str) -> str | None:
    norm = posixpath.normpath(path)
    if norm == ".." or norm.startswith("../"):
        return None
    return "" if norm == "." else norm


_NON_SOURCE_ROOT_DIRS: frozenset[str] = frozenset({
    "tests", "test", "evals", "skills", "optional-skills", "docs", "examples", "scripts",
})
_COMMON_PY_SOURCE_ROOTS: frozenset[str] = frozenset({
    "src", "backend", "app", "server", "lib", "python",
})
_PY_ROOT_MARKERS: frozenset[str] = frozenset({
    "pyproject.toml", "setup.py", "setup.cfg", "main.py", "app.py",
})


def _build_py_module_map(known_files: set[str], prefix: str = "") -> dict[str, str]:
    modules: dict[str, str] = {}
    strip_prefix = f"{prefix}/" if prefix else ""
    for rel in sorted(known_files):
        if not rel.endswith(".py"):
            continue
        if strip_prefix:
            if not rel.startswith(strip_prefix):
                continue
            sub_rel = rel[len(strip_prefix) :]
        else:
            sub_rel = rel
        no_ext = sub_rel[:-3]
        if no_ext.endswith("/__init__"):
            mod = no_ext[: -len("/__init__")].replace("/", ".")
            modules.setdefault(mod, rel)
        elif no_ext != "__init__":
            modules.setdefault(no_ext.replace("/", "."), rel)
    return modules


def _discover_py_source_roots(root: Path, known_files: set[str]) -> list[str]:
    """Discover non-root Python source roots (e.g. ``src/``, ``backend/``, pyproject pythonpath)."""
    roots: list[str] = []
    seen: set[str] = set()

    def add_root(rel_dir: str) -> None:
        norm = _normalize_posix(rel_dir.strip("/"))
        if norm and norm not in seen and f"{norm}/__init__.py" not in known_files:
            seen.add(norm)
            roots.append(norm)

    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        try:
            data = tomllib.loads(pyproject.read_text(encoding="utf-8-sig", errors="replace"))
            py_paths = ((data.get("tool") or {}).get("pytest") or {}).get("ini_options", {}).get("pythonpath")
            if isinstance(py_paths, str):
                add_root(py_paths)
            elif isinstance(py_paths, list):
                for entry in py_paths:
                    if isinstance(entry, str):
                        add_root(entry)
        except (OSError, tomllib.TOMLDecodeError):
            pass

    top_dirs: set[str] = set()
    subpkg_dirs: set[str] = set()
    for rel in known_files:
        if not rel.endswith(".py") or "/" not in rel:
            continue
        top = rel.split("/", 1)[0]
        if top in _NON_SOURCE_ROOT_DIRS:
            continue
        top_dirs.add(top)
        if rel.count("/") >= 2 and rel.endswith("/__init__.py"):
            subpkg_dirs.add(top)

    for top in sorted(top_dirs):
        if f"{top}/__init__.py" in known_files:
            continue
        has_marker = any(f"{top}/{marker}" in known_files or (root / top / marker).is_file() for marker in _PY_ROOT_MARKERS)
        if top in _COMMON_PY_SOURCE_ROOTS or (has_marker and top in subpkg_dirs):
            add_root(top)

    return roots


def _resolve_py_candidates(prefix: str, known_files: set[str]) -> str | None:
    if not prefix:
        cand = "__init__.py"
        return cand if cand in known_files else None
    for cand in (f"{prefix}.py", f"{prefix}/__init__.py"):
        if cand in known_files:
            return cand
    return None


def _resolve_from_module_map(
    target: str,
    names: list[str],
    imp_kind: str,
    py_modules: dict[str, str],
) -> list[str]:
    hits: list[str] = []
    unresolved_name = imp_kind != "from_import"
    if imp_kind == "from_import":
        for name in names:
            if name == "*":
                unresolved_name = True
                continue
            sub_mod = f"{target}.{name}" if target else name
            if sub_mod in py_modules:
                hits.append(py_modules[sub_mod])
            else:
                unresolved_name = True
    if unresolved_name and target in py_modules:
        hits.append(py_modules[target])
    return hits


def _resolve_relative_python_import(
    src_path: str,
    target: str,
    names: list[str],
    known_files: set[str],
) -> list[str]:
    dots = len(target) - len(target.lstrip("."))
    rest = target.lstrip(".")
    parts = list(PurePosixPath(src_path).parent.parts)
    up = dots - 1
    if up > len(parts):
        return []
    base_parts = parts[: len(parts) - up]
    rest_parts = [p for p in rest.split(".") if p] if rest else []
    mod_prefix = "/".join([*base_parts, *rest_parts])

    hits: list[str] = []
    unresolved_name = False
    for name in names:
        if name == "*":
            unresolved_name = True
            continue
        sub_prefix = f"{mod_prefix}/{name}" if mod_prefix else name
        hit = _resolve_py_candidates(sub_prefix, known_files)
        if hit:
            hits.append(hit)
        else:
            unresolved_name = True
    if mod_prefix and unresolved_name:
        hit = _resolve_py_candidates(mod_prefix, known_files)
        if hit:
            hits.append(hit)
    elif not hits and unresolved_name:
        hit = _resolve_py_candidates("/".join(base_parts), known_files)
        if hit:
            hits.append(hit)
    return hits


def _resolve_ancestor_python_import(
    src_path: str,
    target: str,
    names: list[str],
    imp_kind: str,
    known_files: set[str],
) -> list[str]:
    mod_rel = target.replace(".", "/")
    for parent in PurePosixPath(src_path).parent.parents:
        parent_str = parent.as_posix()
        if parent_str == ".":
            break
        hit = _resolve_py_candidates(f"{parent_str}/{mod_rel}", known_files)
        if hit:
            return [hit]
        if imp_kind == "from_import":
            sub_hits = [
                sub_hit
                for name in names
                if name != "*"
                and (sub_hit := _resolve_py_candidates(f"{parent_str}/{mod_rel}/{name}", known_files))
            ]
            if sub_hits:
                return sub_hits
    return []


def _resolve_python_import(
    src_path: str,
    target: str,
    names: list[str],
    is_relative: bool,
    imp_kind: str,
    known_files: set[str],
    py_modules: dict[str, str],
    sub_py_modules: list[dict[str, str]] | None = None,
) -> list[str]:
    if is_relative:
        hits = _resolve_relative_python_import(src_path, target, names, known_files)
    else:
        hits = _resolve_from_module_map(target, names, imp_kind, py_modules)
        if not hits:
            hits = _resolve_ancestor_python_import(src_path, target, names, imp_kind, known_files)
        if not hits and sub_py_modules:
            for sub_map in sub_py_modules:
                hits = _resolve_from_module_map(target, names, imp_kind, sub_map)
                if hits:
                    break

    return [p for p in dict.fromkeys(hits) if p != src_path]


def _probe_ts_target(base_rel: str, known_files: set[str]) -> str | None:
    norm = _normalize_posix(base_rel)
    if norm is None or not norm:
        return None
    if norm in known_files:
        return norm
    stem, ext = posixpath.splitext(norm)
    if ext.lower() in _JS_SWAP_EXTS:
        for alt_ext in _TS_EXTS:
            cand = stem + alt_ext
            if cand in known_files:
                return cand
    if not ext or ext.lower() not in _TS_EXTS:
        for alt_ext in _TS_EXTS:
            cand = norm + alt_ext
            if cand in known_files:
                return cand
    for alt_ext in _TS_EXTS:
        cand = f"{norm}/index{alt_ext}"
        if cand in known_files:
            return cand
    return None


def _load_tsconfig_aliases(
    root: Path, files: dict[str, dict[str, Any]]
) -> list[tuple[str, dict[str, list[str]]]]:
    """Discover ``compilerOptions.paths`` from tsconfig files near TS/JS sources."""
    candidate_dirs: set[Path] = set()
    resolved_root = root.resolve()
    for rel, fdata in files.items():
        if fdata.get("l") not in ("ts", "js"):
            continue
        cur = (resolved_root / rel).parent
        while cur == resolved_root or resolved_root in cur.parents:
            candidate_dirs.add(cur)
            if cur == resolved_root:
                break
            cur = cur.parent

    aliases: list[tuple[str, dict[str, list[str]]]] = []
    for cfg_dir in sorted(candidate_dirs):
        for name in ("tsconfig.app.json", "tsconfig.json"):
            cfg_path = cfg_dir / name
            if not cfg_path.is_file():
                continue
            try:
                raw = cfg_path.read_text(encoding="utf-8-sig", errors="replace")
                no_comments, _ = strip_comments_and_strings(raw)
                cleaned_json = re.sub(r",(\s*[}\]])", r"\1", no_comments)
                data = json.loads(cleaned_json)
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(data, dict):
                continue
            comp = data.get("compilerOptions")
            if not isinstance(comp, dict):
                continue
            raw_paths = comp.get("paths")
            if not isinstance(raw_paths, dict) or not raw_paths:
                continue
            base_url = comp.get("baseUrl") or "."
            base_dir = (cfg_dir / str(base_url)).resolve()
            try:
                base_rel = base_dir.relative_to(resolved_root).as_posix()
            except ValueError:
                continue
            if base_rel == ".":
                base_rel = ""
            cfg_rel = cfg_dir.relative_to(resolved_root).as_posix()
            cfg_prefix = "" if cfg_rel == "." else cfg_rel
            mapped: dict[str, list[str]] = {}
            for pat, targets in raw_paths.items():
                if not isinstance(pat, str) or not isinstance(targets, list):
                    continue
                resolved_targets: list[str] = []
                for tgt in targets:
                    if not isinstance(tgt, str):
                        continue
                    joined = posixpath.normpath(
                        os.path.join(base_rel, tgt).replace("\\", "/")
                    )
                    if not joined.startswith(".."):
                        resolved_targets.append(joined)
                if resolved_targets:
                    mapped[pat] = resolved_targets
            if mapped:
                aliases.append((cfg_prefix, mapped))
                break

    aliases.sort(key=lambda item: len(item[0]), reverse=True)
    return aliases


def _resolve_ts_alias(
    src_path: str,
    specifier: str,
    known_files: set[str],
    tsconfig_aliases: list[tuple[str, dict[str, list[str]]]],
) -> str | None:
    for cfg_prefix, path_map in tsconfig_aliases:
        if cfg_prefix and not (src_path == cfg_prefix or src_path.startswith(cfg_prefix + "/")):
            continue
        for pat, targets in path_map.items():
            if "*" in pat:
                pre, post = pat.split("*", 1)
                if specifier.startswith(pre) and specifier.endswith(post):
                    mid = specifier[len(pre) : len(specifier) - len(post) if post else None]
                    for tgt in targets:
                        expanded = tgt.replace("*", mid)
                        hit = _probe_ts_target(expanded, known_files)
                        if hit:
                            return hit
            elif specifier == pat:
                for tgt in targets:
                    hit = _probe_ts_target(tgt, known_files)
                    if hit:
                        return hit
    return None


def _resolve_ts_import(
    src_path: str,
    target: str,
    known_files: set[str],
    tsconfig_aliases: list[tuple[str, dict[str, list[str]]]],
) -> list[str]:
    if target.startswith("."):
        src_dir = PurePosixPath(src_path).parent.as_posix()
        joined = target if src_dir == "." else f"{src_dir}/{target}"
        hit = _probe_ts_target(joined, known_files)
        return [hit] if hit and hit != src_path else []
    hit = _resolve_ts_alias(src_path, target, known_files, tsconfig_aliases)
    return [hit] if hit and hit != src_path else []


def resolve_all_imports(root: Path, files: dict[str, dict[str, Any]]) -> None:
    """Resolve internal repo imports in-place across compact file entries."""
    known_files = set(files.keys())
    py_modules = _build_py_module_map(known_files)
    sub_roots = _discover_py_source_roots(root, known_files)
    sub_py_modules = [_build_py_module_map(known_files, prefix=sr) for sr in sub_roots]
    tsconfig_aliases = _load_tsconfig_aliases(root, files)

    for rel, fdata in files.items():
        imports = fdata.get("i")
        if not imports:
            continue
        lang = fdata.get("l")
        for row in imports:
            target, names, _line, is_rel, imp_kind, _resolved = row
            if lang == "py":
                row[5] = _resolve_python_import(
                    rel,
                    target,
                    names,
                    bool(is_rel),
                    imp_kind,
                    known_files,
                    py_modules,
                    sub_py_modules,
                )
            else:
                row[5] = _resolve_ts_import(rel, target, known_files, tsconfig_aliases)
