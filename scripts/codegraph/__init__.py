"""Lightweight stdlib-only CodeGraph indexer and CLI query tool.

Modules:
- ``models``: frozen data models and compact JSON codecs.
- ``discovery``: git-tracked source discovery and exclusion filters.
- ``py_parser``: Python AST symbol, import, and reference extraction.
- ``ts_parser``: TypeScript/TSX/JS regex/tokenizer extraction.
- ``resolver``: Python and TypeScript import path resolution.
- ``index_store``: incremental JSON index building and persistence.
- ``queries``: ``symbol``, ``refs``, and ``deps`` query engines.
- ``cli``: ``argparse`` CLI frontend.
"""

from __future__ import annotations

from scripts.codegraph.cli import build_parser, main
from scripts.codegraph.index_store import DEFAULT_INDEX_REL, build_index, load_index
from scripts.codegraph.models import BuildStats, FileEntry, ImportRecord, RefRecord, SymbolRecord
from scripts.codegraph.queries import query_deps, query_refs, query_symbol

__all__ = [
    "DEFAULT_INDEX_REL",
    "BuildStats",
    "FileEntry",
    "ImportRecord",
    "RefRecord",
    "SymbolRecord",
    "build_index",
    "build_parser",
    "load_index",
    "main",
    "query_deps",
    "query_refs",
    "query_symbol",
]
