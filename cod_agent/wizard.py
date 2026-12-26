"""Terminal setup: the model service address, model name, context window and API key."""

from __future__ import annotations

import getpass
import os
import sys
from collections.abc import Callable

from cod_agent.modelcheck import ModelCheck, check_model
from cod_agent.paths import user_config_dir
from cod_agent.providers import (
    DEFAULT_CONTEXT_WINDOW, MAX_CONTEXT_WINDOW, MIN_CONTEXT_WINDOW, parse_token_count, service_id, valid_base_url,
)
from cod_agent.settings import (
    ModelSettings, Settings, api_key_problem, load_api_key, load_settings, mask_key, save_api_key, save_settings,
)

Ask = Callable[[str], str]
Test = Callable[[ModelSettings, str | None], ModelCheck]

URL_RULE = "服务地址需要以 https:// 开头（本机调试可用 http://127.0.0.1），不能包含用户名、密码或查询参数。"
WINDOW_RULE = f"上下文窗口应为 {MIN_CONTEXT_WINDOW} 到 {MAX_CONTEXT_WINDOW} 个 token，例如 131072（128k 表示 128000）。"


def _ask(prompt: str) -> str:
    try:
        return input(prompt)
    except EOFError:
        return ""


def _ask_secret(prompt: str) -> str:
    try:
        return getpass.getpass(prompt)
    except (EOFError, getpass.GetPassWarning):
        return ""


def _same_service(current: ModelSettings | None, base_url: str) -> bool:
    return current is not None and current.provider == service_id(base_url)


def interactive_setup(ask: Ask = _ask, ask_secret: Ask = _ask_secret, test: Test = check_model) -> int:
    current = load_settings()
    now = current.model
    print("COD-Agent 模型设置")
    print("COD-Agent 可以使用任何兼容 OpenAI Chat Completions 接口的模型服务，课程不指定服务商。")
    print("请在你使用的服务商控制台查看服务地址（Base URL）、模型名称和上下文长度，并创建 API Key。")
    print("密钥只保存在本机用户目录（" + str(user_config_dir()) + "），不会写进实验项目。")
    print()
    default_url = now.base_url if now else ""
    while True:
        raw = ask(f"服务地址（Base URL，通常以 /v1 结尾）{f' [{default_url}]' if default_url else ''}：").strip()
        base_url = raw or default_url
        if not base_url:
            print("未做修改。")
            return 1
        if valid_base_url(base_url):
            break
        print(URL_RULE)
    same = _same_service(now, base_url)
    default_model = now.model if same and now else ""
    model_name = ask(f"模型名称{f' [{default_model}]' if default_model else ''}：").strip() or default_model
    if not model_name:
        print("没有填写模型名称（服务商文档或控制台“模型列表”里的模型 ID），未做修改。")
        return 1
    default_window = now.context_window if same and now else DEFAULT_CONTEXT_WINDOW
    print(f"上下文窗口是模型一次能处理的 token 数，见服务商的模型说明。不确定时直接回车使用 {default_window}；")
    print("如果对话时提示超过上下文长度，再运行 cod-agent setup 改成服务商文档里的数值。")
    while True:
        raw = ask(f"上下文窗口（建议填精确 token 数，128k 表示 128000）[{default_window}]：").strip()
        window = parse_token_count(raw) if raw else default_window
        if window is not None and MIN_CONTEXT_WINDOW <= window <= MAX_CONTEXT_WINDOW:
            break
        print(WINDOW_RULE)
    model = ModelSettings(provider=service_id(base_url), base_url=base_url, model=model_name, context_window=window)
    try:
        model.validate()
    except ValueError as exc:
        print(f"设置无效：{exc}")
        return 1
    saved_key = load_api_key(model.provider)
    reuse = f"；直接回车沿用已保存的 {mask_key(saved_key)}" if saved_key else ""
    key = ask_secret(f"API Key（输入时不显示{reuse}）：").strip() or saved_key or ""
    if not key:
        print("没有输入 API Key，未保存。")
        return 1
    if problem := api_key_problem(key):
        print(problem + "，未保存。")
        return 1
    print("正在测试连接…")
    result = test(model, key)
    print(("✓ " if result.ok else "✗ ") + result.message)
    if not result.ok and ask("仍然保存这些设置吗？[y/N]：").strip().lower() not in {"y", "yes", "是"}:
        print("未保存。")
        return 1
    save_api_key(model.provider, key)
    path = save_settings(Settings(model=model, language=current.language, extra=current.extra))
    print(f"已保存：{model.provider} / {model.model}，上下文窗口 {model.context_window}（{path}）")
    return 0


def scripted_setup(*, base_url: str | None, model: str | None, context_window: int | None, key: str | None,
                   run_test: bool) -> int:
    """``cod-agent setup --base-url … --model … --key-stdin``: unset options keep the current values."""
    current = load_settings()
    now = current.model
    base_url = (base_url or (now.base_url if now else "")).strip()
    if not base_url:
        print("缺少 --base-url（服务地址）。", file=sys.stderr)
        return 2
    if not valid_base_url(base_url):
        print(URL_RULE, file=sys.stderr)
        return 2
    same = _same_service(now, base_url)
    model_name = (model or (now.model if same and now else "")).strip()
    if not model_name:
        print("缺少 --model（模型名称）。", file=sys.stderr)
        return 2
    default_window = now.context_window if same and now else DEFAULT_CONTEXT_WINDOW
    window = default_window if context_window is None else context_window
    settings_model = ModelSettings(provider=service_id(base_url), base_url=base_url, model=model_name,
                                   context_window=window)
    try:
        settings_model.validate()
    except ValueError as exc:
        print(f"设置无效：{exc}", file=sys.stderr)
        return 2
    key = (key or "").strip() or load_api_key(settings_model.provider)
    if not key:
        print("缺少 API Key：用 --key-stdin 或 --key-env 提供。", file=sys.stderr)
        return 2
    if problem := api_key_problem(key):
        print(problem + "。", file=sys.stderr)
        return 2
    if run_test:
        result = check_model(settings_model, key)
        print(("✓ " if result.ok else "✗ ") + result.message)
        if not result.ok:
            return 1
    save_api_key(settings_model.provider, key)
    save_settings(Settings(model=settings_model, language=current.language, extra=current.extra))
    print(f"已保存：{settings_model.provider} / {settings_model.model}，上下文窗口 {settings_model.context_window}")
    return 0


def read_key_from(env: str | None, stdin: bool) -> str | None:
    if env:
        return os.environ.get(env)
    if stdin:
        return sys.stdin.readline().strip()
    return None
