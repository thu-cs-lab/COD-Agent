"""Model provider presets for the setup wizard.

Every preset is an OpenAI-compatible Chat Completions endpoint.  Model names
change often, so each preset only *suggests* a model; the wizard lets the
student edit it and verifies it with a live request.  The suggestions were
checked against each provider's model list and retirement notices on
2026-12-03; most current models think before answering, which the tutor's
non-streaming calls and per-call token reserve already allow for.  A course may ship a
gateway preset in ``course.toml`` (packaged next to this module, or a file the
TA distributes into the user config directory).  No URL or key of any real
course deployment is embedded in the source.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from cod_agent.paths import user_config_dir

COURSE_FILE_ENV = "COD_AGENT_COURSE_FILE"
DEFAULT_CONTEXT_WINDOW = 65_536
# The tutor's instructions and tool descriptions take about 20K tokens and each
# call reserves up to 8K for the answer: a 24K window refuses every question,
# 32K leaves room for a short exchange (one or two file reads per turn).
MIN_CONTEXT_WINDOW = 32_768


@dataclass(frozen=True)
class ProviderPreset:
    id: str
    label: str
    base_url: str
    model: str
    context_window: int = DEFAULT_CONTEXT_WINDOW
    key_hint: str = ""
    homepage: str = ""
    editable_url: bool = False
    notes: tuple[str, ...] = field(default_factory=tuple)


PRESETS: tuple[ProviderPreset, ...] = (
    ProviderPreset(
        "deepseek", "DeepSeek（深度求索）", "https://api.deepseek.com", "deepseek-flash", 131_072,
        key_hint="在 platform.deepseek.com 的 API keys 页面创建，形如 sk-…", homepage="https://platform.deepseek.com",
    ),
    ProviderPreset(
        "dashscope", "通义千问（阿里云百炼）", "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen3.7-plus",
        131_072, key_hint="在阿里云百炼控制台的 API-KEY 页面创建，形如 sk-…", homepage="https://bailian.console.aliyun.com",
    ),
    ProviderPreset(
        "zhipu", "智谱 GLM（BigModel）", "https://open.bigmodel.cn/api/paas/v4", "glm-4.6", 131_072,
        key_hint="在 open.bigmodel.cn 的 API Keys 页面创建", homepage="https://open.bigmodel.cn",
    ),
    ProviderPreset(
        "siliconflow", "硅基流动（SiliconFlow）", "https://api.siliconflow.cn/v1", "deepseek-ai/DeepSeek-V3",
        65_536, key_hint="在 cloud.siliconflow.cn 的 API 密钥页面创建，形如 sk-…", homepage="https://cloud.siliconflow.cn",
    ),
    ProviderPreset(
        "ark", "火山方舟（豆包）", "https://ark.cn-beijing.volces.com/api/v3", "doubao-seed-2-0-lite-260428", 131_072,
        key_hint="在火山方舟控制台的 API Key 管理页面创建；模型名也可以填推理接入点 ID（ep-…）",
        homepage="https://console.volcengine.com/ark",
    ),
    ProviderPreset(
        "custom", "其他 OpenAI 兼容服务（自定义地址）", "", "", DEFAULT_CONTEXT_WINDOW,
        key_hint="填写服务商提供的 API Key", editable_url=True,
    ),
)


def preset(preset_id: str) -> ProviderPreset | None:
    return next((item for item in PRESETS if item.id == preset_id), None)


def course_preset() -> ProviderPreset | None:
    """The course gateway preset, if the course configured one."""
    data = load_course_file()
    gateway = data.get("gateway") if isinstance(data, dict) else None
    if not isinstance(gateway, dict):
        return None
    base_url = str(gateway.get("base_url") or "").strip()
    model = str(gateway.get("model") or "").strip()
    if not base_url or not model or not valid_base_url(base_url):
        return None
    api_mode = str(gateway.get("api_mode") or "chat")
    if api_mode != "chat":
        return None
    try:
        context = int(gateway.get("context_window") or DEFAULT_CONTEXT_WINDOW)
    except (TypeError, ValueError):
        context = DEFAULT_CONTEXT_WINDOW
    notes = gateway.get("notes")
    # Kept as declared: setup explains a window that is too small for the tutor.
    return ProviderPreset(
        "course", str(gateway.get("name") or "课程提供的模型网关"), base_url, model, context,
        key_hint=str(gateway.get("key_hint") or "使用课程发放的密钥"),
        homepage=str(gateway.get("homepage") or ""),
        notes=tuple(str(item) for item in notes) if isinstance(notes, list) else (),
    )


def available_presets() -> list[ProviderPreset]:
    course = course_preset()
    return ([course] if course else []) + list(PRESETS)


def load_course_file() -> dict[str, Any]:
    """Read the course file: $COD_AGENT_COURSE_FILE, then the user config dir, then the package."""
    candidates: list[Path] = []
    if value := os.environ.get(COURSE_FILE_ENV):
        candidates.append(Path(value).expanduser())
    candidates.append(user_config_dir() / "course.toml")
    for path in candidates:
        try:
            return tomllib.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue
        except (OSError, ValueError, tomllib.TOMLDecodeError):
            return {}
    try:
        text = resources.files("cod_agent").joinpath("course.toml").read_text(encoding="utf-8")
    except (FileNotFoundError, OSError):
        return {}
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return {}


def valid_base_url(url: str) -> bool:
    """Accept http(s) URLs without credentials, query or fragment."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    if parts.scheme not in {"https", "http"} or not parts.hostname:
        return False
    if parts.username or parts.password or parts.query or parts.fragment:
        return False
    if parts.scheme == "http" and parts.hostname not in {"127.0.0.1", "localhost", "::1"}:
        # Keys must not travel in clear text over a network.
        return False
    return True
