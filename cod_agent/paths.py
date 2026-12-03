"""Workspace and Host locations used by COD-Agent.

Workspace paths are POSIX-style and relative to the lab project root, because
Agent libOS filesystem and shell primitives resolve them against the workspace.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# Everything COD-Agent creates inside a lab project lives under this folder.
PRODUCT_DIR = ".cod-agent"
# The model may read, write and delete only below this folder.
SCRATCH_DIR = f"{PRODUCT_DIR}/work"
BUILD_DIR = f"{SCRATCH_DIR}/build"
RUN_DIR = f"{SCRATCH_DIR}/run"
# Host-written files (the model has no write authority here).
USAGE_LOG = f"{PRODUCT_DIR}/ai-usage.jsonl"
REPORTS_DIR = f"{PRODUCT_DIR}/reports"
STATE_FILE = f"{PRODUCT_DIR}/state.json"
# HOME/USERPROFILE of course-tool children. It must stay outside SCRATCH_DIR:
# tools read per-user configuration from HOME, and the model can write the scratch.
CHILD_HOME_DIR = f"{PRODUCT_DIR}/home"

_HOME_ENV = "COD_AGENT_HOME"


def _override() -> Path | None:
    value = os.environ.get(_HOME_ENV)
    return Path(value).expanduser() if value else None


def user_config_dir() -> Path:
    """Per-user settings (model profile, credentials)."""
    if (base := _override()) is not None:
        return base / "config"
    if sys.platform == "win32":
        root = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(root) / "COD-Agent"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "COD-Agent"
    root = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(root) / "cod-agent"


def user_cache_dir() -> Path:
    """Per-user caches (course documentation index)."""
    if (base := _override()) is not None:
        return base / "cache"
    if sys.platform == "win32":
        root = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(root) / "COD-Agent" / "Cache"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "COD-Agent"
    root = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(root) / "cod-agent"


def docs_cache_dir() -> Path:
    return user_cache_dir() / "docs"


def user_state_dir() -> Path:
    """Per-user private runtime state (session stores, one SQLite file per project)."""
    if (base := _override()) is not None:
        return base / "state"
    if sys.platform == "win32":
        root = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(root) / "COD-Agent" / "State"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "COD-Agent" / "state"
    root = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(root) / "cod-agent"
