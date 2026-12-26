#!/usr/bin/env python3
"""Generate the consolidated third-party notices file for the Docker image.

Runs at image-build time (see Dockerfile). The output is the curated
THIRD-PARTY-NOTICES.md from the source tree followed by a generated appendix
inventorying what is actually installed in the image:

- Debian packages (dpkg-query), with /usr/share/doc/<pkg>/copyright presence
- Python distributions in the sealed venv (dist-info METADATA licence fields
  and shipped licence-file paths)
- Node.js packages shipped as files (package.json licence fields)
- Licence/copyright files inside the PM-staged tool store

Stdlib only. Per-package parse failures are recorded as "unknown" rather
than failing the build; a missing curated preamble or an unwritable output
path is fatal, so the image never ships without notices silently.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from email.parser import Parser
from pathlib import Path

LICENCE_FILE_PREFIXES = ("license", "licence", "copying", "notice", "copyright")


def is_licence_file(name: str) -> bool:
    return name.lower().startswith(LICENCE_FILE_PREFIXES)


def debian_packages() -> list[tuple[str, str, bool]]:
    """Return (package, version, copyright_file_present) for dpkg packages."""
    try:
        out = subprocess.run(
            ["dpkg-query", "-W", "-f=${Package}\t${Version}\n"],
            capture_output=True,
            text=True,
            timeout=120,
            check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    packages = []
    for line in out.splitlines():
        name, _, version = line.partition("\t")
        if not name:
            continue
        # Multi-arch entries are "name:amd64"; the doc dir is plain "name".
        doc_dir = name.split(":", 1)[0]
        present = Path(f"/usr/share/doc/{doc_dir}/copyright").is_file()
        packages.append((name, version, present))
    return sorted(packages)


def python_distributions(root: Path) -> list[tuple[str, str, str, list[str]]]:
    """Return (name, version, licence, licence_file_paths) per dist-info."""
    dists: dict[tuple[str, str], tuple[str, list[str]]] = {}
    for site_packages in sorted(root.glob(".venv/lib/python*/site-packages")):
        for dist_info in sorted(site_packages.glob("*.dist-info")):
            metadata = dist_info / "METADATA"
            if not metadata.is_file():
                continue
            try:
                headers = Parser().parsestr(
                    metadata.read_text(encoding="utf-8", errors="replace"),
                    headersonly=True,
                )
            except Exception:
                continue
            name = headers.get("Name") or dist_info.name
            version = headers.get("Version") or "unknown"
            licence = (
                headers.get("License-Expression")
                or headers.get("License")
                or licence_from_classifiers(headers.get_all("Classifier") or [])
                or "unknown (see licence files)"
            )
            licence = " ".join(str(licence).split())
            files = [
                str(path)
                for path in sorted(dist_info.rglob("*"))
                if path.is_file() and is_licence_file(path.name)
            ]
            dists[(name, version)] = (licence, files)
    return [
        (name, version, licence, files)
        for (name, version), (licence, files) in sorted(dists.items())
    ]


def licence_from_classifiers(classifiers: list[str]) -> str | None:
    licences = [
        c.rsplit("::", 1)[-1].strip()
        for c in classifiers
        if c.startswith("License ::")
    ]
    return "; ".join(licences) or None


def node_packages(root: Path) -> list[tuple[str, str, str]]:
    """Return (name, version, licence) for shipped node_modules packages."""
    search_roots = [
        root / "node_modules",
        root / "plugins/platforms/photon/sidecar/node_modules",
    ]
    packages: dict[tuple[str, str], str] = {}
    for search_root in search_roots:
        if not search_root.is_dir():
            continue
        for manifest in sorted(search_root.rglob("package.json")):
            if "node_modules" not in manifest.parts:
                continue
            try:
                data = json.loads(manifest.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            name = data.get("name")
            if not name:
                continue
            version = str(data.get("version") or "unknown")
            licence = data.get("license") or data.get("licenses") or "unknown"
            if isinstance(licence, list):
                licence = "; ".join(
                    str(item.get("type") or "unknown") if isinstance(item, dict)
                    else str(item)
                    for item in licence
                ) or "unknown"
            elif isinstance(licence, dict):
                licence = str(licence.get("type") or "unknown")
            packages[(str(name), version)] = str(licence)
    return [
        (name, version, licence)
        for (name, version), licence in sorted(packages.items())
    ]


def tool_licence_files(root: Path) -> list[str]:
    """Licence/copyright files inside the PM-staged tool store."""
    tools = root / "tools"
    if not tools.is_dir():
        return []
    return sorted(
        str(path)
        for path in tools.rglob("*")
        if path.is_file() and is_licence_file(path.name)
    )


def render(root: Path, preamble: str) -> str:
    lines = [preamble.rstrip(), "", "---", "", "# Generated appendix", ""]
    lines.append(
        "Generated at image-build time from the installed tree by "
        "`docker/generate_third_party_notices.py`. "
        "Licence strings below are as declared by each package's own "
        "metadata; the licence text itself is at the path given, or in "
        "the package's directory where no path is listed."
    )
    lines.append("")

    packages = debian_packages()
    lines.append(f"## Debian packages ({len(packages)} installed)")
    lines.append("")
    if packages:
        missing = [name for name, _, present in packages if not present]
        lines.append(
            "Copyright/licence text for each package is at "
            "`/usr/share/doc/<package>/copyright` in this image "
            f"({len(packages) - len(missing)} of {len(packages)} present"
            + (f"; missing for: {', '.join(missing)}" if missing else "")
            + ")."
        )
        lines.append("")
        for name, version, present in packages:
            marker = "" if present else "  [copyright file MISSING]"
            lines.append(f"- {name} {version}{marker}")
    else:
        lines.append("dpkg-query unavailable at build time; see "
                     "`/usr/share/doc/*/copyright` in this image.")
    lines.append("")

    dists = python_distributions(root)
    lines.append(f"## Python distributions ({len(dists)} installed)")
    lines.append("")
    for name, version, licence, files in dists:
        lines.append(f"- {name} {version} — {licence}")
        for path in files:
            lines.append(f"  - licence file: `{path}`")
    lines.append("")

    nodes = node_packages(root)
    lines.append(f"## Node.js packages shipped as files ({len(nodes)})")
    lines.append("")
    for name, version, licence in nodes:
        lines.append(f"- {name} {version} — {licence}")
    lines.append("")

    tool_files = tool_licence_files(root)
    lines.append("## Licence files in the staged tool store")
    lines.append("")
    lines.append(
        "Chromium, Node.js, Python, FFmpeg, uv, ripgrep, and npm are staged "
        "under `/opt/hermes/tools` (versions pinned in "
        "`/opt/hermes/pm/lock.json`). Licence/copyright files found there:"
    )
    lines.append("")
    if tool_files:
        lines.extend(f"- `{path}`" for path in tool_files)
    else:
        lines.append("- (none found; see the curated table above)")
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default="/opt/hermes",
                        help="application root inside the image")
    parser.add_argument(
        "--out",
        action="append",
        required=True,
        help="output path (repeatable; parent dirs are created)",
    )
    args = parser.parse_args(argv)

    root = Path(args.root)
    preamble_path = root / "THIRD-PARTY-NOTICES.md"
    if not preamble_path.is_file():
        print(f"error: curated preamble missing: {preamble_path}",
              file=sys.stderr)
        return 1
    content = render(root, preamble_path.read_text(encoding="utf-8"))
    for out in args.out:
        path = Path(out)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        path.chmod(0o644)
        print(f"wrote {path} ({len(content)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
