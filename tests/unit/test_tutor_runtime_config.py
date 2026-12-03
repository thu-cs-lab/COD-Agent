from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from agent_libos import Runtime
from agent_libos.config import DEFAULT_CONFIG, AgentLibOSConfig
from agent_libos.config.defaults import (
    CURRENT_CODING_IMAGE_ID,
    LEGACY_CODING_IMAGE_ID,
    is_host_controlled_shell_env_name,
    shell_child_home_parts,
)
from agent_libos.images.default_agents.registry import build_default_images
from agent_libos.llm.client import LLMCompletion
from agent_libos.llm.interactive import budget_stopped
from agent_libos.models import PROMPT_MODE_LIBOS_DEFAULT, AgentImage, ProcessStatus, ResourceBudget

_HOST_IMAGE_ID = "cod-tutor:test"


def _runtime_config(**fields: Any) -> AgentLibOSConfig:
    return replace(DEFAULT_CONFIG, runtime=replace(DEFAULT_CONFIG.runtime, **fields))


def _host_config() -> AgentLibOSConfig:
    return _runtime_config(coding_image_source="host", coding_image_id=_HOST_IMAGE_ID)


def _host_image(version: str = "t1") -> AgentImage:
    return AgentImage(
        image_id=_HOST_IMAGE_ID,
        name="cod-tutor",
        version=version,
        system_prompt="Explain failures; never edit the student's files.",
        prompt_mode=PROMPT_MODE_LIBOS_DEFAULT,
        default_skills=[],
        default_tools=[],
        metadata={"product": "test"},
    )


def test_new_defaults_keep_existing_behavior() -> None:
    assert DEFAULT_CONFIG.runtime.coding_image_source == "builtin"
    assert DEFAULT_CONFIG.gui.tui_language is None
    assert DEFAULT_CONFIG.gui.tui_turn_tool_budget is None
    assert DEFAULT_CONFIG.gui.tui_turn_llm_call_budget is None
    assert DEFAULT_CONFIG.gui.tui_model_auto_retries == 0
    assert DEFAULT_CONFIG.gui.tui_model_retry_backoff_s == (5.0, 20.0)
    assert DEFAULT_CONFIG.shell.env_passthrough == ()
    assert DEFAULT_CONFIG.shell.child_home is None
    profile = DEFAULT_CONFIG.llm.profiles["default"]
    assert profile.accept_stop_with_tool_calls is False
    assert profile.send_parallel_tool_calls is True
    assert profile.send_strict_tools is True


def test_builtin_source_builds_the_coding_image_and_legacy_alias() -> None:
    images = build_default_images(DEFAULT_CONFIG)

    assert CURRENT_CODING_IMAGE_ID in images
    assert LEGACY_CODING_IMAGE_ID in images


def test_host_source_leaves_the_coding_image_to_the_host() -> None:
    images = build_default_images(_host_config())

    assert _HOST_IMAGE_ID not in images
    assert CURRENT_CODING_IMAGE_ID not in images
    assert LEGACY_CODING_IMAGE_ID not in images
    assert DEFAULT_CONFIG.runtime.default_image_id in images


@pytest.mark.parametrize("image_id", [CURRENT_CODING_IMAGE_ID, LEGACY_CODING_IMAGE_ID])
def test_host_source_rejects_builtin_coding_ids(image_id: str) -> None:
    with pytest.raises(ValueError, match="coding_image_source"):
        _runtime_config(coding_image_source="host", coding_image_id=image_id)


def test_host_source_cannot_claim_another_builtin_image_id() -> None:
    config = _runtime_config(coding_image_source="host", coding_image_id=DEFAULT_CONFIG.runtime.default_image_id)

    with pytest.raises(ValueError, match="must not reuse a built-in AgentImage id"):
        build_default_images(config)


@pytest.mark.parametrize("value", ["Host", "", "module", None])
def test_coding_image_source_is_a_closed_choice(value: Any) -> None:
    with pytest.raises(ValueError, match="coding_image_source"):
        _runtime_config(coding_image_source=value)


def test_host_coding_image_registers_spawns_and_survives_reopen(tmp_path: Path) -> None:
    config = _host_config()
    target = str(tmp_path / "runtime.sqlite")
    candidate = _host_image()

    runtime = Runtime.open(target, config=config)
    try:
        registry = runtime.image_registry
        assert registry.registered_image(_HOST_IMAGE_ID) is None
        assert registry.registered_image(CURRENT_CODING_IMAGE_ID) is None
        assert registry.registered_image(LEGACY_CODING_IMAGE_ID) is None

        registry.register(candidate, actor="test.host", source="test")
        pid = runtime.process.spawn(image=_HOST_IMAGE_ID, goal="probe the host image")

        assert runtime.process.get(pid).image_id == _HOST_IMAGE_ID
    finally:
        runtime.close()

    reopened = Runtime.open(target, config=config)
    try:
        registry = reopened.image_registry
        assert registry.registered_image(_HOST_IMAGE_ID) == candidate
        assert registry.registered_image(CURRENT_CODING_IMAGE_ID) is None

        updated = _host_image(version="t2")
        registry.register(updated, actor="test.host", replace=True, source="test")

        assert registry.registered_image(_HOST_IMAGE_ID) == updated
        pid = reopened.process.spawn(image=_HOST_IMAGE_ID, goal="probe the updated image")
        assert reopened.process.get(pid).image_id == _HOST_IMAGE_ID
    finally:
        reopened.close()


def test_host_mode_open_does_not_need_the_host_image(tmp_path: Path) -> None:
    runtime = Runtime.open(str(tmp_path / "runtime.sqlite"), config=_host_config())
    try:
        pid = runtime.process.spawn(image=DEFAULT_CONFIG.runtime.default_image_id, goal="base still works")
        assert runtime.process.get(pid).status is not ProcessStatus.FAILED
    finally:
        runtime.close()


def _gui_config(**fields: Any) -> AgentLibOSConfig:
    return replace(DEFAULT_CONFIG, gui=replace(DEFAULT_CONFIG.gui, **fields))


def test_tui_settings_accept_valid_values() -> None:
    config = _gui_config(
        tui_language="zh",
        tui_turn_tool_budget=40,
        tui_turn_llm_call_budget=12,
        tui_model_auto_retries=0,
        tui_model_retry_backoff_s=(),
    )

    assert config.gui.tui_language == "zh"
    assert _gui_config(tui_language="en", tui_model_retry_backoff_s=(0.0, 600.0)).gui.tui_language == "en"


@pytest.mark.parametrize(
    ("fields", "name"),
    [
        ({"tui_language": "fr"}, "tui_language"),
        ({"tui_language": "ZH"}, "tui_language"),
        ({"tui_turn_tool_budget": 0}, "tui_turn_tool_budget"),
        ({"tui_turn_tool_budget": True}, "tui_turn_tool_budget"),
        ({"tui_turn_llm_call_budget": -1}, "tui_turn_llm_call_budget"),
        ({"tui_turn_llm_call_budget": 2.5}, "tui_turn_llm_call_budget"),
        ({"tui_model_auto_retries": -1}, "tui_model_auto_retries"),
        ({"tui_model_auto_retries": 11}, "tui_model_auto_retries"),
        ({"tui_model_auto_retries": True}, "tui_model_auto_retries"),
        ({"tui_model_retry_backoff_s": (-1.0,)}, "tui_model_retry_backoff_s"),
        ({"tui_model_retry_backoff_s": (601.0,)}, "tui_model_retry_backoff_s"),
        ({"tui_model_retry_backoff_s": (float("nan"),)}, "tui_model_retry_backoff_s"),
        ({"tui_model_retry_backoff_s": (1.0,) * 11}, "tui_model_retry_backoff_s"),
        ({"tui_model_auto_retries": 2, "tui_model_retry_backoff_s": ()}, "tui_model_retry_backoff_s"),
    ],
)
def test_tui_settings_reject_invalid_values(fields: dict[str, Any], name: str) -> None:
    with pytest.raises(ValueError, match=name):
        _gui_config(**fields)


def _shell_config(**fields: Any) -> AgentLibOSConfig:
    return replace(DEFAULT_CONFIG, shell=replace(DEFAULT_CONFIG.shell, **fields))


def test_shell_child_settings_accept_valid_values() -> None:
    config = _shell_config(env_passthrough=("VIVADO_HOME", "Xilinx_License"), child_home=".cod-agent/work/home")

    assert config.shell.env_passthrough == ("VIVADO_HOME", "Xilinx_License")
    assert shell_child_home_parts(config.shell.child_home) == (".cod-agent", "work", "home")


@pytest.mark.parametrize(
    "names",
    [
        ("PATH",),
        ("home",),
        ("UserProfile",),
        ("PYTHONUTF8",),
        ("PYTHONIOENCODING",),
        ("GIT_DIR",),
        ("git_config_global",),
        ("GCM_INTERACTIVE",),
        ("1BAD",),
        ("A=B",),
        ("",),
        ("SAME", "same"),
    ],
)
def test_shell_env_passthrough_rejects_reserved_or_malformed_names(names: tuple[str, ...]) -> None:
    with pytest.raises(ValueError, match="env_passthrough"):
        _shell_config(env_passthrough=names)


@pytest.mark.parametrize(
    "value",
    ["", " home", "home ", "/abs/home", "../home", "a/../b", "a//b", "./home", "home.", "C:\\home", "a\\b",
     "c:/x", "a/b\n", "x" * 256],
)
def test_shell_child_home_rejects_paths_outside_the_workspace_grammar(value: str) -> None:
    with pytest.raises(ValueError, match="child_home"):
        _shell_config(child_home=value)


def test_host_controlled_names_cover_prefixes_case_insensitively() -> None:
    assert is_host_controlled_shell_env_name("Path")
    assert is_host_controlled_shell_env_name("git_ssh_command")
    assert not is_host_controlled_shell_env_name("LANG")


class _ParallelBatchClient:
    def __init__(self, actions: list[dict[str, Any]]) -> None:
        self.actions = actions

    def complete_action(self, messages: list[dict[str, str]], tools: list[dict[str, object]]) -> LLMCompletion:
        tool_calls = []
        for index, action in enumerate(self.actions, start=1):
            arguments = {key: value for key, value in action.items() if key != "action"}
            tool_calls.append({"id": f"batch_{index}", "name": str(action["action"]), "arguments": json.dumps(arguments)})
        return LLMCompletion(content="", tool_calls=tool_calls)


def test_parallel_batch_over_tool_budget_stops_with_budget_outcome() -> None:
    config = replace(
        DEFAULT_CONFIG,
        llm=replace(DEFAULT_CONFIG.llm, parallel_tool_calls=True, action_repair_attempts=1),
    )
    runtime = Runtime.open(":memory:", config=config)
    try:
        runtime.llm.client = _ParallelBatchClient(
            [
                {"action": "create_memory_object", "type": "observation", "payload": {"should_not_run": True}},
                {"action": "process_exit", "payload": {"done": True}},
            ]
        )
        pid = runtime.process.spawn(
            image="base-agent:v0", goal="budget batch", resource_budget=ResourceBudget(max_tool_calls=1),
        )
        runtime.skills.activate_skill(pid, "agent-libos-object-memory", actor=pid)

        result = runtime.run_next_process_once()
        process = runtime.process.get(pid)

        assert result is not None and not result["ok"]
        assert "parallel tool call batch exceeds remaining tool-call budget" in result["error"]
        assert process.status is ProcessStatus.KILLED
        assert process.outcome is not None and process.outcome.code == "resource_limit_exceeded"
        assert budget_stopped(process)
        assert process.resource_usage.tool_calls == 0
        assert not any(record.action == "tool.call" for record in runtime.audit.trace())
    finally:
        runtime.close()
