"""The workbench language: an explicit choice, then the environment, config, product and locale."""
import dataclasses
import locale

import pytest

from agent_libos.api.tui.app import WorkbenchApp
from agent_libos.api.tui.product import WorkbenchProduct
from agent_libos.api.tui.ui_language import LANGUAGE_ENV, locale_language, normalize_language, resolve_language
from agent_libos.config import DEFAULT_CONFIG
from tests.support.tui import WorkbenchFixture


def _resolve(language=None, *, environ=None, configured=None, product=None, system=None, langid=None) -> str:
    return resolve_language(language, configured=configured, product=product, environ=environ or {},
                            system_locale=lambda: system, windows_ui_language=lambda: langid)


@pytest.mark.parametrize(("value", "expected"), [
    ("zh", "zh"), ("ZH-cn", "zh"), ("zh_TW.UTF-8", "zh"), ("Chinese", "zh"), ("中文", "zh"), ("cmn", "zh"),
    ("en", "en"), ("en-GB", "en"), ("English", "en"), ("en_US.UTF-8@euro", "en"),
    ("fr", None), ("auto", None), ("", None), ("  ", None), ("C", None), ("POSIX", None), (None, None), (3, None),
])
def test_explicit_language_values_name_chinese_english_or_defer(value, expected) -> None:
    assert normalize_language(value) == expected


@pytest.mark.parametrize(("value", "expected"), [
    ("zh_CN.UTF-8", "zh"), ("Chinese (Simplified)_China", "zh"), ("Chinese_Hong Kong SAR", "zh"),
    ("English_United States", "en"), ("fr_FR.UTF-8", "en"), ("de", "en"),
    ("C", None), ("C.UTF-8", None), ("POSIX", None), ("", None), (None, None),
])
def test_locale_names_map_to_a_ui_language(value, expected) -> None:
    assert locale_language(value) == expected


def test_sources_apply_in_order_explicit_environment_config_product_then_locale() -> None:
    env = {LANGUAGE_ENV: "en", "LANG": "zh_CN.UTF-8"}
    assert _resolve("zh", environ=env, configured="en", product="en") == "zh"
    assert _resolve(None, environ=env, configured="zh", product="zh") == "en"
    assert _resolve(None, environ={"LANG": "en_US.UTF-8"}, configured="zh", product="en") == "zh"
    assert _resolve(None, environ={"LANG": "en_US.UTF-8"}, product="zh") == "zh"
    # "auto" and unsupported values defer to the next source.
    assert _resolve("auto", environ={LANGUAGE_ENV: "system", "LANG": "zh_CN.UTF-8"}, configured=None) == "zh"
    assert _resolve("fr", environ={"LANG": "en_US.UTF-8"}, product="zh") == "zh"


def test_posix_locale_variables_follow_gettext_priority() -> None:
    assert _resolve(environ={"LANGUAGE": "zh_CN:en_US", "LANG": "en_US.UTF-8"}) == "zh"
    assert _resolve(environ={"LANGUAGE": ":en_GB", "LANG": "zh_CN.UTF-8"}) == "en"
    # The neutral C locale names no language, so a later variable decides.
    assert _resolve(environ={"LC_ALL": "C.UTF-8", "LC_MESSAGES": "zh_CN.UTF-8"}) == "zh"
    assert _resolve(environ={"LC_ALL": "POSIX", "LANG": "C"}, system="zh_CN") == "zh"
    assert _resolve(environ={"LC_ALL": "", "LANG": "de_DE.UTF-8"}, system="zh_CN") == "en"


def test_system_locale_then_windows_ui_language_then_english() -> None:
    assert _resolve(system="Chinese (Simplified)_China") == "zh"
    assert _resolve(system="English_United States", langid=0x0804) == "en"
    assert _resolve(system=None, langid=0x0804) == "zh"
    assert _resolve(system="C", langid=0x0404) == "zh"
    assert _resolve(system=None, langid=0x0409) == "en"
    assert _resolve(system=None, langid=None) == "en"


def test_an_unreadable_system_locale_falls_back_to_english(monkeypatch) -> None:
    def broken() -> tuple[str | None, str | None]:
        raise ValueError("unknown locale: UTF-8")

    monkeypatch.setattr(locale, "getlocale", broken)
    assert resolve_language(environ={}, windows_ui_language=lambda: None) == "en"
    assert resolve_language(environ={}, windows_ui_language=lambda: 0x0804) == "zh"


class _Product(WorkbenchProduct):
    language = "zh"


def test_app_resolves_explicit_environment_config_and_product_language(monkeypatch) -> None:
    for name in (LANGUAGE_ENV, "LANGUAGE", "LC_ALL", "LC_MESSAGES"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LANG", "en_US.UTF-8")
    bench = WorkbenchFixture()
    assert WorkbenchApp(bench).language == "en"
    assert WorkbenchApp(bench, product=_Product()).chinese
    assert WorkbenchApp(bench, language="en", product=_Product()).language == "en"
    bench.config = dataclasses.replace(DEFAULT_CONFIG, gui=dataclasses.replace(DEFAULT_CONFIG.gui, tui_language="zh"))
    assert WorkbenchApp(bench).language == "zh"
    monkeypatch.setenv(LANGUAGE_ENV, "en")
    assert WorkbenchApp(bench, product=_Product()).language == "en"
    assert WorkbenchApp(bench, language="zh").language == "zh"
