from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import openai
import pytest

import agent_libos.llm.client as llm_client_module
from agent_libos import Runtime
from agent_libos.config import DEFAULT_CONFIG, LLMProfile
from agent_libos.llm.client import (
    LLM_CONTEXT_LENGTH_EXCEEDED_CODE,
    LLM_QUOTA_EXHAUSTED_CODE,
    LLM_SOCKS_PROXY_UNSUPPORTED_CODE,
    SOCKS_PROXY_UNSUPPORTED_MESSAGE,
    LLMClient,
    LLMError,
    LLMTransientError,
    llm_failure_code,
    provider_failure_code,
    provider_text_failure_code,
    socks_proxy_without_socksio,
)
from agent_libos.llm.failure_hints import classify_llm_failure
from agent_libos.llm.usage import canonicalize_llm_usage
from agent_libos.llm.user_profiles import (
    UserLLMProfileStore,
    serialize_user_llm_profile,
    summarize_llm_profile,
    validate_user_llm_profile_payload,
)
from agent_libos.models.exceptions import ValidationError
from agent_libos.utils.public_errors import public_error_envelope

_PROVIDER_SECRET = "PROVIDER-QUOTA-TEXT-91c2"
_REQUEST = httpx.Request("POST", "https://provider.example.invalid/v1/chat/completions")
_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "process_exit",
            "description": "Exit.",
            "parameters": {"type": "object", "properties": {}},
        },
    }
]


def _status_error(cls: type[openai.APIStatusError], status: int, body: dict[str, Any]) -> openai.APIStatusError:
    response = httpx.Response(status, request=_REQUEST, headers={"retry-after": "0"}, json={"error": body})
    return cls(f"{_PROVIDER_SECRET} {body.get('message', '')}", response=response, body=body)


def _completion(content: str = "ok") -> Any:
    return SimpleNamespace(
        id="chat_ok",
        model="gpt-test",
        choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content=content, tool_calls=[]))],
    )


def _tool_completion(finish_reason: str) -> Any:
    call = SimpleNamespace(id="call_1", function=SimpleNamespace(name="process_exit", arguments='{"payload":{}}'))
    return SimpleNamespace(
        id="chat_tool",
        model="compat-model",
        choices=[SimpleNamespace(finish_reason=finish_reason, message=SimpleNamespace(content="", tool_calls=[call]))],
    )


class _Completions:
    def __init__(self, outcomes: list[Any]) -> None:
        self.outcomes = list(outcomes)
        self.payloads: list[dict[str, Any]] = []

    async def create(self, **payload: Any) -> Any:
        self.payloads.append(payload)
        selected = self.outcomes.pop(0)
        if isinstance(selected, BaseException):
            raise selected
        return selected


class _Responses:
    def __init__(self, response: Any) -> None:
        self.response = response
        self.payloads: list[dict[str, Any]] = []

    async def create(self, **payload: Any) -> Any:
        self.payloads.append(payload)
        return self.response


def _chat_client(outcomes: list[Any], **options: Any) -> tuple[LLMClient, _Completions]:
    completions = _Completions(outcomes)
    client = LLMClient(
        model="gpt-test", api_key="key", api_mode="chat", inherit_ambient_openai_sdk_config=False, **options,
    )
    client._async_client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    return client, completions


_QUOTA_ERRORS = {
    "openai-insufficient-quota": lambda: _status_error(
        openai.RateLimitError, 429,
        {"message": "You exceeded your current quota", "type": "insufficient_quota", "code": "insufficient_quota"},
    ),
    "deepseek-402": lambda: _status_error(
        openai.APIStatusError, 402, {"message": "Insufficient Balance", "type": "unknown_error"},
    ),
    "moonshot-exceeded-quota": lambda: _status_error(
        openai.RateLimitError, 429, {"message": "quota exceeded", "type": "exceeded_current_quota_error"},
    ),
    "zhipu-1113": lambda: _status_error(openai.RateLimitError, 429, {"code": "1113", "message": "账户已欠费"}),
    "dashscope-arrearage": lambda: _status_error(
        openai.BadRequestError, 400,
        {"code": "Arrearage", "type": "Arrearage", "message": "Access denied, please make sure your account is in good standing."},
    ),
    "generic-insufficient-balance": lambda: _status_error(
        openai.PermissionDeniedError, 403, {"code": "insufficient_balance"},
    ),
    "generic-billing-limit": lambda: _status_error(
        openai.BadRequestError, 400, {"code": "billing_hard_limit_reached"},
    ),
    "message-only-balance": lambda: _status_error(
        openai.BadRequestError, 400, {"message": "Your credit balance is too low to access the API"},
    ),
}


@pytest.mark.parametrize("name", sorted(_QUOTA_ERRORS))
def test_exhausted_quota_is_terminal_and_not_retried(name: str) -> None:
    error = _QUOTA_ERRORS[name]()
    client, completions = _chat_client([error, _completion(), _completion()], max_retries=3)

    with pytest.raises(LLMError) as raised:
        asyncio.run(client.acomplete_with_metadata(messages=[{"role": "user", "content": "hi"}], json_mode=False))

    assert len(completions.payloads) == 1
    assert not isinstance(raised.value, LLMTransientError)
    assert llm_failure_code(raised.value) == LLM_QUOTA_EXHAUSTED_CODE
    assert public_error_envelope(raised.value)["code"] == LLM_QUOTA_EXHAUSTED_CODE
    assert _PROVIDER_SECRET not in str(raised.value)
    assert provider_failure_code(error) == LLM_QUOTA_EXHAUSTED_CODE


@pytest.mark.parametrize(
    "error",
    [
        _status_error(openai.RateLimitError, 429, {"code": "rate_limit_exceeded", "message": "Rate limit reached"}),
        _status_error(openai.RateLimitError, 429, {"code": "Throttling.AllocationQuota", "message": "throttled"}),
        _status_error(openai.RateLimitError, 429, {"code": "1302", "message": "并发数过高"}),
    ],
)
def test_rate_limits_stay_retryable(error: openai.APIStatusError) -> None:
    client, completions = _chat_client([error, _completion()], max_retries=1)

    result = asyncio.run(
        client.acomplete_with_metadata(messages=[{"role": "user", "content": "hi"}], json_mode=False)
    )

    assert result.content == "ok"
    assert len(completions.payloads) == 2
    assert provider_failure_code(error) == "llm_error"


def test_quota_error_skips_the_compatibility_retry() -> None:
    # The message names a parameter the compatibility path would normally drop.
    error = _status_error(
        openai.BadRequestError, 400, {"code": "Arrearage", "message": "unknown parameter temperature"},
    )
    client, completions = _chat_client([error, _completion()], max_retries=0)

    with pytest.raises(LLMError) as raised:
        asyncio.run(client.acomplete_with_metadata(messages=[{"role": "user", "content": "hi"}], json_mode=False))

    assert len(completions.payloads) == 1
    assert llm_failure_code(raised.value) == LLM_QUOTA_EXHAUSTED_CODE


# Provider replies as they arrive on the wire; the real SDK turns them into
# errors that carry the request URL. Bodies follow the providers' error-code
# pages (DashScope https://help.aliyun.com/zh/model-studio/error-code, Ark
# https://www.volcengine.com/docs/82379/1299023, Zhipu
# https://docs.bigmodel.cn/cn/faq/api-code); the SiliconFlow 403 is the body
# its users report for an empty balance.
_OPENAI = "https://api.openai.com/v1"
_DASHSCOPE = "https://dashscope.aliyuncs.com/compatible-mode/v1"
_ARK = "https://ark.cn-beijing.volces.com/api/v3"
_SILICONFLOW = "https://api.siliconflow.cn/v1"
_ZHIPU = "https://open.bigmodel.cn/api/paas/v4"
_GATEWAY = "https://gateway.example.edu.cn/v1"
_CURRENT_QUOTA_TEXT = "You exceeded your current quota, please check your plan and billing details."
_ALLOCATED_QUOTA_TEXT = (
    "Allocated quota exceeded, please increase your quota limit. For details, see: "
    "https://www.alibabacloud.com/help/en/model-studio/error-code#token-limit"
)
_ARK_SET_LIMIT_TEXT = (
    "Your account [2100000000] has reached the set usage limit for the [doubao-seed-1-6] model, and the model "
    "service has been paused. To continue using this model, please visit the Model Activation page to adjust or "
    'close the "Safe Experience Mode". Request ID: 0217'
)
_ARK_OVERDUE_TEXT = "The request failed because your account has an overdue balance. Request ID: 0217"
_SILICONFLOW_BALANCE = {
    "code": 30001, "message": f"{_PROVIDER_SECRET} Sorry, your account balance is insufficient", "data": None,
}
_CHAT_OK = {
    "id": "chat_ok", "object": "chat.completion", "created": 0, "model": "m",
    "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "ok"}}],
}


def _reply(code: str | None, message: str, error_type: str | None = None) -> dict[str, Any]:
    return {"error": {"code": code, "type": error_type, "param": None, "message": f"{_PROVIDER_SECRET} {message}"}}


_EXHAUSTED_REPLIES = {
    "openai-insufficient-quota": (
        _OPENAI, 429, _reply("insufficient_quota", _CURRENT_QUOTA_TEXT, "insufficient_quota"),
    ),
    "dashscope-free-allocation-used": (
        _DASHSCOPE, 429, _reply("insufficient_quota", "Free allocated quota exceeded.", "insufficient_quota"),
    ),
    "dashscope-budget-exhausted": (
        _DASHSCOPE, 429,
        _reply("BudgetLimitExceeded", "The budget configured in Budget Management has been exhausted."),
    ),
    "dashscope-bill-overdue": (_DASHSCOPE, 429, _reply("PrepaidBillOverdue", "The prepaid bill is overdue.")),
    "ark-spend-cap": (_ARK, 429, _reply("SetLimitExceeded", _ARK_SET_LIMIT_TEXT, "TooManyRequests")),
    "ark-free-trial-used": (
        _ARK, 429,
        _reply(
            "QuotaExceeded",
            "Your account [2100000000] has exhausted its free trial quota for the [doubao-seed-1-6] model. "
            "Request ID: 0217",
            "TooManyRequests",
        ),
    ),
    "ark-plan-window-used": (
        _ARK, 429,
        _reply(
            "QuotaExceeded",
            "You have exceeded the 5-hour/weekly/monthly usage quota. It will reset at 2026-12-03 18:00:00.",
            "TooManyRequests",
        ),
    ),
    "ark-account-overdue": (_ARK, 403, _reply("AccountOverdueError", _ARK_OVERDUE_TEXT, "Forbidden")),
    "ark-service-overdue": (
        _ARK, 403,
        _reply(
            "OperationDenied.ServiceOverdue",
            "Operation is denied because your account balance is overdue, please go to the Volc Trading Center "
            "to recharge in order to continue using the service.",
            "Forbidden",
        ),
    ),
    "siliconflow-balance": (_SILICONFLOW, 403, _SILICONFLOW_BALANCE),
    "zhipu-weekly-cap": (_ZHIPU, 429, _reply("1310", "您已达到每周/每月使用上限，您的限额将在 2026-12-07 00:00:00 重置")),
    "gateway-siliconflow-balance": (_GATEWAY, 403, _SILICONFLOW_BALANCE),
    "gateway-ark-spend-cap": (_GATEWAY, 429, _reply("SetLimitExceeded", _ARK_SET_LIMIT_TEXT, "TooManyRequests")),
    "gateway-ark-account-overdue": (_GATEWAY, 403, _reply("AccountOverdueError", _ARK_OVERDUE_TEXT, "Forbidden")),
}
_THROTTLE_REPLIES = {
    "dashscope-token-rate": (_DASHSCOPE, 429, _reply("insufficient_quota", _CURRENT_QUOTA_TEXT, "insufficient_quota")),
    "dashscope-intl-token-rate": (
        "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", 429,
        _reply("insufficient_quota", _ALLOCATED_QUOTA_TEXT, "insufficient_quota"),
    ),
    "gateway-dashscope-token-rate": (
        _GATEWAY, 429, _reply("insufficient_quota", _ALLOCATED_QUOTA_TEXT, "insufficient_quota"),
    ),
    "gateway-dashscope-native-code": (_GATEWAY, 429, _reply("Throttling.AllocationQuota", _CURRENT_QUOTA_TEXT)),
    "ark-queue-limit": (
        _ARK, 429, _reply("QuotaExceeded", "The request has exceeded the quota. Request ID: 0217", "TooManyRequests"),
    ),
    "ark-token-rate": (
        _ARK, 429,
        _reply(
            "ModelAccountTpmRateLimitExceeded",
            "TPM (Tokens Per Minute) limit of the model is exceeded. Request ID: 0217",
            "TooManyRequests",
        ),
    ),
    "siliconflow-rate-limit": (
        _SILICONFLOW, 429,
        {
            "message": f"{_PROVIDER_SECRET} Request was rejected due to rate limiting. If you want more, "
            "please contact contact@siliconflow.cn",
            "data": None,
        },
    ),
}


def _wire_client(
    monkeypatch: pytest.MonkeyPatch, base_url: str, replies: list[tuple[int, dict[str, Any]]],
) -> tuple[LLMClient, list[httpx.Request]]:
    """A client whose real OpenAI SDK gets ``replies`` from ``base_url``."""
    sent: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        status, body = replies.pop(0)
        return httpx.Response(status, json=body)

    sdk = openai.AsyncOpenAI
    monkeypatch.setattr(
        openai, "AsyncOpenAI",
        lambda **kwargs: sdk(**kwargs, http_client=httpx.AsyncClient(transport=httpx.MockTransport(answer))),
    )
    monkeypatch.setattr(llm_client_module, "_openai_retry_delay", lambda _exc, _retry_index: 0.0)
    client = LLMClient(
        base_url=base_url, model="m", api_key="key", api_mode="chat", max_retries=2,
        allow_custom_base_url=True, inherit_ambient_openai_sdk_config=False,
    )
    return client, sent


@pytest.mark.parametrize("name", sorted(_EXHAUSTED_REPLIES))
def test_provider_exhausted_quota_replies_are_terminal(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    base_url, status, body = _EXHAUSTED_REPLIES[name]
    client, sent = _wire_client(monkeypatch, base_url, [(status, body), (200, _CHAT_OK)])

    with pytest.raises(LLMError) as raised:
        asyncio.run(client.acomplete_with_metadata(messages=[{"role": "user", "content": "hi"}], json_mode=False))

    assert len(sent) == 1
    assert not isinstance(raised.value, LLMTransientError)
    assert llm_failure_code(raised.value) == LLM_QUOTA_EXHAUSTED_CODE
    assert _PROVIDER_SECRET not in str(raised.value)
    hint = classify_llm_failure(raised.value)
    assert hint.category == "quota" and hint.retryable is False


@pytest.mark.parametrize("name", sorted(_THROTTLE_REPLIES))
def test_provider_throttle_replies_are_retried(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    base_url, status, body = _THROTTLE_REPLIES[name]
    client, sent = _wire_client(monkeypatch, base_url, [(status, body), (200, _CHAT_OK)])

    result = asyncio.run(
        client.acomplete_with_metadata(messages=[{"role": "user", "content": "hi"}], json_mode=False)
    )

    assert result.content == "ok"
    assert len(sent) == 2


def test_persistent_dashscope_token_rate_throttle_fails_as_a_retryable_rate_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_url, status, body = _THROTTLE_REPLIES["dashscope-token-rate"]
    client, sent = _wire_client(monkeypatch, base_url, [(status, body)] * 3)

    with pytest.raises(LLMTransientError) as raised:
        asyncio.run(client.acomplete_with_metadata(messages=[{"role": "user", "content": "hi"}], json_mode=False))

    assert len(sent) == 3
    assert llm_failure_code(raised.value) == "llm_error"
    assert _PROVIDER_SECRET not in str(raised.value)
    hint = classify_llm_failure(raised.value)
    assert hint.category == "rate_limit" and hint.retryable is True


def test_context_length_error_keeps_a_public_code() -> None:
    error = _status_error(openai.BadRequestError, 400, {"code": "context_length_exceeded"})
    client, completions = _chat_client([error], max_retries=2)

    with pytest.raises(LLMError) as raised:
        asyncio.run(client.acomplete_with_metadata(messages=[{"role": "user", "content": "hi"}], json_mode=False))

    assert len(completions.payloads) == 1
    assert llm_failure_code(raised.value) == LLM_CONTEXT_LENGTH_EXCEEDED_CODE


def test_provider_text_codes_scan_keywords_only() -> None:
    assert provider_text_failure_code("您的账户余额不足") == LLM_QUOTA_EXHAUSTED_CODE
    assert provider_text_failure_code("maximum context length is 8192") == LLM_CONTEXT_LENGTH_EXCEEDED_CODE
    assert provider_text_failure_code("Rate limit reached") is None
    assert provider_text_failure_code(None) is None


def _socks_sdk(**_kwargs: Any) -> Any:
    raise ImportError(
        "Using SOCKS proxy, but the 'socksio' package is not installed. "
        "Make sure to install httpx using `pip install httpx[socks]`."
    )


def test_socks_proxy_without_socksio_names_the_cause(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(openai, "AsyncOpenAI", _socks_sdk)
    monkeypatch.setattr(openai, "OpenAI", _socks_sdk)
    client = LLMClient(model="gpt-test", api_key="key", api_mode="chat", inherit_ambient_openai_sdk_config=False)

    with pytest.raises(LLMError) as raised:
        asyncio.run(client.acomplete_with_metadata(messages=[{"role": "user", "content": "hi"}], json_mode=False))

    assert str(raised.value) == SOCKS_PROXY_UNSUPPORTED_MESSAGE
    assert "SOCKS proxy configured but the socksio package is not installed" in str(raised.value)
    assert llm_failure_code(raised.value) == LLM_SOCKS_PROXY_UNSUPPORTED_CODE
    assert isinstance(raised.value.__cause__, ImportError)


def test_other_sdk_import_errors_are_not_relabelled(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken_sdk(**_kwargs: Any) -> Any:
        raise ImportError("cannot import name 'thing'")

    monkeypatch.setattr(openai, "AsyncOpenAI", broken_sdk)
    client = LLMClient(model="gpt-test", api_key="key", api_mode="chat", inherit_ambient_openai_sdk_config=False)

    with pytest.raises(ImportError, match="cannot import name"):
        asyncio.run(client.acomplete_with_metadata(messages=[{"role": "user", "content": "hi"}], json_mode=False))


@pytest.mark.parametrize(
    ("environ", "expected"),
    [
        ({"ALL_PROXY": "socks5://127.0.0.1:1080"}, "all"),
        ({"https_proxy": "socks5h://proxy.invalid:1080"}, "https"),
        ({"HTTP_PROXY": "SOCKS4://proxy.invalid:1080"}, "http"),
        ({"HTTPS_PROXY": "http://proxy.invalid:8080"}, None),
        ({"ALL_PROXY": "socks5://127.0.0.1:1080", "NO_PROXY": "*"}, None),
        ({}, None),
    ],
)
def test_socks_proxy_detection_without_socksio(
    monkeypatch: pytest.MonkeyPatch,
    environ: dict[str, str],
    expected: str | None,
) -> None:
    monkeypatch.setattr(llm_client_module.importlib.util, "find_spec", lambda _name: None)

    assert socks_proxy_without_socksio(environ) == expected


def test_socks_proxy_detection_is_quiet_when_socksio_is_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(llm_client_module.importlib.util, "find_spec", lambda _name: object())

    assert socks_proxy_without_socksio({"ALL_PROXY": "socks5://127.0.0.1:1080"}) is None


def test_socks_proxy_detection_reads_the_process_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(llm_client_module.importlib.util, "find_spec", lambda _name: None)
    for name in ("NO_PROXY", "no_proxy", "HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ALL_PROXY", "socks5://user:secret@127.0.0.1:1080")

    selected = socks_proxy_without_socksio()

    assert selected == "all"
    assert "secret" not in str(selected)


def test_stop_finish_reason_with_tool_calls_needs_profile_opt_in() -> None:
    strict, _ = _chat_client([_tool_completion("stop")])
    with pytest.raises(LLMError):
        asyncio.run(strict.acomplete_action(messages=[{"role": "user", "content": "exit"}], tools=_TOOLS))

    relaxed, _ = _chat_client([_tool_completion("stop")], accept_stop_with_tool_calls=True)
    completion = asyncio.run(relaxed.acomplete_action(messages=[{"role": "user", "content": "exit"}], tools=_TOOLS))
    assert [call["name"] for call in completion.tool_calls] == ["process_exit"]


@pytest.mark.parametrize("finish_reason", ["length", "content_filter"])
def test_truncated_tool_calls_stay_rejected_with_the_opt_in(finish_reason: str) -> None:
    client, _ = _chat_client([_tool_completion(finish_reason)], accept_stop_with_tool_calls=True)

    with pytest.raises(LLMError):
        asyncio.run(client.acomplete_action(messages=[{"role": "user", "content": "exit"}], tools=_TOOLS))


def test_chat_tool_request_fields_follow_the_send_switches() -> None:
    default, default_calls = _chat_client([_tool_completion("tool_calls")])
    asyncio.run(default.acomplete_action(messages=[{"role": "user", "content": "exit"}], tools=_TOOLS))
    sent = default_calls.payloads[0]
    assert "parallel_tool_calls" in sent
    assert sent["tools"][0]["function"]["strict"] is True

    lenient, lenient_calls = _chat_client(
        [_tool_completion("tool_calls")], send_parallel_tool_calls=False, send_strict_tools=False,
    )
    asyncio.run(lenient.acomplete_action(messages=[{"role": "user", "content": "exit"}], tools=_TOOLS))
    sent = lenient_calls.payloads[0]
    assert "parallel_tool_calls" not in sent
    assert "strict" not in sent["tools"][0]
    assert "strict" not in sent["tools"][0]["function"]
    assert sent["tools"][0]["function"]["name"] == "process_exit"


def test_responses_tool_request_fields_follow_the_send_switches() -> None:
    response = SimpleNamespace(
        id="resp_1", model="gpt-test", status="completed", output_text="",
        output=[SimpleNamespace(type="function_call", id="fc_1", call_id="call_1", name="process_exit", arguments="{}")],
    )
    responses = _Responses(response)
    client = LLMClient(
        model="gpt-test", api_key="key", api_mode="responses", inherit_ambient_openai_sdk_config=False,
        send_parallel_tool_calls=False, send_strict_tools=False,
    )
    client._async_client = SimpleNamespace(responses=responses)

    asyncio.run(client.acomplete_action(messages=[{"role": "user", "content": "exit"}], tools=_TOOLS))

    sent = responses.payloads[0]
    assert "parallel_tool_calls" not in sent
    assert "strict" not in sent["tools"][0]


def test_deepseek_cache_hits_become_cached_tokens() -> None:
    usage, invalid = canonicalize_llm_usage(
        {
            "prompt_tokens": 100,
            "completion_tokens": 10,
            "total_tokens": 110,
            "prompt_cache_hit_tokens": 64,
            "prompt_cache_miss_tokens": 36,
        },
        api="chat",
    )

    assert invalid == set()
    assert usage["prompt_tokens"] == 100
    assert usage["cache_read_tokens"] == 64
    assert "cache_write_tokens" not in usage


def test_deepseek_prompt_tokens_are_derived_from_the_hit_miss_split() -> None:
    usage, invalid = canonicalize_llm_usage(
        {"completion_tokens": 5, "prompt_cache_hit_tokens": 7, "prompt_cache_miss_tokens": 3},
        api="chat",
    )

    assert invalid == set()
    assert usage["prompt_tokens"] == 10
    assert usage["cache_read_tokens"] == 7


@pytest.mark.parametrize("miss", [-1, True, "3", None])
def test_invalid_deepseek_split_does_not_invent_prompt_tokens(miss: Any) -> None:
    usage, _invalid = canonicalize_llm_usage(
        {"completion_tokens": 5, "prompt_cache_hit_tokens": 7, "prompt_cache_miss_tokens": miss},
        api="chat",
    )

    assert "prompt_tokens" not in usage


def _profile_runtime(**profiles: LLMProfile) -> Runtime:
    config = replace(DEFAULT_CONFIG, llm=replace(DEFAULT_CONFIG.llm, profiles={"default": LLMProfile(), **profiles}))
    return Runtime.open(":memory:", config=config)


def _profile_identity(profile: LLMProfile) -> str:
    runtime = _profile_runtime(probe=profile)
    try:
        return runtime.llms.profile_identity_sha256("probe")
    finally:
        runtime.close()


def test_default_compatibility_switches_keep_profile_identity() -> None:
    base = {"model": "m", "api_key_env": "COD_AGENT_TEST_LLM_KEY", "api_mode": "chat"}
    plain = _profile_identity(LLMProfile(**base))

    assert _profile_identity(
        LLMProfile(**base, accept_stop_with_tool_calls=False, send_parallel_tool_calls=True, send_strict_tools=True)
    ) == plain
    assert _profile_identity(LLMProfile(**base, accept_stop_with_tool_calls=True)) != plain
    assert _profile_identity(LLMProfile(**base, send_parallel_tool_calls=False)) != plain
    assert _profile_identity(LLMProfile(**base, send_strict_tools=False)) != plain


def test_profile_switches_reach_the_client(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COD_AGENT_TEST_LLM_KEY", "test-key")
    runtime = _profile_runtime(
        compat=LLMProfile(
            model="m", api_key_env="COD_AGENT_TEST_LLM_KEY", api_mode="chat",
            accept_stop_with_tool_calls=True, send_parallel_tool_calls=False, send_strict_tools=False,
        )
    )
    try:
        pid = runtime.process.spawn(image="base-agent:v0", goal="compat", llm_profile_id="compat")
        client = runtime.llms.client_for_process(pid)

        assert client.accept_stop_with_tool_calls is True
        assert client.send_parallel_tool_calls is False
        assert client.send_strict_tools is False
    finally:
        runtime.close()


def test_user_profile_round_trips_compatibility_switches() -> None:
    profile = validate_user_llm_profile_payload(
        "compat",
        {
            "model": "m",
            "api_key_env": "COD_AGENT_TEST_LLM_KEY",
            "accept_stop_with_tool_calls": True,
            "send_parallel_tool_calls": False,
            "send_strict_tools": False,
        },
    )

    serialized = serialize_user_llm_profile(profile)
    assert serialized["accept_stop_with_tool_calls"] is True
    assert serialized["send_parallel_tool_calls"] is False
    assert serialized["send_strict_tools"] is False
    assert validate_user_llm_profile_payload("compat", serialized) == profile

    summary = summarize_llm_profile(
        "compat", profile, source="user", editable=True, default_profile_id="default", env={},
    )
    assert summary["accept_stop_with_tool_calls"] is True
    assert summary["send_parallel_tool_calls"] is False
    assert summary["send_strict_tools"] is False


def test_user_profile_omits_default_compatibility_switches() -> None:
    profile = validate_user_llm_profile_payload("plain", {"model": "m", "api_key_env": "COD_AGENT_TEST_LLM_KEY"})

    serialized = serialize_user_llm_profile(profile)

    assert "accept_stop_with_tool_calls" not in serialized
    assert "send_parallel_tool_calls" not in serialized
    assert "send_strict_tools" not in serialized


@pytest.mark.parametrize("field_name", ["accept_stop_with_tool_calls", "send_parallel_tool_calls", "send_strict_tools"])
@pytest.mark.parametrize("value", ["yes", 1, "false"])
def test_user_profile_rejects_non_boolean_switches(field_name: str, value: Any) -> None:
    with pytest.raises(ValidationError, match=field_name):
        validate_user_llm_profile_payload(
            "bad", {"model": "m", "api_key_env": "COD_AGENT_TEST_LLM_KEY", field_name: value},
        )


def test_profile_store_keeps_switches_when_an_editor_omits_them(tmp_path: Path) -> None:
    store = UserLLMProfileStore(tmp_path / "llm-profiles.json")
    base = {"model": "m", "api_key_env": "COD_AGENT_TEST_LLM_KEY"}
    store.upsert("compat", {**base, "accept_stop_with_tool_calls": True, "send_strict_tools": False})

    edited = store.upsert("compat", {**base, "model": "m2"})

    assert edited.model == "m2"
    assert edited.accept_stop_with_tool_calls is True
    assert edited.send_strict_tools is False
    assert store.load()["compat"] == edited
