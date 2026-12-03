"""The COD-Agent tutor image registered by the Host under the coding image id."""

from __future__ import annotations

from importlib import resources

from agent_libos.config import AgentLibOSConfig
from agent_libos.llm.interactive import DIAGNOSE_POSTURE
from agent_libos.models import PROMPT_MODE_LIBOS_DEFAULT, AgentImage

from cod_agent import __version__
from cod_agent.tools import course_tool_names

# Conversation, read-only workspace inspection, scratch writes (confined by
# the turn manifest to .cod-agent/work/), read-only Git, then course tools.
# Deliberately absent: run_shell_command, read_process_messages, deletion,
# MCP/JSON-RPC, child processes, JIT tools, checkpoints and Skill discovery.
BASE_TOOLS: tuple[str, ...] = (
    "human_output",
    "ask_human",
    "receive_process_messages",
    "process_exit",
    "compact_process_context",
    "get_working_directory",
    "read_directory",
    "glob_files",
    "grep_files",
    "read_file_lines",
    "edit_text_file",
    "write_text_file",
    "git_repository_info",
    "git_status",
    "git_diff",
    "git_log",
    "git_show",
    "git_blame",
)


def tutor_prompt() -> str:
    return resources.files("cod_agent").joinpath("prompts", "tutor_system.md").read_text(encoding="utf-8").strip()


def build_tutor_image(config: AgentLibOSConfig) -> AgentImage:
    runtime = config.runtime
    return AgentImage(
        image_id=runtime.coding_image_id,
        name="cod-tutor",
        version=__version__,
        system_prompt=tutor_prompt(),
        prompt_mode=PROMPT_MODE_LIBOS_DEFAULT,
        default_skills=[],
        default_tools=[*BASE_TOOLS, *course_tool_names()],
        context_policy="working_set",
        safety_profile="coding",
        required_capabilities=[
            {"resource": runtime.default_human_resource, "rights": ["write"]},
            {"resource": f"filesystem:{runtime.workspace_namespace}:*", "rights": ["read"]},
        ],
        metadata={
            "role": "cod_lab_troubleshooting_tutor",
            "interactive_posture": DIAGNOSE_POSTURE,
            "course": "tsinghua-cod-2026",
            "product": "COD-Agent",
        },
    )


def register_tutor_image(runtime) -> str:
    """Register (or refresh) the tutor image; returns "registered", "replaced" or "current"."""
    image = build_tutor_image(runtime.config)
    registry = runtime.image_registry
    existing = registry.registered_image(image.image_id)
    if existing is None:
        registry.register(image, actor="cod-agent.host", source="cod-agent")
        return "registered"
    if existing == image:
        return "current"
    registry.register(image, actor="cod-agent.host", replace=True, source="cod-agent")
    return "replaced"
