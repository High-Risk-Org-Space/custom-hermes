"""CLI entrypoint for the CodeGraph static indexer and query tool."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from scripts.codegraph.discovery import find_repo_root
from scripts.codegraph.index_store import DEFAULT_INDEX_REL, build_index, is_sqlite_index, load_index
from scripts.codegraph.queries import (
    query_deps,
    query_deps_db,
    query_refs,
    query_refs_db,
    query_symbol,
    query_symbol_db,
)


def _resolve_paths(args: argparse.Namespace) -> tuple[Path, Path]:
    root = Path(args.root).resolve() if args.root else find_repo_root(Path.cwd())
    index_path = Path(args.index) if args.index else (root / DEFAULT_INDEX_REL)
    if not index_path.is_absolute():
        index_path = Path.cwd() / index_path
    return root, index_path


def _require_index_exists(index_path: Path) -> None:
    if not index_path.is_file():
        print(
            f"Index not found at {index_path}. Run `python3 -m scripts.codegraph build` first.",
            file=sys.stderr,
        )
        raise SystemExit(2)


def _cmd_build(args: argparse.Namespace) -> int:
    root, index_path = _resolve_paths(args)
    stats = build_index(root, index_path, full=args.full)
    if args.json:
        print(json.dumps(stats.to_dict(), indent=2))
        return 0
    mode = "full" if stats.full else "incremental"
    kb = stats.index_bytes / 1024.0
    print(
        f"CodeGraph build ({mode}) complete in {stats.elapsed_ms} ms\n"
        f"  Index:    {stats.index_path} ({kb:.1f} KiB)\n"
        f"  Scanned:  {stats.scanned} (parsed {stats.parsed}, skipped {stats.skipped}, "
        f"touched {stats.touched_only}, removed {stats.removed}, errors {stats.errors})\n"
        f"  Indexed:  {stats.files_total} files, {stats.symbols_total} symbols, "
        f"{stats.imports_total} imports ({stats.resolved_imports} resolved), {stats.refs_total} refs"
    )
    return 0


def _cmd_symbol(args: argparse.Namespace) -> int:
    _, index_path = _resolve_paths(args)
    _require_index_exists(index_path)
    if is_sqlite_index(index_path):
        rows = query_symbol_db(index_path, args.name, kind=args.kind, prefix=args.prefix, limit=args.limit)
    else:
        rows = query_symbol(load_index(index_path), args.name, kind=args.kind, prefix=args.prefix, limit=args.limit)
    if args.json:
        print(json.dumps(rows, indent=2))
        return 0
    if not rows:
        print(f"No symbols found matching '{args.name}'.")
        return 1
    for row in rows:
        print(f"{row['path']}:{row['line']} [{row['kind']}] {row['signature']}")
    return 0


def _cmd_refs(args: argparse.Namespace) -> int:
    _, index_path = _resolve_paths(args)
    _require_index_exists(index_path)
    if is_sqlite_index(index_path):
        rows = query_refs_db(index_path, args.name, calls_only=args.calls_only, limit=args.limit)
    else:
        rows = query_refs(load_index(index_path), args.name, calls_only=args.calls_only, limit=args.limit)
    if args.json:
        print(json.dumps(rows, indent=2))
        return 0
    if not rows:
        print(f"No references found for '{args.name}'.")
        return 1
    for row in rows:
        scope = f" in {row['enclosing']}" if row["enclosing"] else ""
        print(f"{row['path']}:{row['line']} [{row['kind']}]{scope}")
    return 0


def _cmd_deps(args: argparse.Namespace) -> int:
    _, index_path = _resolve_paths(args)
    _require_index_exists(index_path)
    if is_sqlite_index(index_path):
        res = query_deps_db(index_path, args.file)
    else:
        res = query_deps(load_index(index_path), args.file)
    if args.json:
        print(json.dumps(res, indent=2))
        return 1 if "error" in res else 0
    if res.get("error") == "not_found":
        print(f"File not found in index: {res['file']}", file=sys.stderr)
        return 1
    if res.get("error") == "ambiguous":
        print(f"Ambiguous file '{args.file}': {', '.join(res['matches'])}", file=sys.stderr)
        return 1

    print(f"File: {res['file']} ({res['lang']})")
    if res.get("parse_error"):
        print(f"Parse error: {res['parse_error']}")
    print(f"Imports ({len(res['imports'])}):")
    for imp in res["imports"]:
        resolved = f" -> {', '.join(imp['resolved'])}" if imp["resolved"] else ""
        print(f"  L{imp['line']} [{imp['kind']}] {imp['target']}{resolved}")
    print(f"Internal dependencies ({len(res['dependencies'])}):")
    for dep in res["dependencies"]:
        print(f"  -> {dep}")
    print(f"Reverse dependents ({len(res['dependents'])}):")
    for dep in res["dependents"]:
        print(f"  <- {dep}")
    return 0


_DISPATCH = {
    "build": _cmd_build,
    "symbol": _cmd_symbol,
    "refs": _cmd_refs,
    "deps": _cmd_deps,
}


def _add_common_flags(target: argparse.ArgumentParser, *, suppress_defaults: bool) -> None:
    default_val = argparse.SUPPRESS if suppress_defaults else None
    json_default = argparse.SUPPRESS if suppress_defaults else False
    target.add_argument(
        "--root",
        default=default_val,
        help="Repository root directory (default: auto-detect .git)",
    )
    target.add_argument(
        "--index",
        default=default_val,
        help=f"Index path (default: <root>/{DEFAULT_INDEX_REL.as_posix()})",
    )
    target.add_argument(
        "--json",
        action="store_true",
        default=json_default,
        help="Emit JSON output",
    )


def build_parser() -> argparse.ArgumentParser:
    sub_common = argparse.ArgumentParser(add_help=False)
    _add_common_flags(sub_common, suppress_defaults=True)

    parser = argparse.ArgumentParser(
        prog="codegraph",
        description="Lightweight stdlib-only CodeGraph indexer and CLI query tool.",
    )
    _add_common_flags(parser, suppress_defaults=False)
    sub = parser.add_subparsers(dest="command", required=True)

    p_build = sub.add_parser("build", help="Build or incrementally update the index", parents=[sub_common])
    p_build.add_argument("--full", action="store_true", help="Force a full rebuild")

    p_sym = sub.add_parser("symbol", help="Look up symbol definitions", parents=[sub_common])
    p_sym.add_argument("name", help="Symbol name (exact match, falls back to substring)")
    p_sym.add_argument("--kind", help="Filter by kind (module, class, function, method, interface, type, const, enum)")
    p_sym.add_argument("--prefix", action="store_true", help="Match symbol name prefix")
    p_sym.add_argument("--limit", type=int, default=50, help="Max results (default: 50)")

    p_refs = sub.add_parser("refs", help="Find references attributed to enclosing definitions", parents=[sub_common])
    p_refs.add_argument("name", help="Exact symbol name")
    p_refs.add_argument("--calls-only", action="store_true", help="Show only call sites")
    p_refs.add_argument("--limit", type=int, default=100, help="Max results (default: 100)")

    p_deps = sub.add_parser("deps", help="Show imports, internal dependencies, and reverse dependents", parents=[sub_common])
    p_deps.add_argument("file", help="Repo-relative path or unique filename")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    handler = _DISPATCH[args.command]
    return int(handler(args))
