#!/bin/sh
# COD-Agent installer for macOS and Linux (POSIX sh).
#
# Students run the copy published with each release, for example:
#
#     curl -fsSL https://lab.cs.tsinghua.edu.cn/cod-agent/install.sh | sh
#
# This repository file is a TEMPLATE.  scripts/build_cod_agent_release.py
# fills in the placeholder values (release URL, file names, SHA-256 digests,
# versions); an unrendered copy stops at the digest format check.
#
# What it does:
#   1. downloads the wheel and constraints.txt and checks both SHA-256 digests
#      (uv itself does not verify wheel digests for `uv tool install`) before
#      anything is installed, so a bad download changes nothing but the cache;
#   2. installs uv with the official installer if uv is missing or too old;
#   3. installs a uv-managed CPython (default index and Python downloads use
#      the TUNA and NJU mirrors unless UV_DEFAULT_INDEX /
#      UV_PYTHON_INSTALL_MIRROR are already set);
#   4. runs `uv tool install --force` with the exported lock constraints, then
#      `uv tool update-shell` so new terminals find `cod-agent`.
# Re-running the script updates an existing installation.
#
# Messages put braces around every variable that touches Chinese text: macOS
# /bin/sh (bash 3.2) in a UTF-8 locale reads a "$name" that is directly followed
# by a Chinese character as a longer, unset name and stops (set -u).
#
# Optional environment variables (see install/README.md):
#   COD_AGENT_BASE_URL          another copy of the same release (digests still enforced)
#   COD_AGENT_PYTHON            Python version for the tool environment
#   COD_AGENT_NO_MODIFY_PATH=1  never edit shell startup files
#   COD_AGENT_UV_INSTALLER_URL  installer used when uv is missing
#   COD_AGENT_HOME              keep the download cache below $COD_AGENT_HOME/cache
#   COD_AGENT_ALLOW_ROOT=1      allow running as root
#   UV_DEFAULT_INDEX, UV_PYTHON_INSTALL_MIRROR, UV_TOOL_DIR, UV_TOOL_BIN_DIR,
#   UV_PYTHON_INSTALL_DIR, UV_CACHE_DIR and the other standard uv variables.
#
# The whole script is one function that runs only after the last line has been
# downloaded, so a truncated `curl | sh` download cannot run half a script.

cod_agent_install() {
    set -u

    COD_AGENT_VERSION='@@VERSION@@'
    AGENT_LIBOS_VERSION='@@AGENT_LIBOS_VERSION@@'
    TOOL_NAME='@@TOOL_NAME@@'
    RELEASE_BASE_URL='@@BASE_URL@@'
    WHEEL_NAME='@@WHEEL_NAME@@'
    WHEEL_SHA256='@@WHEEL_SHA256@@'
    CONSTRAINTS_NAME='constraints.txt'
    CONSTRAINTS_SHA256='@@CONSTRAINTS_SHA256@@'
    DEFAULT_PYTHON='@@PYTHON@@'
    DEFAULT_INDEX='@@DEFAULT_INDEX@@'
    DEFAULT_PYTHON_MIRROR='@@PYTHON_MIRROR@@'
    UV_MIN_VERSION='@@UV_MIN_VERSION@@'
    UV_OFFICIAL_INSTALLER='https://astral.sh/uv/install.sh'

    say() {
        printf '%s\n' "$*"
    }

    step() {
        printf '\n[%s/5] %s\n' "$1" "$2"
    }

    warn() {
        printf '提示：%s\n' "$*" >&2
    }

    fail() {
        printf '\n安装失败：%s\n' "$*" >&2
        exit 1
    }

    network_hint() {
        printf '%s\n' \
            '' \
            '如果是网络问题，可以检查：' \
            '  - 校园网和大多数家庭网络直连即可，不需要代理。如果开着 Clash 等代理软件，' \
            '    请先关闭 TUN/增强模式或 fake-ip 模式，或让 tsinghua.edu.cn、nju.edu.cn、' \
            '    astral.sh 走直连，然后重新运行安装命令。' \
            '  - 终端里设置过 http_proxy/https_proxy/all_proxy 时，可以先执行' \
            '    unset http_proxy https_proxy all_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY' \
            '    再重试。' \
            '  - 更多排查方法见《COD-Agent 学生使用手册》的“安装问题排查”一节。' >&2
    }

    fail_network() {
        printf '\n安装失败：%s\n' "$*" >&2
        network_hint
        exit 1
    }

    is_sha256() {
        case "$1" in
            *[!0-9a-f]* | '') return 1 ;;
        esac
        [ "${#1}" -eq 64 ]
    }

    download() {
        # download URL DEST
        if command -v curl >/dev/null 2>&1; then
            curl -fL --retry 3 --connect-timeout 20 -sS -o "$2" "$1"
        elif command -v wget >/dev/null 2>&1; then
            wget -q -O "$2" "$1"
        else
            fail '没有找到 curl 或 wget，无法下载文件。请先安装 curl。'
        fi
    }

    sha256_of() {
        if command -v sha256sum >/dev/null 2>&1; then
            sha256sum "$1" | awk '{ print $1 }'
        elif command -v shasum >/dev/null 2>&1; then
            shasum -a 256 "$1" | awk '{ print $1 }'
        elif command -v openssl >/dev/null 2>&1; then
            openssl dgst -sha256 "$1" | awk '{ print $NF }'
        else
            fail '没有找到 sha256sum、shasum 或 openssl，无法校验下载的文件。'
        fi
    }

    version_at_least() {
        # version_at_least HAVE WANT: numeric comparison of up to three dotted parts
        awk -v have="$1" -v want="$2" 'BEGIN {
            nh = split(have, h, "."); nw = split(want, w, ".");
            for (i = 1; i <= 3; i++) {
                a = (i <= nh) ? h[i] + 0 : 0; b = (i <= nw) ? w[i] + 0 : 0;
                if (a > b) exit 0;
                if (a < b) exit 1;
            }
            exit 0
        }'
    }

    uv_version_of() {
        "$1" --version 2>/dev/null </dev/null | awk 'NR == 1 { print $2 }'
    }

    find_installed_uv() {
        # The official installer writes to the first of these directories.
        for uv_dir in "${UV_UNMANAGED_INSTALL:-}" "${UV_INSTALL_DIR:-}" "${XDG_BIN_HOME:-}" \
            "${XDG_DATA_HOME:+${XDG_DATA_HOME}/../bin}" "$HOME/.local/bin" "$HOME/.cargo/bin"; do
            if [ -n "$uv_dir" ] && [ -x "$uv_dir/uv" ]; then
                printf '%s\n' "$uv_dir/uv"
                return 0
            fi
        done
        return 1
    }

    fetch_verified() {
        # fetch_verified URL DEST SHA256
        if [ -f "$2" ] && [ "$(sha256_of "$2")" = "$3" ]; then
            say "已有校验通过的 ${2##*/}，跳过下载。"
            return 0
        fi
        # One partial file per run: an installer started twice at once must not
        # delete or move the other run's half-finished download.
        part_file="$2.part.$$"
        rm -f "$part_file"
        say "下载 $1"
        if ! download "$1" "$part_file"; then
            rm -f "$part_file"
            fail_network "下载失败：$1"
        fi
        fetched_sha256=$(sha256_of "$part_file")
        if [ "$fetched_sha256" != "$3" ]; then
            rm -f "$part_file"
            fail_network "文件校验失败：${2##*/}
  期望的 SHA-256：$3
  实际的 SHA-256：${fetched_sha256:-（无法计算）}
下载可能被中断，或被代理、缓存替换。请稍后重新运行安装命令；如果一直失败，请联系助教。"
        fi
        mv -f "$part_file" "$2" || fail "无法写入 $2"
    }

    uv_python_install() {
        # uv >= 0.8 links pythonX.Y into ~/.local/bin by default; COD-Agent does not need that.
        if "$uv_bin" python install --help 2>/dev/null </dev/null | grep -q -e '--no-bin'; then
            "$uv_bin" python install --no-bin "$python_version" </dev/null
        else
            "$uv_bin" python install "$python_version" </dev/null
        fi
    }

    say "COD-Agent 计组实验排障助手 $COD_AGENT_VERSION 安装程序（macOS / Linux）"

    # ---- 1. environment -------------------------------------------------
    step 1 '检查系统环境'
    if ! is_sha256 "$WHEEL_SHA256" || ! is_sha256 "$CONSTRAINTS_SHA256"; then
        fail '这是仓库里的安装脚本模板，不能直接运行。请使用课程网站发布的 install.sh。'
    fi
    os_name=$(uname -s 2>/dev/null || printf 'unknown')
    case "$os_name" in
        Darwin | Linux) ;;
        MINGW* | MSYS* | CYGWIN*)
            fail '检测到 Windows 上的 Git Bash/MSYS 环境。请在 PowerShell 中使用 install.ps1 安装（见学生使用手册）。'
            ;;
        *)
            fail "不支持的系统：${os_name}。COD-Agent 支持 Windows、macOS 和 Linux。"
            ;;
    esac
    [ -n "${HOME:-}" ] || fail '环境变量 HOME 没有设置。'
    if [ "$(id -u 2>/dev/null || printf '1')" = 0 ] && [ "${COD_AGENT_ALLOW_ROOT:-0}" != 1 ]; then
        fail '请不要用 sudo 或 root 运行安装脚本：COD-Agent 安装在当前用户目录下，不需要管理员权限。'
    fi
    no_modify_path=0
    case "${COD_AGENT_NO_MODIFY_PATH:-0}" in
        1 | true | yes) no_modify_path=1 ;;
    esac
    base_url=${COD_AGENT_BASE_URL:-$RELEASE_BASE_URL}
    base_url=${base_url%/}
    python_version=${COD_AGENT_PYTHON:-$DEFAULT_PYTHON}
    if [ -n "${COD_AGENT_HOME:-}" ]; then
        cache_root="$COD_AGENT_HOME/cache"
        config_dir="$COD_AGENT_HOME/config"
    elif [ "$os_name" = Darwin ]; then
        cache_root="$HOME/Library/Caches/COD-Agent"
        config_dir="$HOME/Library/Application Support/COD-Agent"
    else
        cache_root="${XDG_CACHE_HOME:-$HOME/.cache}/cod-agent"
        config_dir="${XDG_CONFIG_HOME:-$HOME/.config}/cod-agent"
    fi
    install_root="$cache_root/install"
    release_dir="$install_root/$COD_AGENT_VERSION"
    say "系统：$os_name $(uname -m 2>/dev/null || printf '?')；下载目录：$release_dir"

    # ---- 2. download --------------------------------------------------------
    # Verify first: a replaced or damaged download must stop the installer
    # before it installs uv or Python or changes any shell file.
    step 2 "下载 COD-Agent $COD_AGENT_VERSION 并校验 SHA-256"
    mkdir -p "$release_dir" || fail "无法创建目录 $release_dir"
    fetch_verified "$base_url/$WHEEL_NAME" "$release_dir/$WHEEL_NAME" "$WHEEL_SHA256"
    fetch_verified "$base_url/$CONSTRAINTS_NAME" "$release_dir/$CONSTRAINTS_NAME" "$CONSTRAINTS_SHA256"

    # ---- 3. uv ------------------------------------------------------------
    step 3 '准备 uv（Python 包和工具管理器）'
    uv_bin=$(command -v uv 2>/dev/null || find_installed_uv || printf '')
    uv_version=''
    if [ -n "$uv_bin" ]; then
        uv_version=$(uv_version_of "$uv_bin")
    fi
    if [ -n "$uv_bin" ] && [ -n "$uv_version" ] && version_at_least "$uv_version" "$UV_MIN_VERSION"; then
        say "使用已安装的 uv ${uv_version}：$uv_bin"
    else
        if [ -n "$uv_bin" ]; then
            say "已安装的 uv ${uv_version:-（版本未知）} 太旧（需要 >= ${UV_MIN_VERSION}），将安装新版 uv。"
        else
            say '没有找到 uv，将用官方安装程序安装。'
        fi
        uv_installer_url=${COD_AGENT_UV_INSTALLER_URL:-$UV_OFFICIAL_INSTALLER}
        work_dir=$(mktemp -d 2>/dev/null || mktemp -d -t cod-agent) || fail '无法创建临时目录。'
        trap 'rm -rf "$work_dir"' EXIT
        say "下载 uv 安装程序：$uv_installer_url"
        download "$uv_installer_url" "$work_dir/uv-installer.sh" ||
            fail_network "下载 uv 安装程序失败：$uv_installer_url
也可以先手动安装 uv（例如 macOS 上 brew install uv，或
python3 -m pip install --user uv -i https://pypi.tuna.tsinghua.edu.cn/simple），再重新运行本安装命令。"
        if [ "$no_modify_path" = 1 ]; then
            UV_NO_MODIFY_PATH=1 sh "$work_dir/uv-installer.sh" </dev/null || fail_network 'uv 安装失败（见上方输出）。'
        else
            sh "$work_dir/uv-installer.sh" </dev/null || fail_network 'uv 安装失败（见上方输出）。'
        fi
        uv_bin=$(find_installed_uv || printf '')
        [ -n "$uv_bin" ] || fail 'uv 安装程序已运行，但找不到 uv 可执行文件。'
        uv_version=$(uv_version_of "$uv_bin")
        say "已安装 uv ${uv_version:-?}：$uv_bin"
    fi

    # Mainland-China friendly defaults; values the student already set win.
    if [ -z "${UV_DEFAULT_INDEX:-}" ] && [ -z "${UV_INDEX_URL:-}" ]; then
        UV_DEFAULT_INDEX=$DEFAULT_INDEX
        export UV_DEFAULT_INDEX
    fi
    python_mirror_is_ours=0
    if [ -z "${UV_PYTHON_INSTALL_MIRROR:-}" ]; then
        UV_PYTHON_INSTALL_MIRROR=$DEFAULT_PYTHON_MIRROR
        export UV_PYTHON_INSTALL_MIRROR
        python_mirror_is_ours=1
    fi

    # ---- 4. Python --------------------------------------------------------
    step 4 "准备 Python ${python_version}（由 uv 管理，不改动系统里已有的 Python）"
    if ! uv_python_install; then
        if [ "$python_mirror_is_ours" = 1 ]; then
            warn '从镜像下载 Python 失败，改用 uv 的官方下载源重试。'
            (
                unset UV_PYTHON_INSTALL_MIRROR
                uv_python_install
            ) || fail_network "下载 Python $python_version 失败（见上方 uv 的输出）。"
        else
            fail_network "下载 Python $python_version 失败（见上方 uv 的输出）。"
        fi
    fi

    # ---- 5. install -----------------------------------------------------------
    step 5 '安装 COD-Agent（uv tool install）'
    "$uv_bin" tool install --force --reinstall-package "$TOOL_NAME" \
        --managed-python --python "$python_version" \
        --compile-bytecode --link-mode copy \
        --constraints "$release_dir/$CONSTRAINTS_NAME" \
        "$release_dir/$WHEEL_NAME" </dev/null ||
        fail_network 'uv tool install 失败（见上方 uv 的输出）。'

    bin_dir=$("$uv_bin" tool dir --bin 2>/dev/null </dev/null || printf '')
    [ -n "$bin_dir" ] || fail '无法确定 uv 的可执行文件目录（uv tool dir --bin 失败）。'
    cod_agent_bin="$bin_dir/cod-agent"
    [ -x "$cod_agent_bin" ] || fail "安装已完成，但没有找到 ${cod_agent_bin}。"
    if smoke_output=$("$cod_agent_bin" --version 2>&1 </dev/null); then
        say "自检通过：$smoke_output"
    else
        fail "安装后自检失败：cod-agent --version 出错：
$smoke_output
请把以上输出发给助教。"
    fi

    if [ "$no_modify_path" = 1 ]; then
        say "按 COD_AGENT_NO_MODIFY_PATH=1 的设置，没有修改 shell 配置文件；请自行把 $bin_dir 加入 PATH。"
    else
        say "把 $bin_dir 加入 PATH（uv tool update-shell）："
        if ! "$uv_bin" tool update-shell </dev/null; then
            warn "uv tool update-shell 没有完成（如果以前已经配置过，可以忽略）。如果新终端里找不到 cod-agent，请把这一行加入 shell 配置文件：export PATH=\"$bin_dir:\$PATH\""
        fi
    fi

    # Keep only this release's download; older releases are no longer referenced.
    # Only files this script downloads are deleted, and rmdir keeps any folder
    # that still holds something else.
    for old_dir in "$install_root"/*; do
        if [ "$old_dir" != "$release_dir" ] && [ -d "$old_dir" ]; then
            if [ -f "$old_dir/$CONSTRAINTS_NAME" ]; then
                rm -f "$old_dir"/*.whl "$old_dir"/*.part "$old_dir"/*.part.* "$old_dir/$CONSTRAINTS_NAME"
            fi
            rmdir "$old_dir" 2>/dev/null || :
        fi
    done

    say ''
    say "COD-Agent $COD_AGENT_VERSION 安装完成（Agent libOS ${AGENT_LIBOS_VERSION}，Python ${python_version}）。"
    say "程序位置：$cod_agent_bin"
    say ''
    say '下一步：'
    say '  1. 关闭这个终端，打开一个新的终端窗口（让 PATH 生效）。'
    say '  2. 进入你的实验仓库目录，例如：cd ~/cod/lab3（不要在家目录里直接运行）。'
    say '  3. 第一次使用先配置模型服务和密钥：cod-agent setup'
    say '  4. 启动排障助手：cod-agent'
    say ''
    say 'COD-Agent 只帮你定位和解释问题，不会替你写实验代码；使用记录会保存在实验仓库的'
    say '.cod-agent/ai-usage.jsonl，写实验报告时可用 /report 导出。'
    say ''
    say '更新：以后重新运行同一条安装命令即可。'
    say "卸载：uv tool uninstall $TOOL_NAME"
    say "      模型配置和密钥保存在 ${config_dir}，需要时手动删除；"
    say '      实验仓库里的 .cod-agent/ 目录可以在交完实验报告后删除。'
}

cod_agent_install "$@"
