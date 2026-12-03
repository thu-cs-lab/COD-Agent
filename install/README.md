# COD-Agent installers

This folder holds the **templates** of the files in the course-files bundle
(`COD-Agent-<version>.zip`, published in the course files on 网络学堂; see
[docs/cod-agent/ta-guide.md](../docs/cod-agent/ta-guide.md)):

| File | Platform | How students run it (after extracting the zip) |
| --- | --- | --- |
| `install.cmd` | Windows | double-click; runs `install.ps1` from the same folder with `powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File` and pauses at the end |
| `install.ps1` | Windows PowerShell 5.1+ / PowerShell 7 | through `install.cmd`, or `powershell -ExecutionPolicy Bypass -File .\install.ps1` |
| `install.sh` | macOS, Linux (POSIX `sh`) | `sh install.sh` in the extracted folder (or `sh ` and drag the file into the terminal) |
| `README.txt` | all | the Chinese quick guide at the top of the bundle |

The installer templates cannot be run from the repository: they stop at their
first check because the SHA-256 placeholders are not filled in. The bundle is
rendered by `scripts/build_cod_agent_release.py`:

```sh
uv run python scripts/build_cod_agent_release.py --out /tmp/cod-agent-2026.12.0
```

It writes `COD-Agent-<version>/` and `COD-Agent-<version>.zip` into `--out`:
the wheel, `constraints.txt`, the three rendered installers, `README.txt`,
`student-guide.md`, `course-docs/` (the course docs search index with its
`source.json`), `release.json` and `SHA256SUMS`. The course docs index is
downloaded at build time for internal course use only; it is never committed
to this repository (`--docs-index FILE` uses a saved copy, `--no-docs` leaves
it out, and CI builds with the synthetic `tests/fixtures/cod_agent/docs/`
index).

## What the installers do

1. Check the platform (no root on macOS/Linux; Git Bash/MSYS is sent to
   `install.cmd`) and find the bundle folder: `COD_AGENT_BUNDLE_DIR` (set by
   `install.cmd`), else the script's own folder.
2. Check the SHA-256 digests of the wheel and `constraints.txt` next to the
   script (uv does not verify digests of a local wheel). A missing or damaged
   file stops the installer before it installs uv, Python or COD-Agent and
   before it changes any shell file or `PATH`; the message tells the student
   to download and extract the zip again.
3. Use `uv` from `PATH` (or the official installer's default folders) when it
   is at least the minimum version; otherwise run the official uv installer
   (`https://astral.sh/uv/install.sh` / `install.ps1`, which downloads uv from
   GitHub). On Windows the official installer runs in a child
   `powershell.exe -ExecutionPolicy Bypass`. The official installer adds uv's
   folder to the shell startup files (Windows: the user `PATH`) itself unless
   `COD_AGENT_NO_MODIFY_PATH=1` is set.
4. `uv python install --no-bin` (and `--no-registry` on Windows) for the pinned
   Python: 3.11, or 3.12 on Windows on ARM64 (PyYAML has no cp311 win_arm64
   wheel). If the default Python mirror fails, it retries once with uv's
   official download source.
5. `uv tool install --force --reinstall-package agent-libos --managed-python
   --python <pinned> --compile-bytecode --link-mode copy --constraints
   <bundle>/constraints.txt <bundle>/<wheel>`, then run `cod-agent --version`
   as a smoke test and `uv tool update-shell` so new terminals find
   `cod-agent`.
6. Import `course-docs/` into the per-user docs cache with
   `cod-agent docs import <bundle>/course-docs` (a newer cache, for example
   one refreshed by `cod-agent docs update`, is kept). A failed import, or a
   bundle without `course-docs/`, only prints a note: the tutor works with its
   built-in cards and `cod-agent docs update` downloads the index later. Then
   print the next steps in Chinese.

Running the installer of a newer bundle updates an installation.
`--reinstall-package` matters because the wheel file name follows the Agent
libOS version, which can stay the same across COD-Agent releases. Nothing is
cached from the bundle, so the extracted folder can be deleted afterwards.

The uv tool is named after the distribution, `agent-libos`; it installs four
commands: `cod-agent`, `agent-libos`, `agent-libos-gui-server` and
`agent-libos-migrate-tool-groups`. Uninstall with `uv tool uninstall agent-libos`.

## Placeholders

The build script substitutes these markers in `install.sh` and `install.ps1`;
every value is restricted to `[A-Za-z0-9._~:/%+-]` because it sits inside
single quotes in both scripts.

| Marker | Value |
| --- | --- |
| `@@VERSION@@` | `cod_agent.__version__`, also the bundle folder and zip name |
| `@@AGENT_LIBOS_VERSION@@` | `project.version` from `pyproject.toml` |
| `@@TOOL_NAME@@` | distribution name (`agent-libos`) |
| `@@WHEEL_NAME@@`, `@@WHEEL_SHA256@@` | built wheel and its digest |
| `@@CONSTRAINTS_SHA256@@` | digest of `constraints.txt` |
| `@@DOCS_DIR@@` | `course-docs`, the docs folder in the bundle |
| `@@PYTHON@@`, `@@PYTHON_WINDOWS_ARM64@@` | `3.11`, `3.12` (the latter only in `install.ps1`) |
| `@@DEFAULT_INDEX@@` | `https://pypi.tuna.tsinghua.edu.cn/simple` |
| `@@PYTHON_MIRROR@@` | `https://mirror.nju.edu.cn/github-release/astral-sh/python-build-standalone` |
| `@@UV_MIN_VERSION@@` | oldest uv with every option used (`0.8.0`) |

The build fails when a template lacks a required marker, uses an unknown one,
or still contains `@@` after rendering, so comments in the templates must not
spell markers. `README.txt` has its own two markers, `@@VERSION@@` and
`@@DOCS_NOTICE@@` (the internal-use notice); without docs the build drops its
last section, which starts at the line `课程文档索引`.

`install.ps1` must be pure ASCII after rendering: Windows PowerShell 5.1 reads
a `.ps1` file without a byte order mark in the ANSI code page. All Chinese
text lives between `# BEGIN COD-AGENT MESSAGES` and `# END COD-AGENT MESSAGES`;
the build rewrites it as `\uXXXX` escapes that `[regex]::Unescape` restores at
run time. Messages therefore must not contain backslashes (pass Windows paths
through `-f` placeholders), and nothing outside that block may be non-ASCII.

`install.cmd` follows the same rule with the block between
`rem BEGIN COD-AGENT MESSAGES` and `rem END COD-AGENT MESSAGES` (a PowerShell
one-liner unescapes the message when it is shown); its messages must not
contain `%` or `!` either, which `cmd.exe` would expand. The build writes it
with CRLF line endings: `cmd.exe` reads a batch file in the console code page
and can miss a `goto` label in a file with LF-only lines. `README.txt` is
written as UTF-8 with a byte order mark and CRLF line endings, so Notepad on
any Windows version shows it correctly.

`install.sh` is one shell function that runs on the last line. The build
checks it with `sh -n` (and `dash`/`bash` when present); run
`shellcheck -s sh install/install.sh` after editing it. Write `${name}`
whenever a variable touches Chinese text: macOS `/bin/sh` is bash 3.2, which
in a UTF-8 locale (the Terminal default) reads `$name` followed by a Chinese
character as a longer, unset name and stops under `set -u`. The unit tests
check this, and run the installer in a UTF-8 locale.

The zip keeps one top-level folder, ASCII entry names (Windows Explorer can
show UTF-8 names wrongly), the build time as every timestamp and the
executable bit of `install.sh` (Unix mode bits, which `unzip` and macOS
Archive Utility apply).

## Environment variables

| Variable | Effect |
| --- | --- |
| `COD_AGENT_BUNDLE_DIR` | folder with the bundle files (set by `install.cmd`; default: the installer's own folder) |
| `COD_AGENT_PYTHON` | Python version for the tool environment (default 3.11; 3.12 on Windows ARM64) |
| `COD_AGENT_NO_MODIFY_PATH=1` | never edit shell startup files or the Windows user `PATH` (also passed to the uv installer as `UV_NO_MODIFY_PATH=1`) |
| `COD_AGENT_NO_PAUSE=1` | `install.cmd` does not wait for a key press at the end (CI) |
| `COD_AGENT_UV_INSTALLER_URL` | installer script used when uv is missing |
| `COD_AGENT_HOME` | COD-Agent keeps its settings in `$COD_AGENT_HOME/config` and the docs cache in `$COD_AGENT_HOME/cache` |
| `COD_AGENT_ALLOW_ROOT=1` | allow `install.sh` to run as root (containers) |
| `UV_DEFAULT_INDEX` / `UV_INDEX_URL` | package index; when neither is set the installers use TUNA for this run |
| `UV_PYTHON_INSTALL_MIRROR` | Python download mirror; when unset the installers use NJU, then fall back to uv's default source |
| `UV_TOOL_DIR`, `UV_TOOL_BIN_DIR`, `UV_PYTHON_INSTALL_DIR`, `UV_CACHE_DIR`, `UV_INSTALL_DIR`, `UV_UNMANAGED_INSTALL` | standard uv locations |

The mirror defaults apply to the installer process only; they are not written
to any uv configuration file (the uv tool receipt does record the index used).
Students update COD-Agent by running the installer of a newer bundle, not with
`uv tool upgrade`.

What `uv tool update-shell` changes: on macOS/Linux it appends
`export PATH="<bin>:$PATH"` to `~/.zshenv` (zsh) or to both `~/.bashrc` and
`~/.bash_profile` (bash); on Windows it adds the folder to the user `PATH` in
the registry. It exits non-zero when the files are already set up, which the
installers report as a warning only.

## Testing a bundle locally

Never point a test at your real home folder: redirect every location into a
scratch folder and disable the `PATH` edit.

```sh
REL=$(mktemp -d)
uv run python scripts/build_cod_agent_release.py --out "$REL/out" --allow-dirty \
    --docs-index tests/fixtures/cod_agent/docs/search_index.json
mkdir "$REL/extracted" && unzip -q "$REL"/out/COD-Agent-*.zip -d "$REL/extracted"

T=$(mktemp -d)
COD_AGENT_HOME="$T/cod-home" UV_TOOL_DIR="$T/tools" UV_TOOL_BIN_DIR="$T/bin" \
UV_PYTHON_INSTALL_DIR="$T/python" UV_PYTHON_BIN_DIR="$T/python-bin" UV_CACHE_DIR="$T/cache" \
XDG_DATA_HOME="$T/data" XDG_BIN_HOME="$T/xdg-bin" COD_AGENT_NO_MODIFY_PATH=1 LANG=zh_CN.UTF-8 \
    sh "$REL"/extracted/COD-Agent-*/install.sh
COD_AGENT_HOME="$T/cod-home" "$T/bin/cod-agent" --version
COD_AGENT_HOME="$T/cod-home" "$T/bin/cod-agent" docs status
```

Leave out `--docs-index` to bundle the real course docs index (keep that
bundle out of the repository and of public CI). To test the uv bootstrap as
well, drop uv from `PATH` and set `UV_UNMANAGED_INSTALL="$T/uv"` (the official
installer then writes neither a receipt nor shell files). The PowerShell
installer can be exercised the same way with PowerShell 7 on macOS/Linux
(`pwsh -NoProfile -File "$REL"/extracted/COD-Agent-*/install.ps1`), which
covers everything except the Windows-only branches (uv bootstrap, ARM64
detection, registry `PATH`, `install.cmd`). The Windows CI workflow
`.github/workflows/cod-agent-windows-install.yml` installs the extracted
bundle on x64 and ARM64 Windows runners.

`tests/unit/test_cod_agent_release_build.py` covers the build script, the
template contract and installer runs with a fake uv, without network access.
