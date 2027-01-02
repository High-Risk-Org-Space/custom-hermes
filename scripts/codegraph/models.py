"""Frozen data models and compact JSON serialization for CodeGraph."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

SCHEMA_VERSION = 1

_REF_KIND_TO_CODE: dict[str, int] = {"call": 0, "ref": 1}
_CODE_TO_REF_KIND: tuple[str, ...] = ("call", "ref")


@dataclass(frozen=True, slots=True)
class SymbolRecord:
    """A symbol definition extracted from a source file."""

    name: str
    qualname: str
    kind: str
    line: int
    end_line: int
    signature: str
    exported: bool = True

    def to_compact(self) -> list[Any]:
        return [
            self.name,
            self.qualname,
            self.kind,
            self.line,
            self.end_line,
            self.signature,
            1 if self.exported else 0,
        ]

    @classmethod
    def from_compact(cls, row: list[Any]) -> SymbolRecord:
        return cls(
            name=str(row[0]),
            qualname=str(row[1]),
            kind=str(row[2]),
            line=int(row[3]),
            end_line=int(row[4]),
            signature=str(row[5]),
            exported=bool(row[6]),
        )


@dataclass(frozen=True, slots=True)
class ImportRecord:
    """An import or re-export statement with optional resolved repo paths."""

    target: str
    names: tuple[str, ...]
    line: int
    is_relative: bool
    kind: str
    resolved: tuple[str, ...] = ()

    def with_resolved(self, resolved: tuple[str, ...]) -> ImportRecord:
        return ImportRecord(
            target=self.target,
            names=self.names,
            line=self.line,
            is_relative=self.is_relative,
            kind=self.kind,
            resolved=resolved,
        )

    def to_compact(self) -> list[Any]:
        return [
            self.target,
            list(self.names),
            self.line,
            1 if self.is_relative else 0,
            self.kind,
            list(self.resolved),
        ]

    @classmethod
    def from_compact(cls, row: list[Any]) -> ImportRecord:
        return cls(
            target=str(row[0]),
            names=tuple(str(n) for n in row[1]),
            line=int(row[2]),
            is_relative=bool(row[3]),
            kind=str(row[4]),
            resolved=tuple(str(p) for p in row[5]),
        )


@dataclass(frozen=True, slots=True)
class RefRecord:
    """A symbol reference attributed to its enclosing definition."""

    name: str
    line: int
    kind: str
    enclosing: str


@dataclass(frozen=True, slots=True)
class FileEntry:
    """Indexed state and parsed artifacts for one tracked source file."""

    path: str
    lang: str
    mtime_ns: int
    size: int
    sha256: str
    symbols: tuple[SymbolRecord, ...]
    imports: tuple[ImportRecord, ...]
    refs: tuple[RefRecord, ...]
    parse_error: str | None = None

    def to_compact(self) -> dict[str, Any]:
        scopes: list[str] = []
        scope_ids: dict[str, int] = {}
        compact_refs: list[list[Any]] = []
        for ref in self.refs:
            idx = scope_ids.get(ref.enclosing)
            if idx is None:
                idx = len(scopes)
                scope_ids[ref.enclosing] = idx
                scopes.append(ref.enclosing)
            compact_refs.append([ref.name, ref.line, _REF_KIND_TO_CODE.get(ref.kind, 1), idx])

        payload: dict[str, Any] = {
            "l": self.lang,
            "m": self.mtime_ns,
            "z": self.size,
            "h": self.sha256,
            "s": [sym.to_compact() for sym in self.symbols],
            "i": [imp.to_compact() for imp in self.imports],
            "sc": scopes,
            "r": compact_refs,
        }
        if self.parse_error is not None:
            payload["e"] = self.parse_error
        return payload

    @classmethod
    def from_compact(cls, path: str, data: dict[str, Any]) -> FileEntry:
        scopes = data.get("sc") or ()
        refs = tuple(
            RefRecord(
                name=str(row[0]),
                line=int(row[1]),
                kind=_CODE_TO_REF_KIND[int(row[2])] if isinstance(row[2], int) else str(row[2]),
                enclosing=str(scopes[row[3]]) if isinstance(row[3], int) else str(row[3]),
            )
            for row in data.get("r", ())
        )
        return cls(
            path=path,
            lang=str(data["l"]),
            mtime_ns=int(data["m"]),
            size=int(data["z"]),
            sha256=str(data["h"]),
            symbols=tuple(SymbolRecord.from_compact(row) for row in data.get("s", ())),
            imports=tuple(ImportRecord.from_compact(row) for row in data.get("i", ())),
            refs=refs,
            parse_error=data.get("e"),
        )


@dataclass(frozen=True, slots=True)
class BuildStats:
    """Summary metrics emitted by ``build_index``."""

    index_path: str
    elapsed_ms: float
    index_bytes: int
    full: bool
    scanned: int
    parsed: int
    skipped: int
    touched_only: int
    removed: int
    errors: int
    files_total: int
    symbols_total: int
    imports_total: int
    resolved_imports: int
    refs_total: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index_path,
            "elapsed_ms": self.elapsed_ms,
            "index_bytes": self.index_bytes,
            "full": self.full,
            "scanned": self.scanned,
            "parsed": self.parsed,
            "skipped": self.skipped,
            "touched_only": self.touched_only,
            "removed": self.removed,
            "errors": self.errors,
            "totals": {
                "files": self.files_total,
                "symbols": self.symbols_total,
                "imports": self.imports_total,
                "resolved_imports": self.resolved_imports,
                "refs": self.refs_total,
            },
        }
