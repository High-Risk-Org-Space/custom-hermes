"""Incremental SQLite index storage and streaming build orchestration."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import time
import zlib
from array import array
from collections import defaultdict
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any

from scripts.codegraph.discovery import discover_source_files
from scripts.codegraph.models import SCHEMA_VERSION, BuildStats, FileEntry
from scripts.codegraph.py_parser import parse_python
from scripts.codegraph.resolver import resolve_all_imports
from scripts.codegraph.ts_parser import parse_ts

DEFAULT_INDEX_REL = Path(".codegraph") / "index.db"
DB_SCHEMA_VERSION = "2"
_SQLITE_MAGIC = b"SQLite format 3\x00"

_DDL = """
CREATE TABLE meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE files (
    id INTEGER PRIMARY KEY,
    path TEXT UNIQUE NOT NULL,
    lang TEXT NOT NULL,
    mtime_ns INTEGER NOT NULL,
    size INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    parse_error TEXT,
    scopes_blob BLOB NOT NULL,
    refs_blob BLOB NOT NULL,
    refs_count INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE symbols (
    file_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    qualname TEXT NOT NULL,
    kind TEXT NOT NULL,
    line INTEGER NOT NULL,
    end_line INTEGER NOT NULL,
    signature TEXT NOT NULL,
    exported INTEGER NOT NULL
);
CREATE TABLE imports (
    id INTEGER PRIMARY KEY,
    file_id INTEGER NOT NULL,
    target TEXT NOT NULL,
    names_json TEXT NOT NULL,
    line INTEGER NOT NULL,
    is_relative INTEGER NOT NULL,
    kind TEXT NOT NULL,
    resolved_json TEXT NOT NULL
);
CREATE TABLE import_edges (
    src_file_id INTEGER NOT NULL,
    dst_path TEXT NOT NULL
);
CREATE TABLE ref_files (
    name TEXT PRIMARY KEY,
    file_ids BLOB NOT NULL
) WITHOUT ROWID;
"""

_INDEXES = """
CREATE INDEX idx_symbols_file ON symbols(file_id);
CREATE INDEX idx_symbols_name ON symbols(name);
CREATE INDEX idx_symbols_qualname ON symbols(qualname);
CREATE INDEX idx_imports_file ON imports(file_id);
CREATE INDEX idx_import_edges_src ON import_edges(src_file_id);
CREATE INDEX idx_import_edges_dst ON import_edges(dst_path);
"""


def is_sqlite_index(index_path: Path) -> bool:
    """Return True when *index_path* exists and begins with the SQLite file header."""
    if not index_path.is_file():
        return False
    try:
        with index_path.open("rb") as fh:
            return fh.read(len(_SQLITE_MAGIC)) == _SQLITE_MAGIC
    except OSError:
        return False


def _compress_json(obj: Any) -> bytes:
    if not obj:
        return b""
    raw = json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return zlib.compress(raw, 1)


def _decompress_json(blob: bytes, default: Any) -> Any:
    if not blob:
        return default
    return json.loads(zlib.decompress(blob).decode("utf-8"))


def _encode_ids(ids: list[int] | array[int]) -> bytes:
    arr = ids if isinstance(ids, array) else array("I", ids)
    return zlib.compress(arr.tobytes(), 1)


def _decode_ids(blob: bytes) -> array[int]:
    arr = array("I")
    if blob:
        arr.frombytes(zlib.decompress(blob))
    return arr


def _load_sqlite_as_dict(index_path: Path) -> dict[str, Any]:
    conn = sqlite3.connect(f"file:{index_path}?mode=ro", uri=True)
    try:
        meta = dict(conn.execute("SELECT key, value FROM meta").fetchall())
        if meta.get("db_schema_version") != DB_SCHEMA_VERSION:
            raise ValueError(f"Unsupported CodeGraph DB schema in {index_path}")

        files: dict[str, dict[str, Any]] = {}
        id_to_path: dict[int, str] = {}
        for fid, rel, lang, mtime_ns, size, digest, parse_err, sc_blob, r_blob in conn.execute(
            "SELECT id, path, lang, mtime_ns, size, sha256, parse_error, scopes_blob, refs_blob "
            "FROM files ORDER BY path"
        ):
            id_to_path[fid] = rel
            entry: dict[str, Any] = {
                "l": lang,
                "m": mtime_ns,
                "z": size,
                "h": digest,
                "s": [],
                "i": [],
                "sc": _decompress_json(sc_blob, []),
                "r": _decompress_json(r_blob, []),
            }
            if parse_err is not None:
                entry["e"] = parse_err
            files[rel] = entry

        for fid, name, qualname, kind, line, end_line, sig, exported in conn.execute(
            "SELECT file_id, name, qualname, kind, line, end_line, signature, exported "
            "FROM symbols ORDER BY file_id, line, name"
        ):
            rel = id_to_path.get(fid)
            if rel is not None:
                files[rel]["s"].append([name, qualname, kind, line, end_line, sig, exported])

        for fid, target, names_json, line, is_rel, kind, resolved_json in conn.execute(
            "SELECT file_id, target, names_json, line, is_relative, kind, resolved_json "
            "FROM imports ORDER BY file_id, line, id"
        ):
            rel = id_to_path.get(fid)
            if rel is not None:
                files[rel]["i"].append(
                    [target, json.loads(names_json), line, is_rel, kind, json.loads(resolved_json)]
                )

        return {
            "schema_version": SCHEMA_VERSION,
            "generated_at": meta.get("generated_at", ""),
            "files": files,
        }
    finally:
        conn.close()


def load_index(index_path: Path) -> dict[str, Any]:
    """Load a SQLite or legacy JSON index into the canonical dict payload."""
    if is_sqlite_index(index_path):
        return _load_sqlite_as_dict(index_path)
    raw = index_path.read_text(encoding="utf-8-sig")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError(f"Invalid index format in {index_path}: expected JSON object")
    return data


def _parse_source(rel: str, lang: str, raw_bytes: bytes, mtime_ns: int, size: int, digest: str) -> FileEntry:
    text = raw_bytes.decode("utf-8-sig", errors="replace")
    if lang == "py":
        symbols, imports, refs, parse_error = parse_python(rel, text)
    else:
        symbols, imports, refs = parse_ts(rel, text)
        parse_error = None
    return FileEntry(
        path=rel,
        lang=lang,
        mtime_ns=mtime_ns,
        size=size,
        sha256=digest,
        symbols=tuple(symbols),
        imports=tuple(imports),
        refs=tuple(refs),
        parse_error=parse_error,
    )


def _insert_file_payload(
    conn: sqlite3.Connection,
    entry: FileEntry,
    compact: dict[str, Any],
    *,
    file_id: int | None = None,
) -> int:
    sc_blob = _compress_json(compact["sc"])
    r_blob = _compress_json(compact["r"])
    refs_count = len(compact["r"])
    if file_id is None:
        cur = conn.execute(
            "INSERT INTO files (path, lang, mtime_ns, size, sha256, parse_error, scopes_blob, refs_blob, refs_count) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                entry.path,
                entry.lang,
                entry.mtime_ns,
                entry.size,
                entry.sha256,
                entry.parse_error,
                sc_blob,
                r_blob,
                refs_count,
            ),
        )
        fid = int(cur.lastrowid)
    else:
        conn.execute(
            "UPDATE files SET lang=?, mtime_ns=?, size=?, sha256=?, parse_error=?, "
            "scopes_blob=?, refs_blob=?, refs_count=? WHERE id=?",
            (
                entry.lang,
                entry.mtime_ns,
                entry.size,
                entry.sha256,
                entry.parse_error,
                sc_blob,
                r_blob,
                refs_count,
                file_id,
            ),
        )
        fid = file_id

    if compact["s"]:
        conn.executemany(
            "INSERT INTO symbols (file_id, name, qualname, kind, line, end_line, signature, exported) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [(fid, *row) for row in compact["s"]],
        )
    return fid


def _write_imports_and_edges(
    conn: sqlite3.Connection,
    resolved_root: Path,
    import_entries: dict[str, dict[str, Any]],
    path_to_id: dict[str, int],
) -> None:
    resolve_all_imports(resolved_root, import_entries)
    conn.execute("DELETE FROM imports")
    conn.execute("DELETE FROM import_edges")

    imp_rows: list[tuple[int, str, str, int, int, str, str]] = []
    edge_rows: list[tuple[int, str]] = []
    for rel, fdata in import_entries.items():
        fid = path_to_id[rel]
        for target, names, line, is_rel, kind, resolved in fdata["i"]:
            imp_rows.append(
                (
                    fid,
                    target,
                    json.dumps(names, separators=(",", ":"), ensure_ascii=False),
                    line,
                    is_rel,
                    kind,
                    json.dumps(resolved, separators=(",", ":"), ensure_ascii=False),
                )
            )
            for dst in resolved:
                edge_rows.append((fid, dst))

    if imp_rows:
        conn.executemany(
            "INSERT INTO imports (file_id, target, names_json, line, is_relative, kind, resolved_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            imp_rows,
        )
    if edge_rows:
        conn.executemany(
            "INSERT INTO import_edges (src_file_id, dst_path) VALUES (?, ?)",
            edge_rows,
        )


def _query_build_stats(
    conn: sqlite3.Connection,
    index_path: Path,
    *,
    full: bool,
    scanned: int,
    parsed: int,
    skipped: int,
    touched_only: int,
    removed: int,
    t0: float,
) -> BuildStats:
    files_total, refs_total, errors = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(refs_count), 0), "
        "COALESCE(SUM(CASE WHEN parse_error IS NOT NULL THEN 1 ELSE 0 END), 0) FROM files"
    ).fetchone()
    symbols_total = conn.execute("SELECT COUNT(*) FROM symbols").fetchone()[0]
    imports_total, resolved_imports = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(CASE WHEN resolved_json != '[]' THEN 1 ELSE 0 END), 0) FROM imports"
    ).fetchone()
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    index_bytes = index_path.stat().st_size if index_path.exists() else 0

    return BuildStats(
        index_path=str(index_path),
        elapsed_ms=elapsed_ms,
        index_bytes=index_bytes,
        full=full,
        scanned=scanned,
        parsed=parsed,
        skipped=skipped,
        touched_only=touched_only,
        removed=removed,
        errors=int(errors),
        files_total=int(files_total),
        symbols_total=int(symbols_total),
        imports_total=int(imports_total),
        resolved_imports=int(resolved_imports),
        refs_total=int(refs_total),
    )


def _cold_build_sqlite(
    resolved_root: Path,
    index_path: Path,
    discovered: list[tuple[str, Path, str]],
    *,
    full: bool,
    t0: float,
) -> BuildStats:
    index_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".index-", suffix=".tmp", dir=str(index_path.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)

    try:
        conn = sqlite3.connect(tmp_path)
        try:
            conn.executescript(
                "PRAGMA journal_mode = OFF; PRAGMA synchronous = OFF; PRAGMA temp_store = MEMORY;"
            )
            conn.executescript(_DDL)
            now_str = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            conn.executemany(
                "INSERT INTO meta (key, value) VALUES (?, ?)",
                [
                    ("db_schema_version", DB_SCHEMA_VERSION),
                    ("schema_version", str(SCHEMA_VERSION)),
                    ("generated_at", now_str),
                ],
            )

            import_entries: dict[str, dict[str, Any]] = {}
            path_to_id: dict[str, int] = {}
            ref_postings: dict[str, array[int]] = defaultdict(lambda: array("I"))
            scanned = 0
            parsed = 0

            for rel, abs_path, lang in discovered:
                scanned += 1
                try:
                    st = abs_path.stat()
                    raw_bytes = abs_path.read_bytes()
                except OSError:
                    continue
                digest = sha256(raw_bytes).hexdigest()
                entry = _parse_source(rel, lang, raw_bytes, st.st_mtime_ns, st.st_size, digest)
                compact = entry.to_compact()
                fid = _insert_file_payload(conn, entry, compact)
                path_to_id[rel] = fid
                import_entries[rel] = {"l": lang, "i": compact["i"]}
                for ref_name in {ref.name for ref in entry.refs}:
                    ref_postings[ref_name].append(fid)
                parsed += 1

            _write_imports_and_edges(conn, resolved_root, import_entries, path_to_id)
            import_entries.clear()

            conn.executemany(
                "INSERT INTO ref_files (name, file_ids) VALUES (?, ?)",
                ((name, _encode_ids(arr)) for name, arr in ref_postings.items()),
            )
            ref_postings.clear()
            conn.executescript(_INDEXES)
            conn.commit()
            stats = _query_build_stats(
                conn,
                index_path,
                full=full,
                scanned=scanned,
                parsed=parsed,
                skipped=0,
                touched_only=0,
                removed=0,
                t0=t0,
            )
        finally:
            conn.close()

        os.replace(tmp_path, index_path)
        for suffix in ("-wal", "-shm", "-journal"):
            Path(f"{index_path}{suffix}").unlink(missing_ok=True)
        return BuildStats(
            index_path=stats.index_path,
            elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            index_bytes=index_path.stat().st_size if index_path.exists() else 0,
            full=stats.full,
            scanned=stats.scanned,
            parsed=stats.parsed,
            skipped=stats.skipped,
            touched_only=stats.touched_only,
            removed=stats.removed,
            errors=stats.errors,
            files_total=stats.files_total,
            symbols_total=stats.symbols_total,
            imports_total=stats.imports_total,
            resolved_imports=stats.resolved_imports,
            refs_total=stats.refs_total,
        )
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _has_valid_v2_schema(conn: sqlite3.Connection) -> bool:
    try:
        row = conn.execute(
            "SELECT value FROM meta WHERE key = 'db_schema_version'"
        ).fetchone()
        return row is not None and row[0] == DB_SCHEMA_VERSION
    except sqlite3.Error:
        return False


def _update_ref_postings(
    conn: sqlite3.Connection,
    removed_postings: dict[str, set[int]],
    added_postings: dict[str, set[int]],
) -> None:
    affected = set(removed_postings) | set(added_postings)
    if not affected:
        return
    for name in affected:
        row = conn.execute("SELECT file_ids FROM ref_files WHERE name = ?", (name,)).fetchone()
        cur_ids = set(_decode_ids(row[0])) if row is not None else set()
        if name in removed_postings:
            cur_ids -= removed_postings[name]
        if name in added_postings:
            cur_ids |= added_postings[name]
        if cur_ids:
            conn.execute(
                "INSERT OR REPLACE INTO ref_files (name, file_ids) VALUES (?, ?)",
                (name, _encode_ids(sorted(cur_ids))),
            )
        else:
            conn.execute("DELETE FROM ref_files WHERE name = ?", (name,))


def _incremental_build_sqlite(
    resolved_root: Path,
    index_path: Path,
    discovered: list[tuple[str, Path, str]],
    *,
    t0: float,
) -> BuildStats | None:
    conn = sqlite3.connect(index_path)
    try:
        if not _has_valid_v2_schema(conn):
            return None

        conn.execute("PRAGMA temp_store = MEMORY")
        existing = {
            path: (fid, lang, mtime_ns, size, digest)
            for fid, path, lang, mtime_ns, size, digest in conn.execute(
                "SELECT id, path, lang, mtime_ns, size, sha256 FROM files"
            )
        }

        seen_paths: set[str] = set()
        touched_updates: list[tuple[int, int, int]] = []
        to_parse: list[tuple[str, str, bytes, int, int, str, int | None]] = []
        scanned = 0
        skipped = 0
        touched_only = 0

        for rel, abs_path, lang in discovered:
            scanned += 1
            seen_paths.add(rel)
            try:
                st = abs_path.stat()
            except OSError:
                continue

            prev = existing.get(rel)
            if prev is not None and prev[1] == lang and prev[2] == st.st_mtime_ns and prev[3] == st.st_size:
                skipped += 1
                continue

            try:
                raw_bytes = abs_path.read_bytes()
            except OSError:
                continue
            digest = sha256(raw_bytes).hexdigest()
            if prev is not None and prev[1] == lang and prev[4] == digest:
                touched_updates.append((st.st_mtime_ns, st.st_size, prev[0]))
                skipped += 1
                touched_only += 1
                continue

            to_parse.append((rel, lang, raw_bytes, st.st_mtime_ns, st.st_size, digest, prev[0] if prev else None))

        removed_fids = [prev[0] for path, prev in existing.items() if path not in seen_paths]
        parsed = len(to_parse)
        removed = len(removed_fids)

        if parsed == 0 and removed == 0:
            if touched_updates:
                conn.executemany("UPDATE files SET mtime_ns = ?, size = ? WHERE id = ?", touched_updates)
                conn.commit()
            return _query_build_stats(
                conn,
                index_path,
                full=False,
                scanned=scanned,
                parsed=0,
                skipped=skipped,
                touched_only=touched_only,
                removed=0,
                t0=t0,
            )

        if touched_updates:
            conn.executemany("UPDATE files SET mtime_ns = ?, size = ? WHERE id = ?", touched_updates)

        stale_fids = list(removed_fids)
        stale_fids.extend(item[6] for item in to_parse if item[6] is not None)
        removed_postings: dict[str, set[int]] = defaultdict(set)
        for fid in stale_fids:
            row = conn.execute("SELECT refs_blob FROM files WHERE id = ?", (fid,)).fetchone()
            if row is not None and row[0]:
                for ref_row in _decompress_json(row[0], []):
                    removed_postings[str(ref_row[0])].add(fid)
            conn.execute("DELETE FROM symbols WHERE file_id = ?", (fid,))
        for fid in removed_fids:
            conn.execute("DELETE FROM files WHERE id = ?", (fid,))

        import_entries: dict[str, dict[str, Any]] = {}
        path_to_id: dict[str, int] = {}
        id_to_path: dict[int, str] = {}
        for fid, rel, lang in conn.execute("SELECT id, path, lang FROM files"):
            path_to_id[rel] = fid
            id_to_path[fid] = rel
            import_entries[rel] = {"l": lang, "i": []}

        changed_fids = {item[6] for item in to_parse if item[6] is not None}
        for fid, target, names_json, line, is_rel, kind, resolved_json in conn.execute(
            "SELECT file_id, target, names_json, line, is_relative, kind, resolved_json FROM imports"
        ):
            if fid in changed_fids:
                continue
            rel = id_to_path.get(fid)
            if rel is not None:
                import_entries[rel]["i"].append(
                    [target, json.loads(names_json), line, is_rel, kind, json.loads(resolved_json)]
                )

        added_postings: dict[str, set[int]] = defaultdict(set)
        for rel, lang, raw_bytes, mtime_ns, size, digest, existing_fid in to_parse:
            entry = _parse_source(rel, lang, raw_bytes, mtime_ns, size, digest)
            compact = entry.to_compact()
            fid = _insert_file_payload(conn, entry, compact, file_id=existing_fid)
            path_to_id[rel] = fid
            import_entries[rel] = {"l": lang, "i": compact["i"]}
            for ref_name in {ref.name for ref in entry.refs}:
                added_postings[ref_name].add(fid)

        _write_imports_and_edges(conn, resolved_root, import_entries, path_to_id)
        _update_ref_postings(conn, removed_postings, added_postings)
        conn.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES ('generated_at', ?)",
            (datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),),
        )
        conn.commit()

        return _query_build_stats(
            conn,
            index_path,
            full=False,
            scanned=scanned,
            parsed=parsed,
            skipped=skipped,
            touched_only=touched_only,
            removed=removed,
            t0=t0,
        )
    finally:
        conn.close()


def build_index(root: Path, index_path: Path, *, full: bool = False) -> BuildStats:
    """Build or incrementally update the CodeGraph SQLite index at *index_path*.

    Files are streamed one at a time so ASTs are never retained in memory.
    Unchanged files short-circuit on ``(mtime_ns, size)`` with SHA-256 fallback.
    """
    t0 = time.perf_counter()
    resolved_root = root.resolve()
    discovered = discover_source_files(resolved_root)

    if not full and is_sqlite_index(index_path):
        stats = _incremental_build_sqlite(resolved_root, index_path, discovered, t0=t0)
        if stats is not None:
            return stats

    return _cold_build_sqlite(resolved_root, index_path, discovered, full=full, t0=t0)
