"""Incremental JSON index storage and streaming build orchestration."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from scripts.codegraph.discovery import discover_source_files
from scripts.codegraph.models import SCHEMA_VERSION, BuildStats, FileEntry
from scripts.codegraph.py_parser import parse_python
from scripts.codegraph.resolver import resolve_all_imports
from scripts.codegraph.ts_parser import parse_ts

DEFAULT_INDEX_REL = Path(".codegraph") / "index.json"


def load_index(index_path: Path) -> dict[str, Any]:
    """Load the JSON index payload from *index_path*."""
    raw = index_path.read_text(encoding="utf-8-sig")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError(f"Invalid index format in {index_path}: expected JSON object")
    return data


def _load_existing_raw(index_path: Path) -> dict[str, dict[str, Any]]:
    if not index_path.is_file():
        return {}
    try:
        data = load_index(index_path)
    except (OSError, json.JSONDecodeError, ValueError):
        return {}
    if data.get("schema_version") != SCHEMA_VERSION:
        return {}
    raw_files = data.get("files")
    if not isinstance(raw_files, dict):
        return {}
    return {
        rel: row
        for rel, row in raw_files.items()
        if isinstance(rel, str) and isinstance(row, dict)
    }


def _write_index_atomic(index_path: Path, files: dict[str, dict[str, Any]]) -> None:
    index_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "files": {rel: files[rel] for rel in sorted(files)},
    }
    fd, tmp_name = tempfile.mkstemp(prefix=".index-", suffix=".tmp", dir=str(index_path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(payload, fh, separators=(",", ":"), ensure_ascii=False)
        os.replace(tmp_path, index_path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _parse_single_compact(
    rel: str, lang: str, raw_bytes: bytes, mtime_ns: int, size: int, sha256: str
) -> dict[str, Any]:
    text = raw_bytes.decode("utf-8-sig", errors="replace")
    if lang == "py":
        symbols, imports, refs, parse_error = parse_python(rel, text)
    else:
        symbols, imports, refs = parse_ts(rel, text)
        parse_error = None
    entry = FileEntry(
        path=rel,
        lang=lang,
        mtime_ns=mtime_ns,
        size=size,
        sha256=sha256,
        symbols=tuple(symbols),
        imports=tuple(imports),
        refs=tuple(refs),
        parse_error=parse_error,
    )
    return entry.to_compact()


def build_index(root: Path, index_path: Path, *, full: bool = False) -> BuildStats:
    """Build or incrementally update the CodeGraph JSON index at *index_path*.

    Files are streamed one at a time so ASTs are never retained in memory.
    Unchanged files short-circuit on ``(mtime_ns, size)`` with SHA-256 fallback.
    """
    t0 = time.perf_counter()
    resolved_root = root.resolve()
    existing = {} if full else _load_existing_raw(index_path)

    discovered = discover_source_files(resolved_root)
    seen_paths: set[str] = set()
    files: dict[str, dict[str, Any]] = {}

    scanned = 0
    parsed = 0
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
        if (
            prev is not None
            and prev.get("l") == lang
            and prev.get("m") == st.st_mtime_ns
            and prev.get("z") == st.st_size
        ):
            files[rel] = prev
            skipped += 1
            continue

        try:
            raw_bytes = abs_path.read_bytes()
        except OSError:
            continue
        sha256 = hashlib.sha256(raw_bytes).hexdigest()

        if prev is not None and prev.get("l") == lang and prev.get("h") == sha256:
            prev["m"] = st.st_mtime_ns
            prev["z"] = st.st_size
            files[rel] = prev
            skipped += 1
            touched_only += 1
            continue

        files[rel] = _parse_single_compact(rel, lang, raw_bytes, st.st_mtime_ns, st.st_size, sha256)
        parsed += 1

    removed = sum(1 for rel in existing if rel not in seen_paths)
    needs_resolve = full or parsed > 0 or removed > 0 or not index_path.is_file()
    if needs_resolve:
        resolve_all_imports(resolved_root, files)

    if needs_resolve or touched_only > 0:
        _write_index_atomic(index_path, files)

    errors = sum(1 for row in files.values() if row.get("e") is not None)
    symbols_total = sum(len(row.get("s", ())) for row in files.values())
    imports_total = sum(len(row.get("i", ())) for row in files.values())
    resolved_imports = sum(1 for row in files.values() for imp in row.get("i", ()) if imp[5])
    refs_total = sum(len(row.get("r", ())) for row in files.values())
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
        errors=errors,
        files_total=len(files),
        symbols_total=symbols_total,
        imports_total=imports_total,
        resolved_imports=resolved_imports,
        refs_total=refs_total,
    )
