"""Course tools registered by the Host for the COD-Agent tutor image.

Each submodule exports ``TOOLS``: a tuple of Agent libOS tool classes.  Tools
perform workspace and command effects only through runtime primitives under
``ctx.pid``; the per-turn Task Authority Manifest decides what is allowed.
Submodules that run external commands also export ``shell_grants(resources)``
returning the exact Host-issued shell capabilities their commands need.
"""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from agent_libos import Runtime
    from agent_libos.api.tui.product import TurnResources
    from agent_libos.tools.base import BaseAgentTool

_MODULES = ("docs", "logs", "rv32", "vcd", "hdl", "doctor")
REGISTERED_BY = "cod-agent.host"


def _loaded() -> list[Any]:
    modules = []
    for name in _MODULES:
        try:
            modules.append(import_module(f"{__name__}.{name}"))
        except ModuleNotFoundError as exc:  # a tool family not shipped in this build
            if exc.name != f"{__name__}.{name}":
                raise
    return modules


def course_tools() -> list[BaseAgentTool]:
    return [tool_type() for module in _loaded() for tool_type in getattr(module, "TOOLS", ())]


def course_tool_names() -> list[str]:
    return [tool.name for tool in course_tools()]


def register_course_tools(runtime: Runtime) -> list[str]:
    """Register every course tool once per Runtime (idempotent per process)."""
    names = []
    for tool in course_tools():
        try:
            runtime.tools.resolve(tool.name)
        except Exception:
            runtime.tools.register_tool(tool, registered_by=REGISTERED_BY)
        names.append(tool.name)
    return names


def course_shell_grants(resources: TurnResources) -> list[dict[str, Any]]:
    grants: list[dict[str, Any]] = []
    for module in _loaded():
        if hasattr(module, "shell_grants"):
            grants.extend(module.shell_grants(resources))
    return grants
