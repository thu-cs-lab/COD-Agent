"""Terminal setup wizard: choose a model provider, store the key, test the connection."""

from __future__ import annotations

import getpass
import os
import sys
from collections.abc import Callable

from cod_agent.modelcheck import ModelCheck, check_model
from cod_agent.paths import user_config_dir
from cod_agent.providers import DEFAULT_CONTEXT_WINDOW, ProviderPreset, available_presets, valid_base_url
from cod_agent.settings import (
    ModelSettings, Settings, load_api_key, load_settings, mask_key, save_api_key, save_settings,
)

Ask = Callable[[str], str]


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


def _choose_preset(presets: list[ProviderPreset], current: Settings, ask: Ask) -> ProviderPreset | None:
    print("可选的模型服务（都使用 OpenAI 兼容接口）：")
    default_index = None
    for index, item in enumerate(presets, 1):
        mark = ""
        if current.model and current.model.provider == item.id:
            mark = "  ← 当前"
            default_index = index
        print(f"  {index}) {item.label}{mark}")
    hint = f"，直接回车保留第 {default_index} 项" if default_index else ""
    while True:
        raw = ask(f"选择 [1-{len(presets)}]{hint}：").strip()
        if not raw and default_index:
            return presets[default_index - 1]
        if raw.isdigit() and 1 <= int(raw) <= len(presets):
            return presets[int(raw) - 1]
        if not raw:
            return None
        print("请输入列表中的序号。")


def interactive_setup(ask: Ask = _ask, ask_secret: Ask = _ask_secret,
                      test: Callable[[ModelSettings, str | None], ModelCheck] = check_model) -> int:
    current = load_settings()
    print("COD-Agent 模型设置")
    print("密钥只保存在本机用户目录（" + str(user_config_dir()) + "），不会写进实验项目。")
    print()
    presets = available_presets()
    chosen = _choose_preset(presets, current, ask)
    if chosen is None:
        print("未做修改。")
        return 1
    if chosen.notes:
        for note in chosen.notes:
            print("· " + note)
    same = current.model is not None and current.model.provider == chosen.id
    base_url = chosen.base_url
    if chosen.editable_url:
        default_url = current.model.base_url if same and current.model else ""
        while True:
            raw = ask(f"服务地址（OpenAI 兼容，通常以 /v1 结尾）{f' [{default_url}]' if default_url else ''}：").strip()
            base_url = raw or default_url
            if valid_base_url(base_url):
                break
            print("地址需要以 https:// 开头，且不能包含用户名、密码或查询参数。")
    default_model = current.model.model if same and current.model else chosen.model
    model_name = ask(f"模型名称 [{default_model}]：").strip() or default_model
    while not model_name:
        model_name = ask("模型名称：").strip()
    context = chosen.context_window
    if chosen.editable_url:
        default_context = current.model.context_window if same and current.model else DEFAULT_CONTEXT_WINDOW
        raw = ask(f"上下文窗口（token 数）[{default_context}]：").strip()
        context = int(raw) if raw.isdigit() else default_context
    model = ModelSettings(provider=chosen.id, base_url=base_url, model=model_name, context_window=context)
    try:
        model.validate()
    except ValueError as exc:
        print(f"设置无效：{exc}")
        return 1
    saved_key = load_api_key(chosen.id)
    if chosen.key_hint:
        print("提示：" + chosen.key_hint)
    if chosen.homepage:
        print("说明页面：" + chosen.homepage)
    key = ask_secret(f"API Key（输入时不显示{'；直接回车沿用已保存的 ' + mask_key(saved_key) if saved_key else ''}）：").strip()
    key = key or saved_key or ""
    if not key:
        print("没有输入 API Key，未保存。")
        return 1
    print("正在测试连接…")
    result = test(model, key)
    print(("✓ " if result.ok else "✗ ") + result.message)
    if not result.ok and ask("仍然保存这些设置吗？[y/N]：").strip().lower() not in {"y", "yes", "是"}:
        print("未保存。")
        return 1
    save_api_key(chosen.id, key)
    path = save_settings(Settings(model=model, language=current.language, extra=current.extra))
    print(f"已保存：{chosen.label} / {model.model}（{path}）")
    return 0


def scripted_setup(provider: str, *, model: str | None, base_url: str | None, context_window: int | None,
                   key: str | None, run_test: bool) -> int:
    presets = {item.id: item for item in available_presets()}
    chosen = presets.get(provider)
    if chosen is None:
        print(f"未知的服务：{provider}（可选：{', '.join(presets)}）", file=sys.stderr)
        return 2
    current = load_settings()
    settings_model = ModelSettings(
        provider=chosen.id,
        base_url=base_url or chosen.base_url,
        model=model or chosen.model,
        context_window=context_window or chosen.context_window,
    )
    try:
        settings_model.validate()
    except ValueError as exc:
        print(f"设置无效：{exc}", file=sys.stderr)
        return 2
    key = (key or "").strip() or load_api_key(chosen.id)
    if not key:
        print("缺少 API Key：用 --key-stdin 或 --key-env 提供。", file=sys.stderr)
        return 2
    if run_test:
        result = check_model(settings_model, key)
        print(("✓ " if result.ok else "✗ ") + result.message)
        if not result.ok:
            return 1
    save_api_key(chosen.id, key)
    save_settings(Settings(model=settings_model, language=current.language, extra=current.extra))
    print(f"已保存：{chosen.label} / {settings_model.model}")
    return 0


def read_key_from(env: str | None, stdin: bool) -> str | None:
    if env:
        return os.environ.get(env)
    if stdin:
        return sys.stdin.readline().strip()
    return None
