# COD-Agent installers

This folder holds the **templates** of the two student installers:

| File | Platform | Student command (stable URL, see the TA guide) |
| --- | --- | --- |
| `install.sh` | macOS, Linux (POSIX `sh`) | `curl -fsSL https://lab.cs.tsinghua.edu.cn/cod-agent/install.sh \| sh` |
| `install.ps1` | Windows PowerShell 5.1+ / PowerShell 7 | `powershell -ExecutionPolicy ByPass -c "irm https://lab.cs.tsinghua.edu.cn/cod-agent/install.ps1 \| iex"` |

The templates cannot be run from the repository: they stop at their first
check because the SHA-256 placeholders are not filled in. Release copies are
rendered by `scripts/build_cod_agent_release.py` (see
[docs/cod-agent/ta-guide.md](../docs/cod-agent/ta-guide.md)):

```sh
uv run python scripts/build_cod_agent_release.py \
    --base-url https://lab.cs.tsinghua.edu.cn/cod-agent/releases/2026.12.0 \
    --out /tmp/cod-agent-2026.12.0
```

## What the installers do

1. Check the platform (no root on macOS/Linux; Git Bash/MSYS is sent to
   `install.ps1`).
2. Download the wheel and `constraints.txt` from the release folder into a
   per-version cache folder and check both SHA-256 digests (uv does not verify
   digests of a local wheel). A file that already verifies is not downloaded
   again. Each run downloads into its own `<file>.part.<pid>` and renames it
   only after the digest matches, so two installers started at the same time
   do not break each other. A mismatch stops the installer before it installs
   uv, Python or COD-Agent and before it changes any shell file or `PATH`; only
   the cache folder (and any file that did verify) is left behind.
3. Use `uv` from `PATH` (or the official installer's default folders) when it
   is at least the minimum version; otherwise run the official uv installer
   (`https://astral.sh/uv/install.sh` / `install.ps1`). On Windows the official
   installer runs in a child `powershell.exe -ExecutionPolicy Bypass`. The
   official installer adds uv's folder to the shell startup files (Windows:
   the user `PATH`) itself unless `COD_AGENT_NO_MODIFY_PATH=1` is set.
4. `uv python install --no-bin` (and `--no-registry` on Windows) for the pinned
   Python: 3.11, or 3.12 on Windows on ARM64 (PyYAML has no cp311 win_arm64
   wheel). If the default Python mirror fails, it retries once with uv's
   official download source.
5. `uv tool install --force --reinstall-package agent-libos --managed-python
   --python <pinned> --compile-bytecode --link-mode copy --constraints
   constraints.txt <wheel>`, then run `cod-agent --version` as a smoke test and
   `uv tool update-shell` so new terminals find `cod-agent`.
6. Delete the downloads of older releases (only the files the installer itself
   downloaded, including partial downloads, in folders that hold its
   `constraints.txt`; a folder that still holds anything else is kept, and a
   cleanup problem never fails the installation) and print the next steps in
   Chinese.

Re-running the same command updates an installation. `--reinstall-package`
matters because the wheel file name follows the Agent libOS version, which can
stay the same across COD-Agent releases.

The uv tool is named after the distribution, `agent-libos`; it installs four
commands: `cod-agent`, `agent-libos`, `agent-libos-gui-server` and
`agent-libos-migrate-tool-groups`. Uninstall with `uv tool uninstall agent-libos`.

## Placeholders

The build script substitutes these markers; every value is restricted to
`[A-Za-z0-9._~:/%+-]` because it sits inside single quotes in both scripts.

| Marker | Value |
| --- | --- |
| `@@VERSION@@` | `cod_agent.__version__`, also the cache folder name |
| `@@AGENT_LIBOS_VERSION@@` | `project.version` from `pyproject.toml` |
| `@@TOOL_NAME@@` | distribution name (`agent-libos`) |
| `@@BASE_URL@@` | `--base-url`, the release folder |
| `@@WHEEL_NAME@@`, `@@WHEEL_SHA256@@` | built wheel and its digest |
| `@@CONSTRAINTS_SHA256@@` | digest of `constraints.txt` |
| `@@PYTHON@@`, `@@PYTHON_WINDOWS_ARM64@@` | `3.11`, `3.12` (the latter only in `install.ps1`) |
| `@@DEFAULT_INDEX@@` | `https://pypi.tuna.tsinghua.edu.cn/simple` |
| `@@PYTHON_MIRROR@@` | `https://mirror.nju.edu.cn/github-release/astral-sh/python-build-standalone` |
| `@@UV_MIN_VERSION@@` | oldest uv with every option used (`0.8.0`) |

The build fails when a template lacks a required marker, uses an unknown one,
or still contains `@@` after rendering, so comments in the templates must not
spell markers.

`install.ps1` must be pure ASCII after rendering: Windows PowerShell 5.1
decodes an `irm` download without a charset as ISO-8859-1 and reads a `.ps1`
file without a byte order mark in the ANSI code page. All Chinese text lives
between `# BEGIN COD-AGENT MESSAGES` and `# END COD-AGENT MESSAGES`; the build
rewrites it as `\uXXXX` escapes that `[regex]::Unescape` restores at run time.
Messages therefore must not contain backslashes (pass Windows paths through
`-f` placeholders), and nothing outside that block may be non-ASCII.

`install.sh` is one shell function that runs on the last line, so a truncated
`curl | sh` download never runs half a script. The build checks it with
`sh -n` (and `dash`/`bash` when present); run `shellcheck -s sh install/install.sh`
after editing it. Write `${name}` whenever a variable touches Chinese text:
macOS `/bin/sh` is bash 3.2, which in a UTF-8 locale (the Terminal default)
reads `$name` followed by a Chinese character as a longer, unset name and stops
under `set -u`. The unit tests check this, and the example below runs in
`zh_CN.UTF-8` for the same reason.

## Environment variables

| Variable | Effect |
| --- | --- |
| `COD_AGENT_BASE_URL` | download the wheel and constraints from another copy of the same release; the baked-in digests still apply |
| `COD_AGENT_PYTHON` | Python version for the tool environment (default 3.11; 3.12 on Windows ARM64) |
| `COD_AGENT_NO_MODIFY_PATH=1` | never edit shell startup files or the Windows user `PATH` (also passed to the uv installer as `UV_NO_MODIFY_PATH=1`) |
| `COD_AGENT_UV_INSTALLER_URL` | installer script used when uv is missing |
| `COD_AGENT_HOME` | keep the download cache in `$COD_AGENT_HOME/cache`; COD-Agent itself then also keeps its settings in `$COD_AGENT_HOME/config` |
| `COD_AGENT_ALLOW_ROOT=1` | allow `install.sh` to run as root (containers) |
| `UV_DEFAULT_INDEX` / `UV_INDEX_URL` | package index; when neither is set the installers use TUNA for this run |
| `UV_PYTHON_INSTALL_MIRROR` | Python download mirror; when unset the installers use NJU, then fall back to uv's default source |
| `UV_TOOL_DIR`, `UV_TOOL_BIN_DIR`, `UV_PYTHON_INSTALL_DIR`, `UV_CACHE_DIR`, `UV_INSTALL_DIR`, `UV_UNMANAGED_INSTALL` | standard uv locations |

The mirror defaults apply to the installer process only; they are not written
to any uv configuration file (the uv tool receipt does record the index used).
Students update COD-Agent by re-running the installer, not with
`uv tool upgrade`.

What `uv tool update-shell` changes: on macOS/Linux it appends
`export PATH="<bin>:$PATH"` to `~/.zshenv` (zsh) or to both `~/.bashrc` and
`~/.bash_profile` (bash); on Windows it adds the folder to the user `PATH` in
the registry. It exits non-zero when the files are already set up, which the
installers report as a warning only.

## Testing a release locally

Never point a test at your real home folder: redirect every location into a
scratch folder and disable the `PATH` edit.

```sh
REL=$(mktemp -d)
uv run python scripts/build_cod_agent_release.py \
    --base-url http://127.0.0.1:18765/2026.12.0 --out "$REL/2026.12.0" --allow-dirty
python3 -m http.server 18765 --bind 127.0.0.1 --directory "$REL" &

T=$(mktemp -d)
COD_AGENT_HOME="$T/cod-home" UV_TOOL_DIR="$T/tools" UV_TOOL_BIN_DIR="$T/bin" \
UV_PYTHON_INSTALL_DIR="$T/python" UV_PYTHON_BIN_DIR="$T/python-bin" UV_CACHE_DIR="$T/cache" \
XDG_DATA_HOME="$T/data" XDG_BIN_HOME="$T/xdg-bin" COD_AGENT_NO_MODIFY_PATH=1 LANG=zh_CN.UTF-8 \
    sh -c 'curl -fsSL http://127.0.0.1:18765/2026.12.0/install.sh | sh'
"$T/bin/cod-agent" --version
```

`http://` base URLs are accepted only for `127.0.0.1`/`localhost`. To test
the uv bootstrap as well, drop uv from `PATH` and set
`UV_UNMANAGED_INSTALL="$T/uv"` (the official installer then writes neither a
receipt nor shell files). The PowerShell installer can be exercised the same
way with PowerShell 7 on macOS/Linux (`pwsh -NoProfile -Command "irm
http://127.0.0.1:18765/2026.12.0/install.ps1 | iex"`), which covers everything
except the Windows-only branches (uv bootstrap, ARM64 detection, registry
`PATH`).

`tests/unit/test_cod_agent_release_build.py` covers the build script and the
template contract without network access.
