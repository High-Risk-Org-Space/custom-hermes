"""Behavior-contract tests for scripts/codegraph."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from scripts.codegraph import build_index, load_index, query_deps, query_refs, query_symbol


def _write(root: Path, rel: str, content: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")
    return path


def _git_init_and_add(root: Path, rel_paths: list[str]) -> None:
    subprocess.run(["git", "init", "-q"], cwd=root, stdin=subprocess.DEVNULL, timeout=30, check=True)
    subprocess.run(
        ["git", "add", *rel_paths],
        cwd=root,
        stdin=subprocess.DEVNULL,
        timeout=30,
        check=True,
    )


def _seed_sample_repo(root: Path) -> list[str]:
    files = {
        "pkg/__init__.py": "",
        "pkg/helpers.py": (
            "def compute_total(a, b):\n"
            "    return a + b\n"
            "\n"
            "class Accumulator:\n"
            "    def add(self, val):\n"
            "        return compute_total(val, 1)\n"
        ),
        "pkg/runner.py": (
            "from .helpers import Accumulator\n"
            "from pkg import helpers\n"
            "\n"
            "def run_job(x):\n"
            "    acc = Accumulator()\n"
            "    return acc.add(x) + helpers.compute_total(x, 2)\n"
        ),
        "web/tsconfig.json": (
            "{\n"
            '  "compilerOptions": {\n'
            '    "paths": {\n'
            '      "@/*": ["./src/*"]\n'
            "    }\n"
            "  }\n"
            "}\n"
        ),
        "web/src/types.ts": (
            "export interface RunConfig {\n"
            "  limit: number;\n"
            "}\n"
            "\n"
            "export type RunMode = 'fast' | 'full';\n"
            "export const DEFAULT_LIMIT = 10;\n"
        ),
        "web/src/util.ts": (
            "export function formatLabel(name: string): string {\n"
            "  return name.trim();\n"
            "}\n"
            "export const normalizeTag = (raw: string) => raw.toLowerCase();\n"
        ),
        "web/src/reexport.ts": (
            "export { formatLabel } from './util';\n"
        ),
        "web/src/app.tsx": (
            "import { formatLabel } from './util.js';\n"
            "import type { RunConfig } from '@/types';\n"
            "\n"
            "export class Panel {\n"
            "  render(cfg: RunConfig): string {\n"
            "    // formatLabel inside a comment must be ignored\n"
            "    const label = 'formatLabel in string';\n"
            "    return formatLabel(label) + String(cfg.limit);\n"
            "  }\n"
            "}\n"
        ),
        "web/src/ignored.d.ts": "export declare const SHOULD_SKIP: number;\n",
        "website/docs/page.py": "def website_only():\n    pass\n",
    }
    for rel, content in files.items():
        _write(root, rel, content)
    return list(files)


def test_build_incremental_sha_fallback_and_prune(tmp_path):
    tracked = _seed_sample_repo(tmp_path)
    # Untracked file must be excluded when running inside a git repository.
    _write(tmp_path, "pkg/untracked.py", "def untracked_fn():\n    return 1\n")
    _git_init_and_add(tmp_path, tracked)

    index_path = tmp_path / ".codegraph" / "index.json"
    stats1 = build_index(tmp_path, index_path)
    assert index_path.is_file()
    assert stats1.scanned == 7
    assert stats1.parsed == 7
    assert stats1.removed == 0
    assert stats1.errors == 0

    data = load_index(index_path)
    assert "pkg/untracked.py" not in data["files"]
    assert "web/src/ignored.d.ts" not in data["files"]
    assert "website/docs/page.py" not in data["files"]

    # Immediate rebuild with no changes: 0 files parsed.
    stats2 = build_index(tmp_path, index_path)
    assert stats2.parsed == 0
    assert stats2.skipped == 7
    assert stats2.touched_only == 0

    # Changing mtime without changing bytes triggers SHA-256 fallback and skips re-parse.
    helper = tmp_path / "pkg" / "helpers.py"
    st = helper.stat()
    os.utime(helper, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))
    stats3 = build_index(tmp_path, index_path)
    assert stats3.parsed == 0
    assert stats3.touched_only == 1
    assert stats3.skipped == 7

    # Deleting a tracked file prunes it from the index.
    (tmp_path / "web" / "src" / "util.ts").unlink()
    stats4 = build_index(tmp_path, index_path)
    assert stats4.removed == 1
    assert stats4.files_total == 6
    assert query_symbol(load_index(index_path), "formatLabel") == []


def test_python_and_ts_symbols_refs_and_import_resolution(tmp_path):
    tracked = _seed_sample_repo(tmp_path)
    _git_init_and_add(tmp_path, tracked)
    index_path = tmp_path / ".codegraph" / "index.json"
    build_index(tmp_path, index_path)
    data = load_index(index_path)

    # Python definitions & enclosing refs.
    acc = query_symbol(data, "Accumulator", kind="class")
    assert len(acc) == 1 and acc[0]["path"] == "pkg/helpers.py" and acc[0]["line"] == 4
    add_sym = query_symbol(data, "add", kind="method")
    assert len(add_sym) == 1 and add_sym[0]["qualname"] == "Accumulator.add"

    ct_refs = query_refs(data, "compute_total", calls_only=True)
    assert {(r["path"], r["enclosing"]) for r in ct_refs} == {
        ("pkg/helpers.py", "Accumulator.add"),
        ("pkg/runner.py", "run_job"),
    }

    # Python relative & absolute imports + reverse dependents.
    runner_deps = query_deps(data, "pkg/runner.py")
    assert runner_deps["dependencies"] == ["pkg/helpers.py"]
    helpers_deps = query_deps(data, "helpers.py")
    assert helpers_deps["dependents"] == ["pkg/runner.py"]

    # TS/TSX symbols, refs attributed to enclosing class/method, and .js / @/ resolution.
    assert query_symbol(data, "RunConfig", kind="interface")[0]["path"] == "web/src/types.ts"
    assert query_symbol(data, "RunMode", kind="type")[0]["path"] == "web/src/types.ts"
    assert query_symbol(data, "DEFAULT_LIMIT", kind="const")[0]["path"] == "web/src/types.ts"
    assert query_symbol(data, "normalizeTag", kind="function")[0]["path"] == "web/src/util.ts"

    fmt_refs = query_refs(data, "formatLabel", calls_only=True)
    assert len(fmt_refs) == 1
    assert fmt_refs[0]["path"] == "web/src/app.tsx"
    assert fmt_refs[0]["line"] == 8
    assert fmt_refs[0]["enclosing"] == "Panel.render"

    app_deps = query_deps(data, "web/src/app.tsx")
    assert app_deps["dependencies"] == ["web/src/types.ts", "web/src/util.ts"]
    types_deps = query_deps(data, "types.ts")
    assert types_deps["dependents"] == ["web/src/app.tsx"]
    reexport_deps = query_deps(data, "web/src/reexport.ts")
    assert reexport_deps["dependencies"] == ["web/src/util.ts"]
    util_deps = query_deps(data, "util.ts")
    assert util_deps["dependents"] == ["web/src/app.tsx", "web/src/reexport.ts"]


def test_never_touches_hermes_home_and_handles_missing_or_ambiguous_deps(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    fake_home = tmp_path / "home"
    fake_hermes = tmp_path / "hermes_home"
    _write(repo, "a/mod.py", "def alpha():\n    return 1\n")
    _write(repo, "b/mod.py", "def beta():\n    return 2\n")
    _git_init_and_add(repo, ["a/mod.py", "b/mod.py"])

    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("HERMES_HOME", str(fake_hermes))

    index_path = repo / ".codegraph" / "index.json"
    build_index(repo, index_path)
    assert not fake_home.exists()
    assert not fake_hermes.exists()

    data = load_index(index_path)
    ambig = query_deps(data, "mod.py")
    assert ambig["error"] == "ambiguous"
    assert ambig["matches"] == ["a/mod.py", "b/mod.py"]

    missing = query_deps(data, "nonexistent.py")
    assert missing["error"] == "not_found"


def test_unparseable_python_file_recorded_and_cli_json(tmp_path):
    _write(tmp_path, "good.py", "def ok():\n    return 1\n")
    _write(tmp_path, "broken.py", "def bad(:\n    pass\n")
    _git_init_and_add(tmp_path, ["good.py", "broken.py"])

    index_path = tmp_path / "custom-index.json"
    build_res = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.codegraph",
            "--root",
            str(tmp_path),
            "--index",
            str(index_path),
            "--json",
            "build",
        ],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=30,
        check=True,
    )
    stats = json.loads(build_res.stdout)
    assert stats["errors"] == 1
    assert stats["totals"]["files"] == 2

    data = load_index(index_path)
    assert data["files"]["broken.py"]["e"].startswith("SyntaxError:")
    assert data["files"]["broken.py"]["s"] == []

    sym_res = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.codegraph",
            "symbol",
            "ok",
            "--root",
            str(tmp_path),
            "--index",
            str(index_path),
            "--json",
        ],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=30,
        check=True,
    )
    syms = json.loads(sym_res.stdout)
    assert syms[0]["path"] == "good.py"
    assert syms[0]["kind"] == "function"


def test_measure_repository_and_gnu_time_parser(tmp_path, monkeypatch):
    from scripts.codegraph.measure import measure_repository, parse_gnu_time_v

    sample_stderr = (
        "\tCommand being timed: \"python3 -m scripts.codegraph build\"\n"
        "\tUser time (seconds): 1.25\n"
        "\tSystem time (seconds): 0.15\n"
        "\tElapsed (wall clock) time (h:mm:ss or m:ss): 0:01.42\n"
        "\tMaximum resident set size (kbytes): 65536\n"
    )
    metrics = parse_gnu_time_v(sample_stderr)
    assert metrics.wall_seconds == 1.42
    assert metrics.peak_rss_kib == 65536
    assert metrics.user_seconds == 1.25
    assert metrics.sys_seconds == 0.15

    repo = tmp_path / "repo"
    tracked = _seed_sample_repo(repo)
    _write(repo, "README.md", "# sample\n")
    _git_init_and_add(repo, [*tracked, "README.md"])

    out_dir = tmp_path / "reports"
    index_path = tmp_path / "outside" / "index.json"
    summary_path = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_path))

    report = measure_repository(
        repo="org/sample",
        root=repo,
        index_path=index_path,
        out_dir=out_dir,
        symbols=["Accumulator"],
        refs=["compute_total"],
        deps=["pkg/runner.py"],
        use_gnu_time=False,
    )
    assert index_path.is_file()
    assert not (repo / ".codegraph").exists()
    assert report["discovery"]["tracked_files"] == len(tracked) + 1
    assert report["discovery"]["discovery_indexed_files"] == 7
    assert report["cold_build"]["stats"]["parsed"] == 7
    assert report["incremental_build"]["stats"]["parsed"] == 0
    assert (out_dir / "org__sample.json").is_file()
    assert (out_dir / "org__sample.md").is_file()
    assert "CodeGraph Measure: `org/sample`" in summary_path.read_text(encoding="utf-8")


def test_python_subproject_source_roots_and_sqlite_cli_queries(tmp_path):
    from scripts.codegraph.queries import query_deps_db, query_refs_db, query_symbol_db

    files = {
        "backend/main.py": "from core.db import get_db\n\ndef start():\n    return get_db()\n",
        "backend/core/__init__.py": "",
        "backend/core/db.py": "def get_db():\n    return 'conn'\n",
        "backend/api/__init__.py": "",
        "backend/api/router.py": "from core.db import get_db\n\ndef handle():\n    return get_db()\n",
        "tests/backend/test_db.py": "from core.db import get_db\n\ndef test_conn():\n    assert get_db() == 'conn'\n",
        "web/multi.ts": (
            "import type { GammaToken } from './tokens'\n"
            "import {\n"
            "  AlphaToken,\n"
            "  BetaToken,\n"
            "} from './tokens'\n"
            "\n"
            "export function runMulti() {\n"
            "  return AlphaToken;\n"
            "}\n"
        ),
        "web/tokens.ts": "export const AlphaToken = 1;\nexport const BetaToken = 2;\nexport type GammaToken = number;\n",
    }
    for rel, content in files.items():
        _write(tmp_path, rel, content)
    _git_init_and_add(tmp_path, list(files))

    index_path = tmp_path / ".codegraph" / "index.db"
    stats = build_index(tmp_path, index_path)
    assert stats.errors == 0
    assert stats.files_total == len(files)

    db_deps = query_deps_db(index_path, "backend/core/db.py")
    assert db_deps["dependents"] == [
        "backend/api/router.py",
        "backend/main.py",
        "tests/backend/test_db.py",
    ]
    assert query_symbol_db(index_path, "get_db")[0]["path"] == "backend/core/db.py"

    # Multiline and no-semicolon import specifiers must not produce spurious ref hits or hide later defs.
    assert query_symbol_db(index_path, "runMulti")[0]["line"] == 7
    assert query_refs_db(index_path, "BetaToken") == []
    assert query_refs_db(index_path, "GammaToken") == []
    alpha_refs = query_refs_db(index_path, "AlphaToken")
    assert [(r["path"], r["line"]) for r in alpha_refs] == [("web/multi.ts", 8)]

    # Modifying a file updates ref_files and deletes stale postings incrementally.
    _write(
        tmp_path,
        "web/multi.ts",
        "export function runMulti() {\n  return 42;\n}\n",
    )
    stats2 = build_index(tmp_path, index_path)
    assert stats2.parsed == 1
    assert query_refs_db(index_path, "AlphaToken") == []
