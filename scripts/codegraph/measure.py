"""Benchmark and audit runner for CodeGraph on full repositories."""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from collections import Counter
from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import Path
from typing import Any

from scripts.codegraph.discovery import COMMON_EXCLUDE_GLOBS, EXT_LANG, TS_EXCLUDE_GLOBS
from scripts.codegraph.index_store import is_sqlite_index, load_index

_GNU_TIME_PATH = Path("/usr/bin/time")
_WALL_RE = re.compile(r"Elapsed \(wall clock\) time \([^)]*\):\s*(.+)")
_RSS_RE = re.compile(r"Maximum resident set size \(kbytes\):\s*(\d+)")
_USER_RE = re.compile(r"User time \(seconds\):\s*([0-9.]+)")
_SYS_RE = re.compile(r"System time \(seconds\):\s*([0-9.]+)")


@dataclass(frozen=True, slots=True)
class TimeMetrics:
    """Resource metrics parsed from ``/usr/bin/time -v`` output."""

    wall_seconds: float | None
    peak_rss_kib: int | None
    user_seconds: float | None
    sys_seconds: float | None

    def to_dict(self) -> dict[str, Any]:
        rss_mib = round(self.peak_rss_kib / 1024.0, 2) if self.peak_rss_kib is not None else None
        return {
            "wall_seconds": self.wall_seconds,
            "peak_rss_kib": self.peak_rss_kib,
            "peak_rss_mib": rss_mib,
            "user_seconds": self.user_seconds,
            "sys_seconds": self.sys_seconds,
        }


def _dir_bucket(rel_posix: str, depth: int = 2) -> str:
    parts = rel_posix.split("/")
    if len(parts) <= 1:
        return "."
    return "/".join(parts[: min(depth, len(parts) - 1)])


def _parse_wall_clock(raw: str) -> float | None:
    parts = raw.strip().split(":")
    try:
        if len(parts) == 3:
            return round(int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2]), 3)
        if len(parts) == 2:
            return round(int(parts[0]) * 60 + float(parts[1]), 3)
        if len(parts) == 1:
            return round(float(parts[0]), 3)
    except ValueError:
        return None
    return None


def parse_gnu_time_v(stderr_text: str) -> TimeMetrics:
    """Extract wall time, CPU times, and peak RSS from ``/usr/bin/time -v`` stderr."""
    wall: float | None = None
    rss: int | None = None
    user: float | None = None
    sys_t: float | None = None

    if m := _WALL_RE.search(stderr_text):
        wall = _parse_wall_clock(m.group(1))
    if m := _RSS_RE.search(stderr_text):
        rss = int(m.group(1))
    if m := _USER_RE.search(stderr_text):
        user = float(m.group(1))
    if m := _SYS_RE.search(stderr_text):
        sys_t = float(m.group(1))

    return TimeMetrics(
        wall_seconds=wall,
        peak_rss_kib=rss,
        user_seconds=user,
        sys_seconds=sys_t,
    )


def _match_first_glob(rel_posix: str, patterns: tuple[str, ...]) -> str | None:
    for pattern in patterns:
        if fnmatch(rel_posix, pattern):
            return pattern
    return None


def audit_tracked_files(root: Path) -> dict[str, Any]:
    """Classify all git-tracked files under *root* into indexed vs skip reasons."""
    proc = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z"],
        capture_output=True,
        stdin=subprocess.DEVNULL,
        timeout=120,
        check=True,
    )
    tracked_total = 0
    indexed_expected = 0
    reason_counts: Counter[str] = Counter()
    glob_counts: Counter[str] = Counter()
    ext_skip_counts: Counter[str] = Counter()
    skipped_dir_counts: Counter[str] = Counter()

    for raw in proc.stdout.split(b"\0"):
        if not raw:
            continue
        tracked_total += 1
        rel = raw.decode("utf-8", errors="surrogateescape").replace("\\", "/")
        ext = os.path.splitext(rel)[1].lower()
        lang = EXT_LANG.get(ext)

        if lang is None:
            reason_counts["unsupported_extension"] += 1
            ext_skip_counts[ext or "(none)"] += 1
            skipped_dir_counts[_dir_bucket(rel)] += 1
            continue

        matched_common = _match_first_glob(rel, COMMON_EXCLUDE_GLOBS)
        if matched_common is not None:
            reason_counts["excluded_common_glob"] += 1
            glob_counts[matched_common] += 1
            skipped_dir_counts[_dir_bucket(rel)] += 1
            continue

        if lang in ("ts", "js"):
            matched_ts = _match_first_glob(rel, TS_EXCLUDE_GLOBS)
            if matched_ts is not None:
                reason_counts["excluded_ts_glob"] += 1
                glob_counts[matched_ts] += 1
                skipped_dir_counts[_dir_bucket(rel)] += 1
                continue

        if not (root / rel).is_file():
            reason_counts["missing_or_non_file"] += 1
            skipped_dir_counts[_dir_bucket(rel)] += 1
            continue

        indexed_expected += 1

    return {
        "tracked_files": tracked_total,
        "discovery_indexed_files": indexed_expected,
        "discovery_skipped_files": tracked_total - indexed_expected,
        "skip_reasons": dict(reason_counts.most_common()),
        "top_excluded_globs": [
            {"pattern": pat, "count": count} for pat, count in glob_counts.most_common(10)
        ],
        "top_skipped_extensions": [
            {"ext": ext, "count": count} for ext, count in ext_skip_counts.most_common(10)
        ],
        "top_skipped_directories": [
            {"dir": directory, "count": count}
            for directory, count in skipped_dir_counts.most_common(10)
        ],
    }


def _analyze_sqlite_index(index_path: Path) -> dict[str, Any]:
    dir_counts: Counter[str] = Counter()
    lang_counts: Counter[str] = Counter()
    parse_errors: list[dict[str, str]] = []
    conn = sqlite3.connect(f"file:{index_path}?mode=ro", uri=True)
    try:
        for rel, lang, err in conn.execute("SELECT path, lang, parse_error FROM files"):
            dir_counts[_dir_bucket(rel)] += 1
            lang_counts[str(lang)] += 1
            if err is not None and len(parse_errors) < 10:
                parse_errors.append({"path": rel, "error": str(err)})

        unresolved_relative, unresolved_external = conn.execute(
            "SELECT "
            "COALESCE(SUM(CASE WHEN is_relative = 1 THEN 1 ELSE 0 END), 0), "
            "COALESCE(SUM(CASE WHEN is_relative = 0 THEN 1 ELSE 0 END), 0) "
            "FROM imports WHERE resolved_json = '[]'"
        ).fetchone()

        dense_rows = conn.execute(
            "SELECT f.path, COALESCE(sc.cnt, 0) AS syms, f.refs_count "
            "FROM files f "
            "LEFT JOIN (SELECT file_id, COUNT(*) AS cnt FROM symbols GROUP BY file_id) sc "
            "ON sc.file_id = f.id "
            "ORDER BY (COALESCE(sc.cnt, 0) + f.refs_count) DESC LIMIT 10"
        ).fetchall()
    finally:
        conn.close()

    return {
        "lang_counts": dict(lang_counts.most_common()),
        "top_indexed_directories": [
            {"dir": directory, "count": count}
            for directory, count in dir_counts.most_common(10)
        ],
        "unresolved_imports_breakdown": {
            "relative": int(unresolved_relative),
            "non_relative": int(unresolved_external),
        },
        "sample_parse_errors": parse_errors,
        "top_dense_files": [
            {"path": rel, "symbols": int(syms), "refs": int(refs)}
            for rel, syms, refs in dense_rows
        ],
    }


def analyze_index(index_path: Path) -> dict[str, Any]:
    """Summarize indexed directory counts, languages, parse errors, and unresolved imports."""
    if is_sqlite_index(index_path):
        return _analyze_sqlite_index(index_path)

    data = load_index(index_path)
    raw_files = data.get("files") or {}

    dir_counts: Counter[str] = Counter()
    lang_counts: Counter[str] = Counter()
    parse_errors: list[dict[str, str]] = []
    unresolved_relative = 0
    unresolved_external = 0
    largest_files: list[tuple[int, int, int, str]] = []

    for rel, row in raw_files.items():
        dir_counts[_dir_bucket(rel)] += 1
        lang_counts[str(row.get("l", ""))] += 1
        err = row.get("e")
        if err is not None and len(parse_errors) < 10:
            parse_errors.append({"path": rel, "error": str(err)})
        for imp in row.get("i", ()):
            if not imp[5]:
                if imp[3]:
                    unresolved_relative += 1
                else:
                    unresolved_external += 1
        syms = len(row.get("s", ()))
        refs = len(row.get("r", ()))
        largest_files.append((syms + refs, syms, refs, rel))

    largest_files.sort(reverse=True)
    return {
        "lang_counts": dict(lang_counts.most_common()),
        "top_indexed_directories": [
            {"dir": directory, "count": count}
            for directory, count in dir_counts.most_common(10)
        ],
        "unresolved_imports_breakdown": {
            "relative": unresolved_relative,
            "non_relative": unresolved_external,
        },
        "sample_parse_errors": parse_errors,
        "top_dense_files": [
            {"path": rel, "symbols": syms, "refs": refs}
            for _, syms, refs, rel in largest_files[:10]
        ],
    }


def _run_timed_build(
    tool_cwd: Path, root: Path, index_path: Path, *, use_gnu_time: bool, timeout_s: int
) -> dict[str, Any]:
    cmd = [
        sys.executable,
        "-m",
        "scripts.codegraph",
        "build",
        "--root",
        str(root),
        "--index",
        str(index_path),
        "--json",
    ]
    if use_gnu_time:
        cmd = [str(_GNU_TIME_PATH), "-v", *cmd]

    t0 = time.perf_counter()
    proc = subprocess.run(
        cmd,
        cwd=tool_cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.DEVNULL,
        timeout=timeout_s,
        check=False,
    )
    fallback_wall = round(time.perf_counter() - t0, 3)

    if proc.returncode != 0:
        raise RuntimeError(
            f"codegraph build failed (rc={proc.returncode}): {proc.stderr.strip()}"
        )

    stats = json.loads(proc.stdout)
    metrics = (
        parse_gnu_time_v(proc.stderr)
        if use_gnu_time
        else TimeMetrics(fallback_wall, None, None, None)
    )
    if metrics.wall_seconds is None:
        metrics = TimeMetrics(
            fallback_wall, metrics.peak_rss_kib, metrics.user_seconds, metrics.sys_seconds
        )

    return {"stats": stats, "resources": metrics.to_dict()}


def _run_query_check(
    tool_cwd: Path,
    root: Path,
    index_path: Path,
    subcommand: str,
    target: str,
    *,
    timeout_s: int,
) -> dict[str, Any]:
    cmd = [
        sys.executable,
        "-m",
        "scripts.codegraph",
        subcommand,
        target,
        "--root",
        str(root),
        "--index",
        str(index_path),
        "--json",
    ]
    t0 = time.perf_counter()
    proc = subprocess.run(
        cmd,
        cwd=tool_cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.DEVNULL,
        timeout=timeout_s,
        check=False,
    )
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    parsed: Any = None
    try:
        parsed = json.loads(proc.stdout) if proc.stdout.strip() else None
    except json.JSONDecodeError:
        parsed = None

    summary: dict[str, Any] = {
        "command": subcommand,
        "target": target,
        "returncode": proc.returncode,
        "elapsed_ms": elapsed_ms,
    }
    if subcommand in ("symbol", "refs") and isinstance(parsed, list):
        summary["count"] = len(parsed)
        summary["sample"] = parsed[:3]
    elif subcommand == "deps" and isinstance(parsed, dict):
        summary["error"] = parsed.get("error")
        summary["imports_count"] = len(parsed.get("imports", ()))
        summary["dependencies_count"] = len(parsed.get("dependencies", ()))
        summary["dependents_count"] = len(parsed.get("dependents", ()))
        summary["dependencies_sample"] = parsed.get("dependencies", [])[:5]
        summary["dependents_sample"] = parsed.get("dependents", [])[:5]
    else:
        summary["stderr"] = proc.stderr.strip()[:300]
    return summary


def _git_head_sha(root: Path) -> str:
    proc = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=30,
        check=False,
    )
    return proc.stdout.strip() if proc.returncode == 0 else "unknown"


def _format_markdown(report: dict[str, Any]) -> str:
    cold = report["cold_build"]
    inc = report["incremental_build"]
    cold_stats = cold["stats"]
    cold_tot = cold_stats["totals"]
    inc_stats = inc["stats"]
    audit = report["discovery"]
    idx_info = report["index_analysis"]

    index_mib = round(cold_stats["index_bytes"] / (1024.0 * 1024.0), 2)
    unresolved = cold_tot["imports"] - cold_tot["resolved_imports"]

    lines = [
        f"## CodeGraph Measure: `{report['repo']}` (`{report['target_sha']}`)",
        "",
        "| Metric | Value |",
        "| --- | --- |",
        f"| Tracked files | {audit['tracked_files']} |",
        f"| Indexed files | {cold_tot['files']} |",
        f"| Skipped in discovery | {audit['discovery_skipped_files']} |",
        f"| Languages | {json.dumps(idx_info['lang_counts'])} |",
        f"| Symbols | {cold_tot['symbols']} |",
        f"| Imports (resolved / unresolved) | {cold_tot['imports']} ({cold_tot['resolved_imports']} / {unresolved}; "
        f"rel={idx_info['unresolved_imports_breakdown']['relative']}, "
        f"non-rel={idx_info['unresolved_imports_breakdown']['non_relative']}) |",
        f"| Refs | {cold_tot['refs']} |",
        f"| Parse errors | {cold_stats['errors']} |",
        f"| Index size | {index_mib} MiB ({cold_stats['index_bytes']} B) |",
        f"| Cold wall time | {cold['resources']['wall_seconds']} s (build: {cold_stats['elapsed_ms']} ms) |",
        f"| Cold peak RSS | {cold['resources']['peak_rss_mib']} MiB |",
        f"| Incremental wall time | {inc['resources']['wall_seconds']} s (build: {inc_stats['elapsed_ms']} ms) |",
        f"| Incremental peak RSS | {inc['resources']['peak_rss_mib']} MiB |",
        f"| Incremental re-parsed / skipped / touched | {inc_stats['parsed']} / {inc_stats['skipped']} / {inc_stats['touched_only']} |",
        "",
        "### Discovery Skip Breakdown",
        "",
        f"- Reasons: `{json.dumps(audit['skip_reasons'])}`",
        f"- Top skipped extensions: `{json.dumps(audit['top_skipped_extensions'])}`",
        f"- Top excluded globs: `{json.dumps(audit['top_excluded_globs'])}`",
        "",
        "### Top 10 Skipped Directories",
        "",
        "| Directory | Skipped files |",
        "| --- | ---: |",
    ]
    for row in audit["top_skipped_directories"]:
        lines.append(f"| `{row['dir']}` | {row['count']} |")

    lines.extend([
        "",
        "### Top 10 Largest Directories (Indexed Files)",
        "",
        "| Directory | Indexed files |",
        "| --- | ---: |",
    ])
    for row in idx_info["top_indexed_directories"]:
        lines.append(f"| `{row['dir']}` | {row['count']} |")

    lines.extend([
        "",
        "### Top 10 Largest Indexed Files (Symbols + Refs)",
        "",
        "| File | Symbols | Refs |",
        "| --- | ---: | ---: |",
    ])
    for row in idx_info["top_dense_files"]:
        lines.append(f"| `{row['path']}` | {row['symbols']} | {row['refs']} |")

    lines.extend([
        "",
        "### Query Checks (`symbol`, `refs`, `deps`)",
        "",
        "| Command | Target | RC | Time (ms) | Summary |",
        "| --- | --- | ---: | ---: | --- |",
    ])
    for q in report["queries"]:
        if q["command"] in ("symbol", "refs"):
            detail = f"hits={q.get('count', 0)}"
            if q.get("sample"):
                first = q["sample"][0]
                detail += f" (e.g. `{first['path']}:{first['line']}`)"
        else:
            detail = (
                f"imports={q.get('imports_count', 0)}, "
                f"deps={q.get('dependencies_count', 0)}, "
                f"dependents={q.get('dependents_count', 0)}"
            )
            if q.get("error"):
                detail = f"error={q['error']}"
        lines.append(
            f"| `{q['command']}` | `{q['target']}` | {q['returncode']} | {q['elapsed_ms']} | {detail} |"
        )

    if idx_info["sample_parse_errors"]:
        lines.extend(["", "### Sample Parse Errors", ""])
        for err in idx_info["sample_parse_errors"]:
            lines.append(f"- `{err['path']}`: {err['error']}")

    lines.append("")
    return "\n".join(lines)


def measure_repository(
    *,
    repo: str,
    root: Path,
    index_path: Path,
    out_dir: Path,
    symbols: list[str],
    refs: list[str],
    deps: list[str],
    tool_cwd: Path | None = None,
    use_gnu_time: bool | None = None,
    build_timeout_s: int = 1200,
    query_timeout_s: int = 120,
) -> dict[str, Any]:
    """Run full discovery audit, cold/incremental builds, and query checks for *root*."""
    resolved_root = root.resolve()
    resolved_index = index_path.resolve()
    resolved_out = out_dir.resolve()
    resolved_tool = (tool_cwd or Path(__file__).resolve().parents[2]).resolve()
    gnu_time = _GNU_TIME_PATH.is_file() if use_gnu_time is None else use_gnu_time
    if use_gnu_time is True and not _GNU_TIME_PATH.is_file():
        raise FileNotFoundError(f"GNU time binary not found at {_GNU_TIME_PATH}")

    if resolved_index.exists():
        resolved_index.unlink()

    discovery = audit_tracked_files(resolved_root)
    cold_build = _run_timed_build(
        resolved_tool,
        resolved_root,
        resolved_index,
        use_gnu_time=gnu_time,
        timeout_s=build_timeout_s,
    )
    incremental_build = _run_timed_build(
        resolved_tool,
        resolved_root,
        resolved_index,
        use_gnu_time=gnu_time,
        timeout_s=build_timeout_s,
    )
    index_analysis = analyze_index(resolved_index)

    queries: list[dict[str, Any]] = []
    for sym in symbols:
        queries.append(
            _run_query_check(
                resolved_tool, resolved_root, resolved_index, "symbol", sym, timeout_s=query_timeout_s
            )
        )
    for ref_name in refs:
        queries.append(
            _run_query_check(
                resolved_tool, resolved_root, resolved_index, "refs", ref_name, timeout_s=query_timeout_s
            )
        )
    for dep_file in deps:
        queries.append(
            _run_query_check(
                resolved_tool, resolved_root, resolved_index, "deps", dep_file, timeout_s=query_timeout_s
            )
        )

    report = {
        "repo": repo,
        "target_sha": _git_head_sha(resolved_root),
        "discovery": discovery,
        "cold_build": cold_build,
        "incremental_build": incremental_build,
        "index_analysis": index_analysis,
        "queries": queries,
    }

    slug = repo.replace("/", "__")
    resolved_out.mkdir(parents=True, exist_ok=True)
    json_out = resolved_out / f"{slug}.json"
    md_out = resolved_out / f"{slug}.md"
    json_out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")
    md_text = _format_markdown(report)
    md_out.write_text(md_text, encoding="utf-8", newline="\n")

    summary_file = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_file:
        with open(summary_file, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(md_text + "\n")

    return report


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for measuring CodeGraph against a checked-out repository."""
    parser = argparse.ArgumentParser(description="Measure CodeGraph on a target repository.")
    parser.add_argument("--repo", required=True, help="Repository name (owner/name)")
    parser.add_argument("--root", required=True, help="Path to target repository checkout")
    parser.add_argument("--index", required=True, help="Index JSON path outside target tree")
    parser.add_argument("--out-dir", required=True, help="Directory for JSON and Markdown reports")
    parser.add_argument("--symbol", action="append", default=[], help="Symbol target for `symbol` (repeatable or comma-separated)")
    parser.add_argument("--refs", action="append", default=[], help="Symbol target for `refs` (repeatable or comma-separated)")
    parser.add_argument("--deps", action="append", default=[], help="File target for `deps` (repeatable or comma-separated)")
    time_mode = parser.add_mutually_exclusive_group()
    time_mode.add_argument(
        "--no-gnu-time",
        action="store_true",
        help="Disable /usr/bin/time -v wrapper (use Python wall clock only)",
    )
    time_mode.add_argument(
        "--require-gnu-time",
        action="store_true",
        help="Require /usr/bin/time -v (fail if missing)",
    )
    args = parser.parse_args(argv)

    def _split_items(values: list[str]) -> list[str]:
        return [item.strip() for raw in values for item in raw.split(",") if item.strip()]

    gnu_time_opt: bool | None = None
    if args.no_gnu_time:
        gnu_time_opt = False
    elif args.require_gnu_time:
        gnu_time_opt = True

    measure_repository(
        repo=args.repo,
        root=Path(args.root),
        index_path=Path(args.index),
        out_dir=Path(args.out_dir),
        symbols=_split_items(args.symbol),
        refs=_split_items(args.refs),
        deps=_split_items(args.deps),
        use_gnu_time=gnu_time_opt,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
