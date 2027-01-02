"""Import specifier resolution for Python and TypeScript/JavaScript files."""

from __future__ import annotations

import json
import os
import posixpath
import re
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


def _build_py_module_map(known_files: set[str]) -> dict[str, str]:
    modules: dict[str, str] = {}
    for rel in sorted(known_files):
        if not rel.endswith(".py"):
            continue
        no_ext = rel[:-3]
        if no_ext.endswith("/__init__"):
            mod = no_ext[: -len("/__init__")].replace("/", ".")
            modules.setdefault(mod, rel)
        elif no_ext != "__init__":
            modules.setdefault(no_ext.replace("/", "."), rel)
    return modules


def _resolve_py_candidates(prefix: str, known_files: set[str]) -> str | None:
    if not prefix:
        cand = "__init__.py"
        return cand if cand in known_files else None
    for cand in (f"{prefix}.py", f"{prefix}/__init__.py"):
        if cand in known_files:
            return cand
    return None


def _resolve_python_import(
    src_path: str,
    target: str,
    names: list[str],
    is_relative: bool,
    imp_kind: str,
    known_files: set[str],
    py_modules: dict[str, str],
) -> list[str]:
    hits: list[str] = []
    if is_relative:
        dots = len(target) - len(target.lstrip("."))
        rest = target.lstrip(".")
        parts = list(PurePosixPath(src_path).parent.parts)
        up = dots - 1
        if up > len(parts):
            return []
        base_parts = parts[: len(parts) - up]
        rest_parts = [p for p in rest.split(".") if p] if rest else []
        mod_prefix = "/".join([*base_parts, *rest_parts])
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
    else:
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
        elif not hits:
            src_dir = PurePosixPath(src_path).parent.as_posix()
            mod_rel = target.replace(".", "/")
            prefix = f"{src_dir}/{mod_rel}" if src_dir != "." else mod_rel
            hit = _resolve_py_candidates(prefix, known_files)
            if hit:
                hits.append(hit)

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
                    rel, target, names, bool(is_rel), imp_kind, known_files, py_modules
                )
            else:
                row[5] = _resolve_ts_import(rel, target, known_files, tsconfig_aliases)
