"""Compose the Agent libOS configuration COD-Agent runs with."""

from __future__ import annotations

import dataclasses
from typing import Any

from agent_libos.config import DEFAULT_CONFIG, AgentLibOSConfig
from agent_libos.config.defaults import LLMProfile

from cod_agent import __version__
from cod_agent.paths import CHILD_HOME_DIR
from cod_agent.settings import KEY_ENV, Settings

PROFILE_ID = "cod"
TUTOR_IMAGE_ID = f"cod-tutor:{__version__}"

# Per-turn soft limits: at the soft limit the Host asks the tutor to wrap up;
# past soft + max(4, soft // 4) it stops the turn (the conversation continues
# with the next message).  Generous on purpose: a hard bug can take a long
# search, and the student pays for (and can stop) every call.
TURN_LLM_CALLS = 360
TURN_TOOL_CALLS = 720
# Whole-conversation ceilings for one process (follow-up turns share it).
PROCESS_TOOL_CALLS = 30_000
PROCESS_LLM_CALLS = 12_000
VCD_READ_LIMIT = 32 * 1024 * 1024
# Requests are not streamed, so a reasoning model can be silent for minutes
# before an 8K-token answer arrives, and a timed-out request is still billed.
# One attempt may therefore use the whole call deadline; quick failures
# (connection errors, 429, 5xx) are still retried inside it.
TIMEOUT_S = 300.0
LOGICAL_TIMEOUT_S = 300.0
# The workbench retries a failed call once more after this pause: a timeout
# reaches the student after at most 300 + 20 + 300 seconds.
AUTO_RETRIES = 1
RETRY_BACKOFF_S = (20.0,)
# Never resolves (RFC 2606): before setup nothing can reach a provider.
_UNCONFIGURED_URL = "https://cod-agent-unconfigured.invalid"


def _replace_known(obj: Any, **values: Any) -> Any:
    """``dataclasses.replace`` that skips fields an older core does not define yet."""
    names = {f.name for f in dataclasses.fields(obj)}
    return dataclasses.replace(obj, **{key: value for key, value in values.items() if key in names})


def model_profile(settings: Settings) -> LLMProfile:
    model = settings.model
    if model is None:
        # A placeholder keeps the workbench usable for reading history and
        # running /setup.  Sending is blocked because the launcher never
        # exports a key before setup, and the address cannot be reached.
        return LLMProfile(base_url=_UNCONFIGURED_URL, model="not-configured", api_key_env=KEY_ENV,
                          api_mode="chat", allow_custom_base_url=True, timeout_s=TIMEOUT_S,
                          logical_call_timeout_s=LOGICAL_TIMEOUT_S, max_tokens=8_192,
                          max_input_tokens_per_call=56_000, max_total_tokens_per_call=65_536,
                          context_window_tokens=65_536)
    window = model.context_window
    output = min(model.max_output_tokens, window // 4)
    return LLMProfile(
        base_url=model.base_url,
        model=model.model,
        api_key_env=KEY_ENV,
        api_mode="chat",
        allow_custom_base_url=True,
        timeout_s=TIMEOUT_S,
        logical_call_timeout_s=LOGICAL_TIMEOUT_S,
        max_retries=2,
        temperature=0.2,
        max_tokens=output,
        max_input_tokens_per_call=window - output,
        max_total_tokens_per_call=window,
        context_window_tokens=window,
        # Thinking models bill reasoning beyond max_tokens (DeepSeek did: 8609 > 8192);
        # reserve up to the context window, which bounds any single call.
        reserved_completion_tokens=window,
    )


def build_config(settings: Settings, *, base: AgentLibOSConfig = DEFAULT_CONFIG,
                 language: str | None = None) -> AgentLibOSConfig:
    profile = model_profile(settings)
    runtime = _replace_known(base.runtime, coding_image_id=TUTOR_IMAGE_ID, coding_image_source="host")
    llm = dataclasses.replace(base.llm, profiles={PROFILE_ID: profile}, default_profile_id=PROFILE_ID,
                              persist_full_io=False)
    process = dataclasses.replace(base.process, max_tool_calls=PROCESS_TOOL_CALLS, max_llm_calls=PROCESS_LLM_CALLS)
    tools = dataclasses.replace(base.tools, filesystem_read_hard_limit_bytes=max(
        VCD_READ_LIMIT, base.tools.filesystem_read_hard_limit_bytes))
    gui = _replace_known(
        base.gui,
        tui_language=language or settings.language,
        tui_turn_llm_call_budget=TURN_LLM_CALLS,
        tui_turn_tool_budget=TURN_TOOL_CALLS,
        tui_model_auto_retries=AUTO_RETRIES,
        tui_model_retry_backoff_s=RETRY_BACKOFF_S,
    )
    shell = _replace_known(base.shell, child_home=CHILD_HOME_DIR)
    return dataclasses.replace(base, runtime=runtime, llm=llm, process=process, tools=tools, gui=gui, shell=shell)
