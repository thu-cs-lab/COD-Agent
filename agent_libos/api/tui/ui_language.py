"""Choose the workbench language: Simplified Chinese ("zh") or English ("en").

The order is: an explicit choice (CLI), the ``AGENT_LIBOS_LANGUAGE`` environment
variable, the Host config (``gui.tui_language``), the product default, the
POSIX locale variables and finally the operating system locale (including
Windows names such as ``Chinese (Simplified)_China``).
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
import locale
import os
import sys

LANGUAGE_ENV = "AGENT_LIBOS_LANGUAGE"
_LOCALE_ENV = ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG")
# Values that ask for automatic detection rather than naming a language.
_AUTOMATIC = frozenset({"", "auto", "system", "default", "locale"})
# Locales that carry no language preference (the C library's neutral locale).
_NEUTRAL = frozenset({"c", "posix"})
_CHINESE = ("zh", "chinese", "zho", "cmn", "中文", "汉语", "漢語", "简体中文")
_ENGLISH = ("en", "english")
# Windows LANGID primary language for Chinese (zh-CN 0x0804, zh-TW 0x0404, ...).
_WINDOWS_CHINESE = 0x04


def _base(value: str) -> str:
    """Strip the encoding and modifier from a locale name and lowercase it."""
    text = value.strip().lower()
    return text.split(".", 1)[0].split("@", 1)[0].strip()


def _is_chinese(base: str) -> bool:
    return base.startswith(_CHINESE) or "chinese" in base


def normalize_language(value: object) -> str | None:
    """Map an explicit choice such as ``zh``, ``zh-CN`` or ``English`` to a UI language.

    Returns None for automatic or unsupported values, so the next source decides.
    """
    if not isinstance(value, str) or value.strip().lower() in _AUTOMATIC:
        return None
    base = _base(value)
    if not base or base in _NEUTRAL:
        return None
    if _is_chinese(base):
        return "zh"
    if base.startswith(_ENGLISH):
        return "en"
    return None


def locale_language(value: object) -> str | None:
    """Map a POSIX or Windows locale name; a non-Chinese locale means English."""
    if not isinstance(value, str):
        return None
    base = _base(value)
    if not base or base in _NEUTRAL:
        return None
    return "zh" if _is_chinese(base) else "en"


def _system_locale() -> str | None:
    try:
        return locale.getlocale()[0]
    except (ValueError, TypeError):
        return None


def _windows_ui_language() -> int | None:
    """The Windows user interface LANGID, or None elsewhere or when unavailable."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes

        return int(ctypes.windll.kernel32.GetUserDefaultUILanguage())  # type: ignore[attr-defined]
    except (AttributeError, OSError, ValueError):
        return None


def resolve_language(
    language: str | None = None,
    *,
    configured: object = None,
    product: object = None,
    environ: Mapping[str, str] | None = None,
    system_locale: Callable[[], str | None] = _system_locale,
    windows_ui_language: Callable[[], int | None] = _windows_ui_language,
) -> str:
    """Return ``"zh"`` or ``"en"`` from the first source that names a language."""
    env = os.environ if environ is None else environ
    for candidate in (language, env.get(LANGUAGE_ENV), configured, product):
        if chosen := normalize_language(candidate):
            return chosen
    for name in _LOCALE_ENV:
        value = env.get(name) or ""
        if name == "LANGUAGE":
            # GNU gettext priority list, for example "zh_CN:en_US".
            value = next((item for item in value.split(":") if item.strip()), "")
        if chosen := locale_language(value):
            return chosen
    if chosen := locale_language(system_locale()):
        return chosen
    langid = windows_ui_language()
    if langid is not None:
        return "zh" if langid & 0x3FF == _WINDOWS_CHINESE else "en"
    return "en"


__all__ = ["LANGUAGE_ENV", "locale_language", "normalize_language", "resolve_language"]
