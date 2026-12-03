"""Prepare the process environment and run the workbench, re-entering it after /setup."""

from __future__ import annotations

import importlib.util
import os
import stat
import sys
from pathlib import Path

from cod_agent.paths import user_state_dir
from cod_agent.settings import KEY_ENV, Settings, load_api_key, load_settings

_SOCKS_VARS = ("ALL_PROXY", "all_proxy", "HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy")
# A key supplied in the environment when COD-Agent started (lab machines, CI)
# is used when no key is stored for the selected provider.  Before setup it is
# never exported: no provider has been chosen to receive it.
_KEY_AT_START = os.environ.get(KEY_ENV) or None


def drop_unusable_proxies() -> list[str]:
    """Drop SOCKS proxy settings, which httpx cannot use without socksio; return a note for stderr."""
    if importlib.util.find_spec("socksio") is not None:
        return []
    dropped = [name for name in _SOCKS_VARS if os.environ.get(name, "").lower().startswith("socks")]
    for name in dropped:
        os.environ.pop(name, None)
    if not dropped:
        return []
    return [
        "提示：检测到 SOCKS 代理设置（" + "、".join(dropped) + "），COD-Agent 不支持 SOCKS，已忽略。"
        "如需代理，请改用 HTTP 代理，例如 HTTPS_PROXY=http://127.0.0.1:7890。"
    ]


def prepare_environment(settings: Settings) -> list[str]:
    """Export the key to this process only and drop proxy settings httpx cannot use."""
    key = (load_api_key(settings.model.provider) or _KEY_AT_START) if settings.model else None
    if key:
        os.environ[KEY_ENV] = key
    else:
        os.environ.pop(KEY_ENV, None)
    return drop_unusable_proxies()


def private_state_dir() -> Path:
    path = user_state_dir()
    path.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        os.chmod(path, stat.S_IRWXU)
    return path


def run_workbench(project: Path, *, language: str | None = None) -> int:
    from agent_libos.api.tui import check_project_directory, launch
    from agent_libos.models.exceptions import LibOSError

    from cod_agent.config import build_config
    from cod_agent.product import CodAgentProduct
    from cod_agent.usage_log import product_dir_problems
    from cod_agent.wizard import interactive_setup

    project = Path(project).expanduser().resolve()
    try:
        check_project_directory(project)
    except LibOSError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if problems := product_dir_problems(project):  # a cloned repo may ship links under .cod-agent/
        print("\n".join(problems), file=sys.stderr)
        return 2
    for note in drop_unusable_proxies():  # before the wizard tests the connection
        print(note, file=sys.stderr)
    settings = load_settings()
    if not settings.configured and sys.stdin.isatty() and sys.stdout.isatty():
        print("首次使用 COD-Agent，先配置模型服务（之后可随时运行 cod-agent setup 修改）。\n")
        interactive_setup()
        settings = load_settings()
        print()
    while True:
        for note in prepare_environment(settings):
            print(note, file=sys.stderr)
        # Language order: the --language flag, then AGENT_LIBOS_LANGUAGE, then the
        # saved setting (gui.tui_language), then the system locale.  Only the flag
        # is passed as the explicit language so the environment can still win
        # over the saved setting.
        config = build_config(settings, language=language)
        product = CodAgentProduct(project, settings, language=language)
        code = launch(
            project, db=None, config=config, module_manifests=[], trusted_modules=[], trusted_module_sha256=[],
            product=product, language=language, state_dir=private_state_dir(),
        )
        if code == "setup":
            interactive_setup()
            settings = load_settings()
            try:
                input("按回车返回 COD-Agent…")
            except EOFError:
                pass
            except KeyboardInterrupt:
                return 130
            continue
        return 0
