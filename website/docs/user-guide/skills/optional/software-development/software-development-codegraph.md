---
title: "Codegraph — Query repo symbols, references, and file dependencies"
sidebar_label: "Codegraph"
description: "Query repo symbols, references, and file dependencies"
---

{/* This page is auto-generated from the skill's SKILL.md by website/scripts/generate-skill-docs.py. Edit the source SKILL.md, not this page. */}

# Codegraph

Query repo symbols, references, and file dependencies.

## Skill metadata

| | |
|---|---|
| Source | Optional — install with `hermes skills install official/software-development/codegraph` |
| Path | `optional-skills/software-development/codegraph` |
| Version | `1.0.0` |
| Author | Hermes Agent |
| License | MIT |
| Platforms | linux, macos, windows |
| Tags | `code-navigation`, `ast`, `symbols`, `dependencies`, `python`, `typescript` |
| Related skills | [`ast-grep`](../../optional/software-development/software-development-ast-grep.md), [`systematic-debugging`](../../bundled/software-development/software-development-systematic-debugging.md) |

## Reference: full SKILL.md

:::info
The following is the complete skill definition that Hermes loads when this skill is triggered. This is what the agent sees as instructions when the skill is active.
:::

# CodeGraph Skill

CodeGraph builds and queries a local static SQLite index (`.codegraph/index.db`) over git-tracked Python and TypeScript/TSX/JS source files using Python stdlib only. It does not run a background daemon and never reads or writes `~/.hermes` or any user profile state.

## When to Use

Use CodeGraph via `terminal` instead of `search_files` when the question is structural:

- Finding where a class, function, method, interface, type, or exported constant is defined (`symbol`).
- Tracing call sites or identifier references together with their enclosing definition (`refs`).
- Checking which internal modules a file imports and which files depend on it (`deps`).

Switch to `search_files` and `read_file` when searching string literals, comments, YAML keys, Markdown docs, or dynamic registrations.

## Prerequisites

- Python 3.11+ and `git` on `PATH` (no extra packages or Node toolchain required).
- Run commands from the repository root, or pass `--root <path>` and `--index <path>`.

## How to Run

```bash
# Build or incrementally update .codegraph/index.db
python3 -m scripts.codegraph build

# Look up definitions (exact match, prefix, or kind filter)
python3 -m scripts.codegraph symbol build_system_prompt
python3 -m scripts.codegraph symbol Gateway --prefix --kind class

# Find references attributed to their enclosing definition
python3 -m scripts.codegraph refs get_hermes_home --calls-only

# Inspect imports, internal dependencies, and reverse dependents
python3 -m scripts.codegraph deps agent/prompt_builder.py
```

Add `--json` on any command for machine-readable output, and `--full` on `build` to ignore cached file metadata.

## Quick Reference

| Subcommand | Purpose | Key Flags |
|---|---|---|
| `build` | Index tracked Python and TS/TSX/JS files | `--full`, `--root`, `--index`, `--json` |
| `symbol <name>` | Find definitions with line numbers | `--kind`, `--prefix`, `--limit` |
| `refs <name>` | Find references and enclosing scopes | `--calls-only`, `--limit` |
| `deps <file>` | Show imports and reverse dependents | `--root`, `--index`, `--json` |

## Procedure

1. Run `python3 -m scripts.codegraph build` via `terminal` once per session or after edits; unchanged files short-circuit on `(mtime_ns, size)` with SHA-256 fallback.
2. Query `symbol` first to jump straight to definitions, then `read_file` on the reported line range.
3. Run `deps` before refactoring a module to see every tracked internal importer (`dependents`).
4. Combine `refs` with `search_files` when hunting dynamic call sites or string references.

## Pitfalls

Static indexing cannot observe runtime or dynamic patterns:

- **Dynamic dispatch and reflection:** `getattr(...)`, `importlib.import_module(...)`, monkeypatching, and dynamic property lookups do not appear as static references or dependencies.
- **Plugin and registry wiring:** String-based tool registration, entry-point discovery, `plugins/` hook wiring, and `COMMAND_REGISTRY` entries are invisible to static call graphs; inspect them with `search_files`.
- **TypeScript approximation:** TS/TSX/JS parsing uses a comment/string-stripping regex scanner without a full compiler AST, so complex generic signatures, computed property names, and dynamic `import(expr)` specifiers are approximate or omitted.
- **Scope exclusions:** Only git-tracked source files are indexed (`website/`, `node_modules/`, `*.d.ts`, `*.generated.ts`, minified bundles, lockfiles, and data/assets are skipped).

## Verification

Confirm the index reflects recent edits by checking `parsed` and `removed` counts in `build --json` output, and verify reported `symbol` or `refs` lines directly with `read_file`.
