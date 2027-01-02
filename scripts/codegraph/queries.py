"""Query functions for CodeGraph symbol, reference, and dependency lookups."""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Any


def query_symbol(
    index_data: dict[str, Any],
    name: str,
    *,
    kind: str | None = None,
    prefix: bool = False,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Look up symbol definitions by exact name, prefix, or case-insensitive substring."""
    raw_files = index_data.get("files") or {}
    exact_hits: list[dict[str, Any]] = []
    fuzzy_hits: list[dict[str, Any]] = []
    lower_name = name.lower()

    for rel_path, fdata in raw_files.items():
        for row in fdata.get("s", ()):
            sym_name, qualname, sym_kind, line, end_line, sig, exported = row
            if kind and sym_kind != kind:
                continue
            item = {
                "path": rel_path,
                "name": sym_name,
                "qualname": qualname,
                "kind": sym_kind,
                "line": line,
                "end_line": end_line,
                "signature": sig,
                "exported": bool(exported),
            }
            if prefix:
                if sym_name.startswith(name) or qualname.startswith(name):
                    exact_hits.append(item)
            elif sym_name == name or qualname == name:
                exact_hits.append(item)
            elif lower_name in sym_name.lower() or lower_name in qualname.lower():
                fuzzy_hits.append(item)

    results = exact_hits if (prefix or exact_hits) else fuzzy_hits
    results.sort(
        key=lambda item: (
            0 if item["name"].lower() == lower_name else 1,
            0 if item["exported"] else 1,
            item["path"],
            item["line"],
        )
    )
    return results[:limit]


_REF_KINDS: tuple[str, ...] = ("call", "ref")


def query_refs(
    index_data: dict[str, Any],
    name: str,
    *,
    calls_only: bool = False,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Find reference sites for *name*, attributed to their enclosing definition."""
    raw_files = index_data.get("files") or {}
    hits: list[dict[str, Any]] = []
    for rel_path, fdata in raw_files.items():
        scopes = fdata.get("sc") or ()
        for row in fdata.get("r", ()):
            ref_name, line, raw_kind, raw_scope = row
            if ref_name != name:
                continue
            ref_kind = _REF_KINDS[raw_kind] if isinstance(raw_kind, int) else str(raw_kind)
            if calls_only and ref_kind != "call":
                continue
            enclosing = str(scopes[raw_scope]) if isinstance(raw_scope, int) else str(raw_scope)
            hits.append(
                {
                    "path": rel_path,
                    "name": ref_name,
                    "line": line,
                    "kind": ref_kind,
                    "enclosing": enclosing,
                }
            )
    hits.sort(key=lambda item: (item["path"], item["line"], item["enclosing"]))
    return hits[:limit]


def query_deps(index_data: dict[str, Any], file_query: str) -> dict[str, Any]:
    """Return imports, resolved internal dependencies, and reverse dependents for a file."""
    raw_files = index_data.get("files") or {}
    norm = file_query.replace("\\", "/").lstrip("./")

    if norm in raw_files:
        target = norm
    else:
        matches = sorted(
            p for p in raw_files if p.endswith("/" + norm) or PurePosixPath(p).name == norm
        )
        if len(matches) == 1:
            target = matches[0]
        elif len(matches) > 1:
            return {
                "file": norm,
                "error": "ambiguous",
                "matches": matches,
                "imports": [],
                "dependencies": [],
                "dependents": [],
            }
        else:
            return {
                "file": norm,
                "error": "not_found",
                "matches": [],
                "imports": [],
                "dependencies": [],
                "dependents": [],
            }

    fdata = raw_files[target]
    imports: list[dict[str, Any]] = []
    internal_deps: set[str] = set()
    for row in fdata.get("i", ()):
        imp_target, names, line, is_rel, imp_kind, resolved = row
        imports.append(
            {
                "target": imp_target,
                "names": list(names),
                "line": line,
                "is_relative": bool(is_rel),
                "kind": imp_kind,
                "resolved": list(resolved),
            }
        )
        internal_deps.update(resolved)

    dependents: set[str] = set()
    for other_path, other_data in raw_files.items():
        if other_path == target:
            continue
        for row in other_data.get("i", ()):
            if target in row[5]:
                dependents.add(other_path)
                break

    return {
        "file": target,
        "lang": fdata.get("l", ""),
        "parse_error": fdata.get("e"),
        "imports": imports,
        "dependencies": sorted(internal_deps),
        "dependents": sorted(dependents),
    }
