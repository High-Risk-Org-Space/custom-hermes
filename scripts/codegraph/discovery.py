"""Tracked source-file discovery and exclusion rules for CodeGraph."""

from __future__ import annotations

import os
import subprocess
from fnmatch import fnmatch
from pathlib import Path

EXT_LANG: dict[str, str] = {
    ".py": "py",
    ".ts": "ts",
    ".tsx": "ts",
    ".mts": "ts",
    ".cts": "ts",
    ".js": "js",
    ".jsx": "js",
    ".mjs": "js",
    ".cjs": "js",
}

SKIP_DIR_NAMES: frozenset[str] = frozenset({
    ".git",
    ".codegraph",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    "node_modules",
    "website",
    "dist",
    "coverage",
    "playwright-report",
    "test-results",
    "plugin-catalog",
    "contributors",
    "__snapshots__",
    "MagicMock",
    "vendor",
    "vendored",
})

COMMON_EXCLUDE_GLOBS: tuple[str, ...] = (
    "website/*",
    "*/node_modules/*",
    "node_modules/*",
    ".codegraph/*",
    "*/.codegraph/*",
    "plugin-catalog/*",
    "contributors/*",
    "*.min.js",
    "*.min.mjs",
    "*.min.css",
    "*/vendor/*",
    "vendor/*",
    "*/vendored/*",
    "vendored/*",
    "*/dist/*",
    "dist/*",
    "hermes_cli/web_dist/*",
    "hermes_cli/tui_dist/*",
    "apps/desktop/release/*",
    "apps/desktop/build/*",
    "*/__snapshots__/*",
)

TS_EXCLUDE_GLOBS: tuple[str, ...] = (
    "*.d.ts",
    "*.d.mts",
    "*.d.cts",
    "*.generated.ts",
    "*.generated.tsx",
    "*/generated/*",
    "*/build/*",
)


def find_repo_root(start: Path) -> Path:
    """Return the nearest ancestor containing ``.git``, or ``start`` resolved."""
    cur = start.resolve()
    for parent in (cur, *cur.parents):
        if (parent / ".git").exists():
            return parent
    return cur


def is_excluded_path(rel_posix: str, lang: str) -> bool:
    """Return True when *rel_posix* belongs to excluded/vendored/generated content."""
    if any(fnmatch(rel_posix, pattern) for pattern in COMMON_EXCLUDE_GLOBS):
        return True
    if lang in ("ts", "js") and any(fnmatch(rel_posix, pattern) for pattern in TS_EXCLUDE_GLOBS):
        return True
    return False


def _is_git_work_tree(root: Path) -> bool:
    proc = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--is-inside-work-tree"],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=30,
        check=False,
    )
    return proc.returncode == 0 and proc.stdout.strip() == "true"


def _iter_git_tracked(root: Path) -> list[tuple[str, Path, str]]:
    proc = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z"],
        capture_output=True,
        stdin=subprocess.DEVNULL,
        timeout=60,
        check=True,
    )
    items: list[tuple[str, Path, str]] = []
    for raw in proc.stdout.split(b"\0"):
        if not raw:
            continue
        rel = raw.decode("utf-8", errors="surrogateescape").replace("\\", "/")
        ext = os.path.splitext(rel)[1].lower()
        lang = EXT_LANG.get(ext)
        if lang is None or is_excluded_path(rel, lang):
            continue
        abs_path = root / rel
        if not abs_path.is_file():
            continue
        items.append((rel, abs_path, lang))
    items.sort(key=lambda entry: entry[0])
    return items


def _iter_walk(root: Path) -> list[tuple[str, Path, str]]:
    items: list[tuple[str, Path, str]] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIR_NAMES)
        rel_dir = Path(dirpath).relative_to(root).as_posix()
        for fname in sorted(filenames):
            ext = os.path.splitext(fname)[1].lower()
            lang = EXT_LANG.get(ext)
            if lang is None:
                continue
            rel = fname if rel_dir == "." else f"{rel_dir}/{fname}"
            if is_excluded_path(rel, lang):
                continue
            items.append((rel, Path(dirpath) / fname, lang))
    items.sort(key=lambda entry: entry[0])
    return items


def discover_source_files(root: Path) -> list[tuple[str, Path, str]]:
    """Return sorted ``(rel_posix, abs_path, lang)`` tuples for *root*.

    Uses ``git ls-files`` inside a git work tree so untracked files are never
    indexed; falls back to directory walking for plain temporary directories.
    """
    if _is_git_work_tree(root):
        return _iter_git_tracked(root)
    return _iter_walk(root)
