---
title: "CodeGraph Indexer"
description: "Lightweight stdlib-only static symbol, reference, and dependency index CLI for Hermes contributors"
---

# CodeGraph Indexer

CodeGraph (`scripts/codegraph/`) provides a zero-daemon, stdlib-only static index over git-tracked Python and TypeScript/TSX/JS files, writing `.codegraph/index.db` (SQLite, gitignored). It never touches `~/.hermes` or profile state and operates strictly under `--root` and `--index`.

## Commands

Run via Python module execution or the `just` recipe:

```bash
python3 -m scripts.codegraph build
python3 -m scripts.codegraph symbol AIAgent
python3 -m scripts.codegraph refs get_hermes_home --calls-only
python3 -m scripts.codegraph deps agent/prompt_builder.py

# Or via just:
just codegraph build
just codegraph symbol AIAgent --json
```

Common flags on all subcommands: `--root <dir>`, `--index <path>`, and `--json`.

## What Is Indexed

- **Python (`ast`)**: `module`, `class`, `function`, and `method` definitions with line ranges; relative and absolute imports resolved to repo files; `call` and identifier `ref` sites attributed to their enclosing definition. Files with `SyntaxError` or `ValueError` are recorded with `parse_error` and skipped without failing the build.
- **TypeScript / TSX / JS (regex/tokenizer)**: `function`, `class`, `interface`, `type`, `enum`, and top-level `const` declarations; `import` / `export ... from` / static `import()` specifiers resolved via relative paths and `tsconfig*.json` `paths` aliases; references attributed to the enclosing declaration.
- **Incremental updates**: uses `git ls-files` (excluding `website/`, `node_modules/`, `*.d.ts`, `*.generated.ts`, minified files, lockfiles, and binary/data assets), short-circuiting unchanged files via `(mtime_ns, size)` with SHA-256 fallback and pruning deleted files.

## Known Blind Spots

- Dynamic dispatch (`getattr`, `importlib`, runtime monkeypatching).
- Plugin/registry hooks and string-based tool or command registration.
- Complex TypeScript constructs (computed names, conditional types, dynamic `import(expr)`), since TS/TSX parsing is intentionally heuristic and stdlib-only.
