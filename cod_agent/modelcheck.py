"""Live model connectivity check shared by ``cod-agent setup`` and ``cod-agent doctor``."""

from __future__ import annotations

import time
from dataclasses import dataclass

from cod_agent.settings import ModelSettings


@dataclass(frozen=True)
class ModelCheck:
    ok: bool
    message: str
    category: str | None = None
    seconds: float | None = None


def _hint(exc: BaseException) -> tuple[str | None, str]:
    try:
        from agent_libos.llm.failure_hints import classify_llm_failure
    except ImportError:  # pragma: no cover - staged upgrade
        return None, f"请求失败：{type(exc).__name__}"
    status = getattr(exc, "status_code", None)
    hint = classify_llm_failure(exc, status_code=status if isinstance(status, int) else None)
    return hint.category, hint.zh


def check_model(model: ModelSettings, api_key: str | None, *, timeout: float = 30.0) -> ModelCheck:
    """Send one tiny chat request.  The key is used in-process only and never printed."""
    if not api_key:
        return ModelCheck(False, "还没有保存 API Key：运行 cod-agent setup 配置。", "missing_key")
    try:
        import httpx
        from openai import OpenAI
    except ImportError as exc:  # pragma: no cover - dependency is required by agent-libos
        return ModelCheck(False, f"缺少依赖：{exc.name}", "unknown")
    started = time.monotonic()
    try:
        with httpx.Client(timeout=timeout, trust_env=True) as http:
            client = OpenAI(base_url=model.base_url, api_key=api_key, timeout=timeout, max_retries=0,
                            http_client=http)
            response = client.chat.completions.create(
                model=model.model,
                messages=[{"role": "user", "content": "Reply with the single word OK."}],
                max_tokens=16,
                # No temperature: some current models accept only their fixed
                # value, and the tutor's own calls drop it if a provider objects.
            )
    except Exception as exc:  # noqa: BLE001 - every failure is classified for the student
        category, message = _hint(exc)
        return ModelCheck(False, message, category, time.monotonic() - started)
    elapsed = time.monotonic() - started
    served = getattr(response, "model", None) or model.model
    return ModelCheck(True, f"模型连接正常：{served}（{elapsed:.1f} 秒）", None, elapsed)
