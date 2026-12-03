"""The model service a student configures in ``cod-agent setup``.

COD-Agent talks to any OpenAI-compatible Chat Completions service.  The course
does not preset a provider or run a gateway, and no URL, model name or key of a
real deployment is embedded in the source: the student enters the service
address, model name and key from their own provider.

A saved key belongs to the service address it was entered for
(:func:`service_id`), so changing the address never sends a stored key to a
different host.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

# The usual window of current models; a smaller model gets a clear
# "context length exceeded" hint and the student lowers it in setup.
DEFAULT_CONTEXT_WINDOW = 262_144
# The tutor's instructions and tool descriptions take about 20K tokens and each
# call reserves up to 8K for the answer: a 24K window refuses every question,
# 32K leaves room for a short exchange (one or two file reads per turn).
MIN_CONTEXT_WINDOW = 32_768
MAX_CONTEXT_WINDOW = 2_000_000

_TOKEN_COUNT = re.compile(r"(\d+(?:\.\d+)?)\s*([km]?)", re.IGNORECASE)


def valid_base_url(url: str) -> bool:
    """Accept http(s) URLs without credentials, query or fragment."""
    try:
        parts = urlsplit(url)
        parts.port  # noqa: B018 - raises ValueError for an invalid port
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


def service_id(base_url: str) -> str:
    """The key slot of a service: its host name, plus the port when one is given."""
    parts = urlsplit(base_url.strip())
    host = (parts.hostname or "").lower()
    if not host:
        raise ValueError("服务地址缺少主机名")
    if ":" in host:  # an IPv6 literal keeps its brackets
        host = f"[{host}]"
    return f"{host}:{parts.port}" if parts.port else host


def parse_token_count(text: str) -> int | None:
    """Read a context window such as ``262144``, ``131,072``, ``128k`` or ``1M``.

    ``k`` and ``M`` mean thousand and million: never more than a provider that
    writes "128K" for 131072 tokens allows.
    """
    cleaned = text.strip().replace(",", "").replace("_", "").replace(" ", "")
    match = _TOKEN_COUNT.fullmatch(cleaned)
    if match is None:
        return None
    number, unit = float(match.group(1)), match.group(2).lower()
    if unit == "" and "." in match.group(1):
        return None
    scale = {"": 1, "k": 1_000, "m": 1_000_000}[unit]
    return int(number * scale)
