# Third-Party Notices

This file covers the third-party software redistributed in this repository's
published container image (distributed as a split `docker save` tarball on
GitHub Releases, not via a container registry) and, where noted, in the
source tree itself. Each release also attaches the consolidated notices
file extracted from that exact image build, for reading without loading the
image; that attachment supplements the in-image copy below, which is the
copy that travels with the image if the tarball is redistributed.

In the published image, the consolidated notices file is at:

- `/usr/share/doc/custom-hermes/THIRD-PARTY-NOTICES` (canonical)
- `/opt/hermes/THIRD-PARTY-NOTICES` (same content, next to the application)

The in-image file consists of this document followed by a generated appendix
produced at image-build time by `docker/generate_third_party_notices.py`.
The appendix inventories what is actually installed in that image build —
Debian packages, Python distributions in the sealed virtual environment, and
Node.js packages shipped as files — with each component's declared licence
and the in-image path of its licence/copyright file where one is present.
Because the appendix is generated from the installed tree, it stays correct
as dependencies change; this document covers the components whose licences
need a curated explanation rather than a package-metadata line.

## This project

- Upstream Hermes Agent code is MIT licensed, Copyright (c) 2025 Nous
  Research. The full licence text is in `LICENSE` in the source tree and at
  `/opt/hermes/LICENSE` and `/usr/share/doc/custom-hermes/LICENSE` in the
  image.
- Modifications and additions in this fork are all rights reserved (see the
  License section of `README.md`). That reservation applies only to the
  fork's own modifications; it does not change the licence of upstream code
  or of any third-party component listed here.

## Bundled components (curated)

| Component | Licence | Notes / source |
| --- | --- | --- |
| Debian 13 (trixie) base system and APT-installed packages (incl. git, OpenSSH client, Docker CLI, tmux, GCC/G++, CMake, Python 3, Chromium system libraries) | Various (GPL, LGPL, MIT, BSD, Apache-2.0, MPL, etc., per package) | Each Debian package's copyright and licence text is at `/usr/share/doc/<package>/copyright` in the image; the generated appendix lists every installed package and whether that file is present. Sources: <https://www.debian.org> / `apt-get source <package>` |
| SQLite (built from the pinned autoconf tarball, `/usr/local/lib/libsqlite3.so.*`) | Public domain | <https://sqlite.org/copyright.html> |
| s6-overlay (incl. s6, skalibs, execline) | ISC | <https://github.com/just-containers/s6-overlay>, <https://skarnet.org/software/> |
| Chromium (Chrome for Testing build staged by PM under `/opt/hermes/tools`) | BSD-3-Clause and other third-party licences | Chromium's own licence and third-party notices ship inside the staged browser directory (listed in the generated appendix). <https://www.chromium.org> |
| Node.js | MIT, plus bundled dependencies under their own licences | Licence file ships in the staged Node.js tree under `/opt/hermes/tools` (listed in the generated appendix). <https://nodejs.org> |
| npm | Artistic License 2.0 | <https://github.com/npm/cli> |
| Python (python-build-standalone CPython) | PSF License, plus bundled components under their own licences | Licence files ship in the staged Python tree under `/opt/hermes/tools` (listed in the generated appendix). <https://www.python.org> |
| uv | MIT OR Apache-2.0 | <https://github.com/astral-sh/uv> |
| ripgrep | MIT OR Unlicense | <https://github.com/BurntSushi/ripgrep> |
| FFmpeg (BtbN `linux64-gpl` build staged by PM) | GPL-3.0 | This is a GPL build of FFmpeg (configured with GPL components enabled), not an LGPL-only build. Licence file ships in the staged FFmpeg tree under `/opt/hermes/tools` (listed in the generated appendix). Source: <https://ffmpeg.org/download.html> and the exact build recipe at <https://github.com/BtbN/FFmpeg-Builds> |
| TypeScript (`/opt/hermes/node_modules/typescript`) | Apache-2.0 | Licence text at `/opt/hermes/node_modules/typescript/LICENSE.txt` in the image. <https://github.com/microsoft/TypeScript> |
| Photon iMessage sidecar dependencies (`plugins/platforms/photon/sidecar/node_modules`, incl. spectrum-ts) | Mostly MIT, Apache-2.0, BSD-2-Clause, ISC (per package) | Each package's declared licence is in the generated appendix; licence files ship inside each package directory. Versions are pinned by `plugins/platforms/photon/sidecar/package-lock.json`, which is also in the image. |

Exact versions and download URLs for the PM-staged tools (Chromium, Node.js,
npm, Python, uv, ripgrep, FFmpeg) are pinned in `pm/lock.json`, which is
shipped in the image at `/opt/hermes/pm/lock.json`.

## Python dependencies

The image's sealed virtual environment (`/opt/hermes/.venv`) contains the
core dependencies from `pyproject.toml` plus the `all`, `messaging`, `otlp`,
`anthropic`, `bedrock`, `azure-identity`, `matrix`, `matrix-e2ee`,
`google-chat`, `fal`, and `documents` extras, resolved by `uv.lock` (both
files ship in the image at `/opt/hermes/pyproject.toml` and
`/opt/hermes/uv.lock`). These are predominantly MIT, Apache-2.0, and BSD
licensed; some carry MPL-2.0, LGPL, or PSF terms — the generated appendix
gives the declared licence of every installed distribution individually, so
no summary here substitutes for it. Each distribution's licence text, where
the wheel ships one, is under its
`/opt/hermes/.venv/lib/python*/site-packages/<name>-<version>.dist-info/`
directory (`licenses/` subdirectory or `LICENSE*` file); the appendix lists
the exact path per distribution.

## JavaScript bundles

The dashboard (`hermes_cli/web_dist`), TUI (`ui-tui`), and webapp
(`apps/desktop/dist-webapp`) front ends are prebuilt bundles. Their
dependencies (React, xterm.js, Tailwind CSS, CodeMirror, and others —
predominantly MIT, with some Apache-2.0 and ISC) are not shipped as a
`node_modules` tree; they are enumerated, with exact versions, in
`pnpm-lock.yaml` and the workspace `package.json` files, which ship in the
image at `/opt/hermes/pnpm-lock.yaml` and under `/opt/hermes/web`,
`/opt/hermes/ui-tui`, and `/opt/hermes/apps`. Licence texts for those
packages are available from their npm registry entries as referenced by the
lockfile.

## In-tree third-party material

Some directories in the source tree carry their own licence files, which are
copied into the image with the source (for example
`plugins/hermes-achievements/LICENSE`, `plugins/security-guidance/LICENSE`
and `NOTICE`, `skills/creative/humanizer/LICENSE`,
`skills/productivity/pdf/LICENSE`, and `scripts/whatsapp-bridge/PASSKEY-LICENSE`).
Those files govern their respective directories and are not superseded by
this document.

## Licence texts

The MIT, BSD, ISC, and Apache-2.0 components above are redistributed with
their copyright notices and licence texts either in the in-image paths
named here and in the generated appendix, or — for the Debian packages — in
`/usr/share/doc/<package>/copyright`. Apache-2.0 components' `NOTICE` files,
where the upstream distribution provides one, ship alongside their licence
files in the same directories. Full texts of the common licences are also
available at <https://opensource.org/licenses/MIT>,
<https://opensource.org/licenses/BSD-3-Clause>,
<https://opensource.org/licenses/ISC>,
<https://www.apache.org/licenses/LICENSE-2.0>, and
<https://www.gnu.org/licenses/gpl-3.0.html>.

No warranty is provided for any third-party component; see each component's
licence for its disclaimer.
