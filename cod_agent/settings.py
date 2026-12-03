"""Per-user model settings and the locally stored API key.

Settings live in ``settings.json`` and the key in ``credentials.json`` in the
user configuration directory (owner-only permissions on POSIX).  Neither file
is ever placed inside a lab project.  The launcher exports the key to the
COD-Agent process environment only; Agent libOS never passes it to shell
children (they receive an allowlisted environment).
"""

from __future__ import annotations

import json
import os
import stat
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from cod_agent.paths import user_config_dir
from cod_agent.providers import DEFAULT_CONTEXT_WINDOW, MAX_CONTEXT_WINDOW, MIN_CONTEXT_WINDOW, valid_base_url

SETTINGS_FILE = "settings.json"
CREDENTIALS_FILE = "credentials.json"
KEY_ENV = "COD_AGENT_API_KEY"
SETTINGS_VERSION = 1


@dataclass(frozen=True)
class ModelSettings:
    # The service's key slot (``providers.service_id``: host[:port] of base_url).
    provider: str
    base_url: str
    model: str
    context_window: int = DEFAULT_CONTEXT_WINDOW
    max_output_tokens: int = 8_192

    def validate(self) -> None:
        if not self.provider:
            raise ValueError("缺少服务标识")
        if not self.model.strip():
            raise ValueError("模型名称不能为空")
        if not valid_base_url(self.base_url):
            raise ValueError("服务地址必须是 https:// 开头的网址（本机调试可用 http://127.0.0.1）")
        if not MIN_CONTEXT_WINDOW <= self.context_window <= MAX_CONTEXT_WINDOW:
            raise ValueError(f"上下文窗口应在 {MIN_CONTEXT_WINDOW} 到 {MAX_CONTEXT_WINDOW} 之间（当前为 "
                             f"{self.context_window}；COD-Agent 的说明和工具描述就占约 2 万 token）")
        # max_output_tokens has no upper bound: the configuration caps each answer at a quarter of the window.
        if self.max_output_tokens < 512:
            raise ValueError("单次输出上限不合理")


@dataclass(frozen=True)
class Settings:
    model: ModelSettings | None = None
    language: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def configured(self) -> bool:
        return self.model is not None


def _config_dir() -> Path:
    return user_config_dir()


def _write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        try:
            os.chmod(path.parent, stat.S_IRWXU)
        except OSError:
            pass
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}-", dir=path.parent)
    try:
        if os.name == "posix":
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def load_settings() -> Settings:
    path = _config_dir() / SETTINGS_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return Settings()
    if not isinstance(data, dict):
        return Settings()
    model = None
    raw = data.get("model")
    if isinstance(raw, dict):
        try:
            candidate = ModelSettings(
                provider=str(raw.get("provider", "")),
                base_url=str(raw.get("base_url", "")),
                model=str(raw.get("model", "")),
                context_window=int(raw.get("context_window") or DEFAULT_CONTEXT_WINDOW),
                max_output_tokens=int(raw.get("max_output_tokens") or 8_192),
            )
            candidate.validate()
            model = candidate
        except (TypeError, ValueError):
            model = None
    language = data.get("language") if data.get("language") in {"zh", "en"} else None
    extra = {k: v for k, v in data.items() if k not in {"model", "language", "version"}}
    return Settings(model=model, language=language, extra=extra)


def save_settings(settings: Settings) -> Path:
    if settings.model is not None:
        settings.model.validate()
    data: dict[str, Any] = {"version": SETTINGS_VERSION, **settings.extra}
    if settings.model is not None:
        data["model"] = asdict(settings.model)
    if settings.language:
        data["language"] = settings.language
    path = _config_dir() / SETTINGS_FILE
    _write_private(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    return path


def _load_credentials() -> dict[str, str]:
    path = _config_dir() / CREDENTIALS_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    keys = data.get("api_keys") if isinstance(data, dict) else None
    return {str(k): str(v) for k, v in keys.items() if isinstance(v, str)} if isinstance(keys, dict) else {}


def load_api_key(provider: str) -> str | None:
    key = _load_credentials().get(provider, "").strip()
    return key or None


def api_key_problem(key: str) -> str | None:
    """Why ``key`` cannot be an API key, or None."""
    key = key.strip()
    if not key:
        return "API Key 不能为空"
    if any(ch.isspace() for ch in key):
        return "API Key 不能包含空格或换行"
    if len(key) > 512:
        return "API Key 太长（超过 512 个字符），可能粘贴了多余的内容"
    if not key.isascii() or not key.isprintable():
        return "API Key 只能包含英文字母、数字和符号"
    return None


def save_api_key(provider: str, key: str) -> Path:
    key = key.strip()
    if problem := api_key_problem(key):
        raise ValueError(problem)
    keys = _load_credentials()
    keys[provider] = key
    path = _config_dir() / CREDENTIALS_FILE
    _write_private(path, json.dumps({"api_keys": keys}, indent=2) + "\n")
    return path


def forget_api_key(provider: str) -> None:
    keys = _load_credentials()
    if keys.pop(provider, None) is not None:
        _write_private(_config_dir() / CREDENTIALS_FILE, json.dumps({"api_keys": keys}, indent=2) + "\n")


def mask_key(key: str | None) -> str:
    if not key:
        return "（未设置）"
    return f"{key[:3]}…{key[-4:]}" if len(key) > 10 else "已设置"
