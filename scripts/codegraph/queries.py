"""Query functions for CodeGraph symbol, reference, and dependency lookups."""

from __future__ import annotations

import json
import sqlite3
import zlib
from array import array
from pathlib import Path, PurePosixPath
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


def _symbol_sort_key(lower_name: str):
    return lambda item: (
        0 if item["name"].lower() == lower_name else 1,
        0 if item["exported"] else 1,
        item["path"],
        item["line"],
    )


def _row_to_symbol(row: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "path": row[0],
        "name": row[1],
        "qualname": row[2],
        "kind": row[3],
        "line": int(row[4]),
        "end_line": int(row[5]),
        "signature": row[6],
        "exported": bool(row[7]),
    }


def query_symbol_db(
    index_path: Path,
    name: str,
    *,
    kind: str | None = None,
    prefix: bool = False,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Query symbol definitions directly from a CodeGraph SQLite index."""
    lower_name = name.lower()
    kind_clause = " AND s.kind = ?" if kind else ""
    kind_params: tuple[Any, ...] = (kind,) if kind else ()
    base_sql = (
        "SELECT f.path, s.name, s.qualname, s.kind, s.line, s.end_line, s.signature, s.exported "
        "FROM symbols s JOIN files f ON f.id = s.file_id WHERE "
    )

    conn = sqlite3.connect(f"file:{index_path}?mode=ro", uri=True)
    try:
        if prefix:
            n_len = len(name)
            rows = conn.execute(
                f"{base_sql}(substr(s.name, 1, ?) = ? OR substr(s.qualname, 1, ?) = ?){kind_clause}",
                (n_len, name, n_len, name, *kind_params),
            ).fetchall()
        else:
            rows = conn.execute(
                f"{base_sql}(s.name = ? OR s.qualname = ?){kind_clause}",
                (name, name, *kind_params),
            ).fetchall()
            if not rows:
                rows = conn.execute(
                    f"{base_sql}(instr(lower(s.name), ?) > 0 OR instr(lower(s.qualname), ?) > 0){kind_clause}",
                    (lower_name, lower_name, *kind_params),
                ).fetchall()
    finally:
        conn.close()

    results = [_row_to_symbol(row) for row in rows]
    results.sort(key=_symbol_sort_key(lower_name))
    return results[:limit]


def query_refs_db(
    index_path: Path,
    name: str,
    *,
    calls_only: bool = False,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Query reference sites directly from a CodeGraph SQLite index."""
    conn = sqlite3.connect(f"file:{index_path}?mode=ro", uri=True)
    try:
        posting = conn.execute("SELECT file_ids FROM ref_files WHERE name = ?", (name,)).fetchone()
        if posting is None or not posting[0]:
            return []

        file_ids = array("I")
        file_ids.frombytes(zlib.decompress(posting[0]))
        if not file_ids:
            return []

        conn.execute("CREATE TEMP TABLE _q_ids (id INTEGER PRIMARY KEY)")
        conn.executemany("INSERT OR IGNORE INTO _q_ids (id) VALUES (?)", ((fid,) for fid in file_ids))

        hits: list[dict[str, Any]] = []
        cursor = conn.execute(
            "SELECT f.path, f.scopes_blob, f.refs_blob "
            "FROM files f JOIN _q_ids q ON q.id = f.id ORDER BY f.path"
        )
        for rel_path, sc_blob, r_blob in cursor:
            if not r_blob:
                continue
            scopes = json.loads(zlib.decompress(sc_blob).decode("utf-8")) if sc_blob else []
            raw_refs = json.loads(zlib.decompress(r_blob).decode("utf-8"))
            file_hits: list[dict[str, Any]] = []
            for row in raw_refs:
                ref_name, line, raw_kind, raw_scope = row
                if ref_name != name:
                    continue
                ref_kind = _REF_KINDS[raw_kind] if isinstance(raw_kind, int) else str(raw_kind)
                if calls_only and ref_kind != "call":
                    continue
                enclosing = str(scopes[raw_scope]) if isinstance(raw_scope, int) else str(raw_scope)
                file_hits.append(
                    {
                        "path": rel_path,
                        "name": ref_name,
                        "line": line,
                        "kind": ref_kind,
                        "enclosing": enclosing,
                    }
                )
            file_hits.sort(key=lambda item: (item["line"], item["enclosing"]))
            hits.extend(file_hits)
            if len(hits) >= limit:
                break
        return hits[:limit]
    finally:
        conn.close()


def query_deps_db(index_path: Path, file_query: str) -> dict[str, Any]:
    """Query imports, dependencies, and reverse dependents directly from SQLite."""
    norm = file_query.replace("\\", "/").lstrip("./")
    conn = sqlite3.connect(f"file:{index_path}?mode=ro", uri=True)
    try:
        exact = conn.execute(
            "SELECT id, path, lang, parse_error FROM files WHERE path = ?",
            (norm,),
        ).fetchone()
        if exact is not None:
            fid, target, lang, parse_err = exact
        else:
            matches = sorted(
                (
                    row
                    for row in conn.execute("SELECT id, path, lang, parse_error FROM files")
                    if row[1].endswith("/" + norm) or PurePosixPath(row[1]).name == norm
                ),
                key=lambda row: row[1],
            )
            if len(matches) == 1:
                fid, target, lang, parse_err = matches[0]
            elif len(matches) > 1:
                return {
                    "file": norm,
                    "error": "ambiguous",
                    "matches": [row[1] for row in matches],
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

        imports: list[dict[str, Any]] = []
        internal_deps: set[str] = set()
        for imp_target, names_json, line, is_rel, imp_kind, resolved_json in conn.execute(
            "SELECT target, names_json, line, is_relative, kind, resolved_json "
            "FROM imports WHERE file_id = ? ORDER BY line, id",
            (fid,),
        ):
            resolved = json.loads(resolved_json)
            imports.append(
                {
                    "target": imp_target,
                    "names": json.loads(names_json),
                    "line": int(line),
                    "is_relative": bool(is_rel),
                    "kind": imp_kind,
                    "resolved": resolved,
                }
            )
            internal_deps.update(resolved)

        dependents = [
            row[0]
            for row in conn.execute(
                "SELECT DISTINCT f.path FROM import_edges e "
                "JOIN files f ON f.id = e.src_file_id "
                "WHERE e.dst_path = ? AND f.path != ? ORDER BY f.path",
                (target, target),
            )
        ]
        return {
            "file": target,
            "lang": lang,
            "parse_error": parse_err,
            "imports": imports,
            "dependencies": sorted(internal_deps),
            "dependents": dependents,
        }
    finally:
        conn.close()
