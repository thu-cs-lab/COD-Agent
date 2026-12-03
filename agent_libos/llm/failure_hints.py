"""Bilingual guidance for failed LLM calls.

:func:`classify_llm_failure` and :func:`failure_hint_for_call_record` choose
one category from a closed set using Host-controlled facts: the public failure
code the client attached, exception class names, an HTTP status code and
provider ``code``/``type`` identifiers. Free text (an exception message or the
``message`` argument) is only scanned in-process for keywords. The ``zh`` and
``en`` strings of a hint are fixed Host text; provider-authored text never
reaches them.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal, get_args

from agent_libos.llm.client import (
    LLM_CONTEXT_LENGTH_EXCEEDED_CODE,
    LLM_CREDENTIALS_MISSING_CODE,
    LLM_CUSTOM_BASE_URL_DISABLED_CODE,
    LLM_ERROR_CODE,
    LLM_FAILURE_CODES,
    LLM_MODEL_NOT_CONFIGURED_CODE,
    LLM_QUOTA_EXHAUSTED_CODE,
    LLM_SOCKS_PROXY_UNSUPPORTED_CODE,
    llm_failure_code,
    provider_failure_code,
    provider_text_failure_code,
)

LLMFailureCategory = Literal[
    "missing_key",
    "auth",
    "quota",
    "rate_limit",
    "model_not_found",
    "bad_request",
    "context_length",
    "network",
    "timeout",
    "proxy_socks",
    "custom_base_url_optin",
    "server_error",
    "unknown",
]
LLM_FAILURE_CATEGORIES: tuple[str, ...] = get_args(LLMFailureCategory)


@dataclass(frozen=True, slots=True)
class LLMFailureHint:
    """A failure category with fixed bilingual guidance for the person at the terminal.

    ``retryable`` says whether repeating the same request may succeed without
    the user changing anything (rate limits, network trouble, timeouts and
    provider-side errors). ``zh`` and ``en`` never contain provider text.
    """

    category: LLMFailureCategory
    retryable: bool
    zh: str
    en: str

    def text(self, language: str | None = "zh") -> str:
        """The guidance in ``language`` (``en``; anything else selects ``zh``)."""

        return self.en if language == "en" else self.zh


_GUIDANCE: Mapping[LLMFailureCategory, tuple[bool, str, str]] = {
    "missing_key": (
        False,
        "没有找到模型服务的 API Key。请先为所选模型配置 API Key，然后重试。",
        "No API key is configured for the model provider. Configure the API key "
        "for the selected model, then retry.",
    ),
    "auth": (
        False,
        "模型服务拒绝了 API Key（无效、已过期或没有权限）。请检查 API Key 是否正确、"
        "是否属于当前所选的服务商。",
        "The model provider rejected the API key (invalid, expired or not permitted). "
        "Check that the key is correct and belongs to the selected provider.",
    ),
    "quota": (
        False,
        "模型服务账户的余额或额度已用完，或达到了用量上限。请到服务商控制台充值、调整用量上限或等待额度重置，"
        "也可以换用其他 API Key；直接重试不会解决这个问题。",
        "The model provider account is out of balance or quota, or has reached a usage limit. In the provider "
        "console, top up, raise the usage limit or wait for the quota to reset, or use another API key; retrying "
        "alone will not help.",
    ),
    "rate_limit": (
        True,
        "请求过于频繁，模型服务暂时限流。请稍等片刻再重试。",
        "The model provider is rate limiting requests. Wait a moment, then retry.",
    ),
    "model_not_found": (
        False,
        "模型服务找不到所选模型（模型名称可能有误或未配置，或该账户无权使用）。"
        "请检查模型名称和服务地址。",
        "The model provider cannot find the selected model (the name may be wrong "
        "or unset, or the account lacks access). Check the model name and endpoint.",
    ),
    "bad_request": (
        False,
        "模型服务拒绝了这次请求的格式或参数。请检查模型配置是否与该服务商兼容；"
        "如果反复出现，请换一个模型。",
        "The model provider rejected the request format or parameters. Check that "
        "the model configuration suits this provider; switch models if it keeps happening.",
    ),
    "context_length": (
        False,
        "对话内容超过了模型的上下文长度上限。请开始新的会话，或缩小问题范围"
        "（例如只附上相关文件）。如果模型配置的上下文窗口大于模型实际支持的长度，"
        "也会出现这个错误，请按服务商文档改小。",
        "The conversation exceeds the model's context length. Start a new session "
        "or narrow the request (for example attach only the relevant files). A "
        "configured context window larger than the model supports causes this too; "
        "lower it to the provider's documented value.",
    ),
    "network": (
        True,
        "无法连接到模型服务。请检查网络、代理设置和服务地址，然后重试。",
        "Cannot reach the model provider. Check the network, proxy settings and "
        "endpoint, then retry.",
    ),
    "timeout": (
        True,
        "模型服务响应超时，可能是网络较慢或服务繁忙。请稍后重试。",
        "The model provider did not answer in time; the network may be slow or the "
        "service busy. Retry shortly.",
    ),
    "proxy_socks": (
        False,
        "检测到 SOCKS 代理，但当前环境不支持 SOCKS（缺少 socksio 组件）。请改用 "
        "HTTP(S) 代理，或取消 ALL_PROXY / HTTPS_PROXY 中的 SOCKS 设置。",
        "A SOCKS proxy is configured but SOCKS support (the socksio package) is not "
        "installed. Use an HTTP(S) proxy or remove the SOCKS setting from "
        "ALL_PROXY / HTTPS_PROXY.",
    ),
    "custom_base_url_optin": (
        False,
        "模型服务地址不是官方地址，需要先明确允许自定义服务地址"
        "（allow_custom_base_url）。请在模型配置中开启后重试。",
        "The model endpoint is a custom (non-official) URL that must be allowed "
        "explicitly (allow_custom_base_url). Enable it in the model configuration, "
        "then retry.",
    ),
    "server_error": (
        True,
        "模型服务内部出错或暂时不可用。请稍后重试；如果反复出现，请换一个模型。",
        "The model provider failed internally or is temporarily unavailable. Retry "
        "later; switch models if it keeps happening.",
    ),
    "unknown": (
        False,
        "模型请求失败，原因未能识别。请稍后重试；如果反复出现，请检查模型配置。",
        "The model request failed for an unrecognized reason. Retry later; check the "
        "model configuration if it keeps happening.",
    ),
}

_CODE_CATEGORIES: Mapping[str, LLMFailureCategory] = {
    LLM_QUOTA_EXHAUSTED_CODE: "quota",
    LLM_CONTEXT_LENGTH_EXCEEDED_CODE: "context_length",
    LLM_CREDENTIALS_MISSING_CODE: "missing_key",
    LLM_MODEL_NOT_CONFIGURED_CODE: "model_not_found",
    LLM_CUSTOM_BASE_URL_DISABLED_CODE: "custom_base_url_optin",
    LLM_SOCKS_PROXY_UNSUPPORTED_CODE: "proxy_socks",
}

# Exception class names (matched along the MRO, so subclasses inherit the
# category) from the OpenAI SDK, httpx and the standard library. Durable call
# records keep only the class name, which is why names rather than classes.
_ERROR_TYPE_CATEGORIES: Mapping[str, LLMFailureCategory] = {
    "AuthenticationError": "auth",
    "PermissionDeniedError": "auth",
    "NotFoundError": "model_not_found",
    "RateLimitError": "rate_limit",
    "BadRequestError": "bad_request",
    "UnprocessableEntityError": "bad_request",
    "ConflictError": "server_error",
    "InternalServerError": "server_error",
    "APITimeoutError": "timeout",
    "_LogicalCallTimeoutError": "timeout",
    "TimeoutError": "timeout",
    "TimeoutException": "timeout",
    "ConnectTimeout": "timeout",
    "ReadTimeout": "timeout",
    "WriteTimeout": "timeout",
    "PoolTimeout": "timeout",
    "APIConnectionError": "network",
    "ConnectError": "network",
    "ProxyError": "network",
    "NetworkError": "network",
    "TransportError": "network",
    "RemoteProtocolError": "network",
    "ConnectionError": "network",
    "SSLError": "network",
    "SSLCertVerificationError": "network",
    "gaierror": "network",
    "herror": "network",
}
_TRANSIENT_ERROR_TYPES = frozenset({"LLMTransientError"})

_MESSAGE_SCAN_CHARS = 8_192
_CHAIN_MAX_DEPTH = 8
_SOCKS_MARKERS = ("socksio", "socks proxy", "socks5", "socks4")
_CUSTOM_BASE_URL_MARKERS = ("allow_custom_base_url", "allow_custom_llm_base_url")
_KEY_MARKERS = ("api key", "api_key", "apikey")
_MISSING_MARKERS = ("not configured", "must be set", "not set", "missing", "未配置", "没有配置")
_AUTH_MARKERS = (
    "invalid api key",
    "incorrect api key",
    "invalid_api_key",
    "unauthorized",
    "authentication",
    "api key is invalid",
    "鉴权失败",
    "认证失败",
)
_MODEL_MISSING_MARKERS = (
    "model_not_found",
    "does not exist",
    "no such model",
    "model not found",
    "unknown model",
    "模型不存在",
)
_RATE_LIMIT_MARKERS = ("rate limit", "rate_limit", "too many requests", "请求过于频繁", "限流")
_TIMEOUT_MARKERS = ("timed out", "timeout", "超时")
_NETWORK_MARKERS = (
    "connection error",
    "connection refused",
    "connection reset",
    "failed to connect",
    "name resolution",
    "getaddrinfo",
    "nodename nor servname",
    "certificate verify failed",
    "network is unreachable",
    "proxy",
)
_SERVER_MARKERS = (
    "internal server error",
    "service unavailable",
    "bad gateway",
    "gateway timeout",
    "overloaded",
    "server error",
)
# Ordered keyword rules; earlier entries win. Setup problems come before the
# provider quota/context scan, transport symptoms after account problems.
_SETUP_MARKER_RULES: tuple[tuple[LLMFailureCategory, tuple[str, ...]], ...] = (
    ("proxy_socks", _SOCKS_MARKERS),
    ("custom_base_url_optin", _CUSTOM_BASE_URL_MARKERS),
)
_TRANSPORT_MARKER_RULES: tuple[tuple[LLMFailureCategory, tuple[str, ...]], ...] = (
    ("rate_limit", _RATE_LIMIT_MARKERS),
    ("timeout", _TIMEOUT_MARKERS),
    ("network", _NETWORK_MARKERS),
    ("server_error", _SERVER_MARKERS),
)


def classify_llm_failure(
    error: BaseException | None = None,
    *,
    status_code: int | None = None,
    error_type: str | None = None,
    message: str | None = None,
    code: str | None = None,
    transient: bool | None = None,
) -> LLMFailureHint:
    """Classify one LLM failure into an :class:`LLMFailureHint`.

    ``error`` may be a Host ``LLMError`` (its ``__cause__``/``__context__``
    chain is followed), a raw OpenAI SDK, httpx or standard-library exception.
    The keyword facts help when only a record survives: ``code`` is a public
    failure code such as ``llm_quota_exhausted``, ``error_type`` an exception
    class name, ``status_code`` an HTTP status, ``message`` free text that is
    scanned for keywords only, and ``transient`` whether the Host marked the
    failure retryable (it decides ``retryable`` for the ``unknown`` category).
    """

    chain = _exception_chain(error)
    selected_transient = (
        bool(transient)
        or error_type in _TRANSIENT_ERROR_TYPES
        or any(_type_names(item) & _TRANSIENT_ERROR_TYPES for item in chain)
    )
    category: LLMFailureCategory = (
        _category_for_code(code)
        or _category_for_chain(chain)
        or _category_for_error_type(error_type)
        or _category_for_status(status_code)
        or _category_for_texts([message, *(_exception_text(item) for item in chain)])
        or "unknown"
    )
    return _hint(category, transient=selected_transient)


def failure_hint_for_call_record(record: Any) -> LLMFailureHint | None:
    """Classify a durable LLM call record; None when the call did not fail.

    Uses the record's public failure code and error class names, plus the
    provider trace status code when full I/O persistence kept the trace. The
    content-free record shape (``llm.persist_full_io=false``) is supported.
    """

    status = getattr(record, "status", None)
    observability = getattr(record, "observability", None)
    failure = observability.get("failure") if isinstance(observability, Mapping) else None
    error_text = getattr(record, "error", None)
    if status != "error" and not isinstance(failure, Mapping) and not error_text:
        return None
    public = failure.get("public_error") if isinstance(failure, Mapping) else None
    internal = failure.get("internal_error") if isinstance(failure, Mapping) else None
    public = public if isinstance(public, Mapping) else {}
    internal = internal if isinstance(internal, Mapping) else {}
    trace_type, trace_status = _trace_error_facts(getattr(record, "reasoning", None))
    selected_code = _string(public.get("code")) or _leading_code(error_text)
    public_type = _string(public.get("error_type"))
    selected_type = _string(internal.get("error_type")) or trace_type
    hint = classify_llm_failure(
        status_code=trace_status,
        error_type=selected_type,
        code=selected_code,
        transient=public_type in _TRANSIENT_ERROR_TYPES,
        # Without a failure envelope the record error is Host-authored domain
        # text (or a content-free envelope); a keyword scan stays in-process.
        message=error_text if not public and isinstance(error_text, str) else None,
    )
    return hint


def failure_hint_for_public_error(public_error: object) -> LLMFailureHint | None:
    """Classify a public error envelope (``code``/``error_type``) without a record."""

    if not isinstance(public_error, Mapping):
        return None
    code = _string(public_error.get("code")) or _leading_code(public_error.get("message"))
    if code is None:
        return None
    return classify_llm_failure(
        code=code,
        transient=_string(public_error.get("error_type")) in _TRANSIENT_ERROR_TYPES,
    )


def _hint(category: LLMFailureCategory, *, transient: bool) -> LLMFailureHint:
    retryable, zh, en = _GUIDANCE[category]
    if category == "unknown":
        retryable = transient
    return LLMFailureHint(category=category, retryable=retryable, zh=zh, en=en)


def _category_for_code(code: object) -> LLMFailureCategory | None:
    if not isinstance(code, str) or code not in LLM_FAILURE_CODES or code == LLM_ERROR_CODE:
        return None
    return _CODE_CATEGORIES.get(code)


def _category_for_chain(chain: list[BaseException]) -> LLMFailureCategory | None:
    # A Host code anywhere in the chain is authoritative.
    for item in chain:
        category = _category_for_code(llm_failure_code(item))
        if category is not None:
            return category
    for item in chain:
        category = (
            _category_for_code(_safe_provider_failure_code(item))
            or _category_for_socks_import(item)
            or _category_for_type_names(_type_mro_names(item))
            or _category_for_status(_status_code(item))
        )
        if category is not None:
            return category
    return None


def _category_for_error_type(error_type: object) -> LLMFailureCategory | None:
    if not isinstance(error_type, str):
        return None
    return _ERROR_TYPE_CATEGORIES.get(error_type.strip())


def _category_for_type_names(names: list[str]) -> LLMFailureCategory | None:
    for name in names:
        category = _ERROR_TYPE_CATEGORIES.get(name)
        if category is not None:
            return category
    return None


def _category_for_status(status_code: object) -> LLMFailureCategory | None:
    if isinstance(status_code, bool) or not isinstance(status_code, int):
        return None
    if status_code in {401, 403}:
        return "auth"
    if status_code == 402:
        return "quota"
    if status_code == 404:
        return "model_not_found"
    if status_code == 407:
        return "network"
    if status_code == 408:
        return "timeout"
    if status_code == 413:
        return "context_length"
    if status_code == 429:
        return "rate_limit"
    if status_code == 409 or 500 <= status_code <= 599:
        return "server_error"
    if 400 <= status_code <= 499:
        return "bad_request"
    return None


def _category_for_socks_import(error: BaseException) -> LLMFailureCategory | None:
    if isinstance(error, ImportError) and "socksio" in _exception_text(error).lower():
        return "proxy_socks"
    return None


def _category_for_texts(texts: list[object]) -> LLMFailureCategory | None:
    for text in texts:
        if not isinstance(text, str) or not text.strip():
            continue
        category = _category_for_text(text[:_MESSAGE_SCAN_CHARS])
        if category is not None:
            return category
    return None


def _category_for_text(text: str) -> LLMFailureCategory | None:
    lowered = text.lower()
    return (
        _category_for_code(_leading_code(text))
        or _first_marker_category(lowered, _SETUP_MARKER_RULES)
        or _category_for_code(provider_text_failure_code(text))
        or _category_for_account_text(lowered)
        or _first_marker_category(lowered, _TRANSPORT_MARKER_RULES)
    )


def _category_for_account_text(lowered: str) -> LLMFailureCategory | None:
    if _has_marker(lowered, _KEY_MARKERS) and _has_marker(lowered, _MISSING_MARKERS):
        return "missing_key"
    if _has_marker(lowered, _AUTH_MARKERS):
        return "auth"
    if "model" in lowered and ("not configured" in lowered or _has_marker(lowered, _MODEL_MISSING_MARKERS)):
        return "model_not_found"
    return None


def _first_marker_category(
    lowered: str,
    rules: tuple[tuple[LLMFailureCategory, tuple[str, ...]], ...],
) -> LLMFailureCategory | None:
    for category, markers in rules:
        if _has_marker(lowered, markers):
            return category
    return None


def _has_marker(lowered: str, markers: tuple[str, ...]) -> bool:
    return any(marker in lowered for marker in markers)


def _exception_chain(error: BaseException | None) -> list[BaseException]:
    chain: list[BaseException] = []
    seen: set[int] = set()
    current: BaseException | None = error
    while isinstance(current, BaseException) and id(current) not in seen and len(chain) < _CHAIN_MAX_DEPTH:
        chain.append(current)
        seen.add(id(current))
        cause = current.__cause__
        current = cause if cause is not None else (
            None if current.__suppress_context__ else current.__context__
        )
    return chain


def _type_mro_names(error: BaseException) -> list[str]:
    return [cls.__name__ for cls in type(error).__mro__]


def _type_names(error: BaseException) -> frozenset[str]:
    return frozenset(_type_mro_names(error))


def _status_code(error: BaseException) -> int | None:
    for value in (getattr(error, "status_code", None), getattr(getattr(error, "response", None), "status_code", None)):
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


def _safe_provider_failure_code(error: BaseException) -> str | None:
    try:
        return provider_failure_code(error)
    except Exception:
        return None


def _exception_text(error: BaseException) -> str:
    try:
        return str(error)[:_MESSAGE_SCAN_CHARS]
    except Exception:
        return ""


def _leading_code(text: object) -> str | None:
    """Public envelope messages start with ``<code>: <ErrorType> (correlation_id=...)``."""

    if not isinstance(text, str):
        return None
    head, separator, _rest = text.partition(":")
    head = head.strip()
    return head if separator and head in LLM_FAILURE_CODES else None


def _trace_error_facts(trace: object) -> tuple[str | None, int | None]:
    """Error class name and HTTP status of the last failed provider attempt."""

    if not isinstance(trace, Mapping):
        return None, None
    attempts = trace.get("attempts")
    if not isinstance(attempts, list):
        return None, None
    for attempt in reversed(attempts):
        if not isinstance(attempt, Mapping) or attempt.get("status") != "error":
            continue
        details = attempt.get("error")
        if not isinstance(details, Mapping):
            continue
        status_code = details.get("status_code")
        return (
            _string(details.get("error_type")),
            status_code if isinstance(status_code, int) and not isinstance(status_code, bool) else None,
        )
    return None, None


def _string(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


__all__ = [
    "LLM_FAILURE_CATEGORIES",
    "LLMFailureCategory",
    "LLMFailureHint",
    "classify_llm_failure",
    "failure_hint_for_call_record",
    "failure_hint_for_public_error",
]
