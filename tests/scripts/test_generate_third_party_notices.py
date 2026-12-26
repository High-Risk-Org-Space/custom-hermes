"""Unit tests for docker/generate_third_party_notices.py (stdlib only, no Docker)."""

from __future__ import annotations

import json
import stat
from pathlib import Path

from docker import generate_third_party_notices as notices


def test_is_licence_file_matches_case_insensitive_prefixes():
    for name in ("LICENSE", "licence.md", "COPYING.txt", "Notice", "COPYRIGHT"):
        assert notices.is_licence_file(name) is True
    for name in ("README.md", "main.py", "my-license.txt"):
        assert notices.is_licence_file(name) is False


def test_licence_from_classifiers_extracts_only_license_entries():
    classifiers = [
        "Programming Language :: Python :: 3.11",
        "License :: OSI Approved :: MIT License",
        "License :: OSI Approved :: Apache Software License",
    ]
    assert notices.licence_from_classifiers(classifiers) == (
        "MIT License; Apache Software License"
    )
    assert notices.licence_from_classifiers(["Topic :: Software Development"]) is None


def test_node_packages_skips_malformed_and_parses_licence_variants(tmp_path: Path):
    nm = tmp_path / "node_modules"
    for rel, content in [
        ("non-dict-list/package.json", "[]"),
        ("non-dict-null/package.json", "null"),
        ("bad-json/package.json", "{not json"),
        ("missing-name/package.json", json.dumps({"version": "1.0.0"})),
        ("str-lic/package.json", json.dumps({"name": "alpha", "version": "1.0.0", "license": "MIT"})),
        (
            "dict-lic/package.json",
            json.dumps({"name": "beta", "version": "2.0.0", "license": {"type": "ISC"}}),
        ),
        (
            "list-lic/package.json",
            json.dumps(
                {
                    "name": "gamma",
                    "version": "3.0.0",
                    "licenses": [{"type": "MIT"}, "Apache-2.0"],
                }
            ),
        ),
        (
            "empty-dict-type/package.json",
            json.dumps({"name": "delta", "version": "4.0.0", "license": {"type": ""}}),
        ),
        (
            "null-dict-type/package.json",
            json.dumps({"name": "epsilon", "version": "5.0.0", "license": {"type": None}}),
        ),
        (
            "empty-list-dict/package.json",
            json.dumps({"name": "zeta", "version": "6.0.0", "licenses": [{}]}),
        ),
        (
            "empty-list-str/package.json",
            json.dumps({"name": "eta", "version": "7.0.0", "licenses": [""]}),
        ),
    ]:
        target = nm / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    assert notices.node_packages(tmp_path) == [
        ("alpha", "1.0.0", "MIT"),
        ("beta", "2.0.0", "ISC"),
        ("delta", "4.0.0", "unknown"),
        ("epsilon", "5.0.0", "unknown"),
        ("eta", "7.0.0", "unknown"),
        ("gamma", "3.0.0", "MIT; Apache-2.0"),
        ("zeta", "6.0.0", "unknown"),
    ]


def test_python_distributions_prefers_expression_then_license_then_classifiers(tmp_path: Path):
    site = tmp_path / ".venv" / "lib" / "python3.11" / "site-packages"
    for dist_name, metadata, lic_name in [
        (
            "expr-1.0.dist-info",
            "Name: expr\nVersion: 1.0\nLicense-Expression: MIT OR Apache-2.0\nLicense: Ignored\n",
            "LICENSE",
        ),
        (
            "plain-2.0.dist-info",
            "Name: plain\nVersion: 2.0\nLicense: BSD-3-Clause\n",
            None,
        ),
        (
            "clf-3.0.dist-info",
            "Name: clf\nVersion: 3.0\nClassifier: License :: OSI Approved :: MPL 2.0\n",
            None,
        ),
    ]:
        dist_dir = site / dist_name
        dist_dir.mkdir(parents=True, exist_ok=True)
        (dist_dir / "METADATA").write_text(metadata, encoding="utf-8")
        if lic_name:
            (dist_dir / lic_name).write_text("text", encoding="utf-8")

    result = notices.python_distributions(tmp_path)
    assert [(name, version, lic) for name, version, lic, _ in result] == [
        ("clf", "3.0", "MPL 2.0"),
        ("expr", "1.0", "MIT OR Apache-2.0"),
        ("plain", "2.0", "BSD-3-Clause"),
    ]
    expr_files = result[1][3]
    assert len(expr_files) == 1 and expr_files[0].endswith("expr-1.0.dist-info/LICENSE")


def test_main_requires_preamble_and_writes_readable_output(tmp_path: Path, monkeypatch):
    out = tmp_path / "out" / "THIRD-PARTY-NOTICES"
    assert notices.main(["--root", str(tmp_path), "--out", str(out)]) == 1
    assert not out.exists()

    (tmp_path / "THIRD-PARTY-NOTICES.md").write_text("# Notices\n", encoding="utf-8")
    monkeypatch.setattr(notices, "debian_packages", list)
    assert notices.main(["--root", str(tmp_path), "--out", str(out)]) == 0
    text = out.read_text(encoding="utf-8")
    assert text.startswith("# Notices\n")
    assert "# Generated appendix" in text
    assert stat.S_IMODE(out.stat().st_mode) == 0o644
