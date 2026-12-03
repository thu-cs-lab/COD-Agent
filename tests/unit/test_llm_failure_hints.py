from __future__ import annotations

from dataclasses import replace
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
    LLM_CREDENTIALS_MISSING_CODE,
    LLM_CUSTOM_BASE_URL_DISABLED_CODE,
    LLM_MODEL_NOT_CONFIGURED_CODE,
    LLM_QUOTA_EXHAUSTED_CODE,
    LLM_SOCKS_PROXY_UNSUPPORTED_CODE,
    LLMClient,
    LLMError,
    llm_failure_code,
    llm_provider_failure_error,
)
from agent_libos.llm.failure_hints import (
    LLM_FAILURE_CATEGORIES,
    LLMFailureHint,
    classify_llm_failure,
    failure_hint_for_call_record,
    failure_hint_for_public_error,
)
from agent_libos.models import ProcessStatus, ResourceBudget

_PROVIDER_SECRET = "PROVIDER-TEXT-SECRET-7f3a"
_REQUEST = httpx.Request("POST", "https://provider.example.invalid/v1/chat/completions")
_RETRYABLE = {"rate_limit", "network", "timeout", "server_error"}


def _status_error(cls: type[openai.APIStatusError], status: int, body: dict[str, Any]) -> openai.APIStatusError:
    response = httpx.Response(status, request=_REQUEST, json={"error": body})
    return cls(f"{_PROVIDER_SECRET} {body.get('message', '')}", response=response, body=body)


def _provider_error(base_url: str, status: int, payload: dict[str, Any]) -> openai.APIStatusError:
    """The SDK error for a provider reply: its request URL and body, as the SDK builds them."""
    response = httpx.Response(status, request=httpx.Request("POST", f"{base_url}/chat/completions"), json=payload)
    cls = {403: openai.PermissionDeniedError, 429: openai.RateLimitError}[status]
    return cls(f"Error code: {status} - {payload}", response=response, body=payload.get("error", payload))


def _reply(code: str | None, message: str, error_type: str | None = None) -> dict[str, Any]:
    return {"error": {"code": code, "type": error_type, "message": f"{_PROVIDER_SECRET} {message}"}}


_DASHSCOPE = "https://dashscope.aliyuncs.com/compatible-mode/v1"
_ARK = "https://ark.cn-beijing.volces.com/api/v3"
_DASHSCOPE_TOKEN_RATE = _provider_error(
    _DASHSCOPE, 429,
    _reply(
        "insufficient_quota",
        "You exceeded your current quota, please check your plan and billing details.",
        "insufficient_quota",
    ),
)
_ARK_SPEND_CAP = _provider_error(
    _ARK, 429,
    _reply(
        "SetLimitExceeded",
        "Your account [2100000000] has reached the set usage limit for the [doubao-seed-1-6] model, and the model "
        'service has been paused. To continue using this model, please visit the Model Activation page to adjust '
        'or close the "Safe Experience Mode". Request ID: 0217',
        "TooManyRequests",
    ),
)
_SILICONFLOW_BALANCE = _provider_error(
    "https://api.siliconflow.cn/v1", 403,
    {"code": 30001, "message": f"{_PROVIDER_SECRET} Sorry, your account balance is insufficient", "data": None},
)


def _assert_fixed_text(hint: LLMFailureHint) -> None:
    assert hint.zh and hint.en
    assert _PROVIDER_SECRET not in hint.zh
    assert _PROVIDER_SECRET not in hint.en


def test_categories_form_the_documented_closed_set() -> None:
    assert LLM_FAILURE_CATEGORIES == (
        "missing_key", "auth", "quota", "rate_limit", "model_not_found", "bad_request",
        "context_length", "network", "timeout", "proxy_socks", "custom_base_url_optin",
        "server_error", "unknown",
    )


@pytest.mark.parametrize(
    ("error", "category"),
    [
        (_status_error(openai.AuthenticationError, 401, {"code": "invalid_api_key"}), "auth"),
        (_status_error(openai.PermissionDeniedError, 403, {"code": "permission_denied"}), "auth"),
        (_status_error(openai.RateLimitError, 429, {"code": "insufficient_quota", "type": "insufficient_quota"}), "quota"),
        (_status_error(openai.APIStatusError, 402, {"message": "Insufficient Balance"}), "quota"),
        (_status_error(openai.RateLimitError, 429, {"type": "exceeded_current_quota_error"}), "quota"),
        (_status_error(openai.RateLimitError, 429, {"code": "1113", "message": "账户已欠费"}), "quota"),
        (_status_error(openai.BadRequestError, 400, {"code": "Arrearage", "type": "Arrearage"}), "quota"),
        (_status_error(openai.RateLimitError, 429, {"code": "rate_limit_exceeded"}), "rate_limit"),
        (_status_error(openai.RateLimitError, 429, {"code": "Throttling.AllocationQuota"}), "rate_limit"),
        (_status_error(openai.NotFoundError, 404, {"code": "model_not_found"}), "model_not_found"),
        (_status_error(openai.BadRequestError, 400, {"code": "invalid_value"}), "bad_request"),
        (_status_error(openai.UnprocessableEntityError, 422, {"code": "invalid"}), "bad_request"),
        (_status_error(openai.BadRequestError, 400, {"code": "context_length_exceeded"}), "context_length"),
        (
            _status_error(
                openai.BadRequestError, 400,
                {"message": "This model's maximum context length is 8192 tokens"},
            ),
            "context_length",
        ),
        (_status_error(openai.InternalServerError, 503, {"code": "overloaded"}), "server_error"),
        (_status_error(openai.ConflictError, 409, {"code": "conflict"}), "server_error"),
        (openai.APIConnectionError(request=_REQUEST), "network"),
        (httpx.ConnectError(f"{_PROVIDER_SECRET} refused", request=_REQUEST), "network"),
        (ConnectionRefusedError(_PROVIDER_SECRET), "network"),
        (openai.APITimeoutError(request=_REQUEST), "timeout"),
        (httpx.ReadTimeout(_PROVIDER_SECRET, request=_REQUEST), "timeout"),
        (TimeoutError(_PROVIDER_SECRET), "timeout"),
        (
            ImportError("Using SOCKS proxy, but the 'socksio' package is not installed."),
            "proxy_socks",
        ),
        (
            openai.OpenAIError(
                "The api_key client option must be set either by passing api_key to the client "
                "or by setting the OPENAI_API_KEY environment variable"
            ),
            "missing_key",
        ),
        (ValueError(_PROVIDER_SECRET), "unknown"),
    ],
)
def test_raw_provider_errors_map_to_fixed_categories(error: BaseException, category: str) -> None:
    hint = classify_llm_failure(error)

    assert hint.category == category
    assert hint.retryable is (category in _RETRYABLE)
    _assert_fixed_text(hint)


@pytest.mark.parametrize(
    ("error", "category"),
    [
        pytest.param(_DASHSCOPE_TOKEN_RATE, "rate_limit", id="dashscope-token-rate"),
        pytest.param(
            _provider_error(
                _DASHSCOPE, 429, _reply("insufficient_quota", "Free allocated quota exceeded.", "insufficient_quota"),
            ),
            "quota",
            id="dashscope-free-allocation-used",
        ),
        pytest.param(
            _provider_error(
                "https://api.openai.com/v1", 429,
                _reply(
                    "insufficient_quota",
                    "You exceeded your current quota, please check your plan and billing details.",
                    "insufficient_quota",
                ),
            ),
            "quota",
            id="openai-insufficient-quota",
        ),
        pytest.param(_ARK_SPEND_CAP, "quota", id="ark-spend-cap"),
        pytest.param(
            _provider_error(
                _ARK, 403,
                _reply(
                    "AccountOverdueError",
                    "The request failed because your account has an overdue balance. Request ID: 0217",
                    "Forbidden",
                ),
            ),
            "quota",
            id="ark-account-overdue",
        ),
        pytest.param(
            _provider_error(
                _ARK, 429,
                _reply("QuotaExceeded", "The request has exceeded the quota. Request ID: 0217", "TooManyRequests"),
            ),
            "rate_limit",
            id="ark-queue-limit",
        ),
        pytest.param(_SILICONFLOW_BALANCE, "quota", id="siliconflow-balance"),
        pytest.param(
            _provider_error(
                "https://open.bigmodel.cn/api/paas/v4", 429,
                _reply("1310", "您已达到每周/每月使用上限，您的限额将在 2026-12-07 00:00:00 重置"),
            ),
            "quota",
            id="zhipu-weekly-cap",
        ),
    ],
)
def test_provider_quota_and_throttle_replies_map_by_provider(error: BaseException, category: str) -> None:
    hint = classify_llm_failure(error)

    assert hint.category == category
    assert hint.retryable is (category in _RETRYABLE)
    _assert_fixed_text(hint)


def test_quota_hint_mentions_usage_limits_set_in_the_provider_console() -> None:
    hint = classify_llm_failure(_ARK_SPEND_CAP)

    assert hint.category == "quota"
    assert "用量上限" in hint.zh and "usage limit" in hint.en


@pytest.mark.parametrize(
    ("code", "category"),
    [
        (LLM_QUOTA_EXHAUSTED_CODE, "quota"),
        (LLM_CONTEXT_LENGTH_EXCEEDED_CODE, "context_length"),
        (LLM_CREDENTIALS_MISSING_CODE, "missing_key"),
        (LLM_MODEL_NOT_CONFIGURED_CODE, "model_not_found"),
        (LLM_CUSTOM_BASE_URL_DISABLED_CODE, "custom_base_url_optin"),
        (LLM_SOCKS_PROXY_UNSUPPORTED_CODE, "proxy_socks"),
    ],
)
def test_public_failure_codes_select_their_category(code: str, category: str) -> None:
    assert classify_llm_failure(code=code).category == category
    hint = failure_hint_for_public_error({"code": code, "error_type": "LLMError"})
    assert hint is not None and hint.category == category and hint.retryable is False


@pytest.mark.parametrize(
    ("status_code", "category"),
    [
        (401, "auth"), (403, "auth"), (402, "quota"), (404, "model_not_found"), (407, "network"),
        (408, "timeout"), (409, "server_error"), (413, "context_length"), (429, "rate_limit"),
        (400, "bad_request"), (422, "bad_request"), (500, "server_error"), (503, "server_error"),
    ],
)
def test_status_codes_alone_select_a_category(status_code: int, category: str) -> None:
    assert classify_llm_failure(status_code=status_code).category == category


@pytest.mark.parametrize(
    ("error_type", "category"),
    [
        ("RateLimitError", "rate_limit"),
        ("AuthenticationError", "auth"),
        ("APIConnectionError", "network"),
        ("APITimeoutError", "timeout"),
        ("_LogicalCallTimeoutError", "timeout"),
        ("InternalServerError", "server_error"),
        ("NotFoundError", "model_not_found"),
        ("BadRequestError", "bad_request"),
    ],
)
def test_recorded_error_class_names_select_a_category(error_type: str, category: str) -> None:
    assert classify_llm_failure(error_type=error_type).category == category


@pytest.mark.parametrize(
    ("message", "category"),
    [
        ("SOCKS proxy configured but the socksio package is not installed", "proxy_socks"),
        ("pass allow_custom_base_url=True", "custom_base_url_optin"),
        ("DEEPSEEK_API_KEY is not configured", "missing_key"),
        ("OPENAI_LANGUAGE_MODEL or OPENAI_MODEL is not configured", "model_not_found"),
        ("Incorrect API key provided", "auth"),
        ("您的账户余额不足", "quota"),
        ("Rate limit reached for requests", "rate_limit"),
        ("Request timed out.", "timeout"),
        ("Connection error.", "network"),
        ("Service Unavailable", "server_error"),
        ("llm_quota_exhausted: LLMError (correlation_id=corr_1)", "quota"),
        ("something else entirely", "unknown"),
    ],
)
def test_message_keywords_only_select_a_category(message: str, category: str) -> None:
    hint = classify_llm_failure(message=message)

    assert hint.category == category
    assert message not in hint.zh and message not in hint.en


def test_host_code_on_wrapper_beats_the_provider_exception_class() -> None:
    source = _status_error(openai.RateLimitError, 429, {"code": "insufficient_quota"})
    wrapped = llm_provider_failure_error(source)
    wrapped.__cause__ = source

    assert llm_failure_code(wrapped) == LLM_QUOTA_EXHAUSTED_CODE
    hint = classify_llm_failure(wrapped)
    assert hint.category == "quota" and hint.retryable is False


def test_text_free_wrapper_is_classified_through_its_cause() -> None:
    source = _status_error(openai.RateLimitError, 429, {"code": "rate_limit_exceeded"})
    wrapped = llm_provider_failure_error(source, transient=True)
    wrapped.__cause__ = source

    hint = classify_llm_failure(wrapped)

    assert hint.category == "rate_limit" and hint.retryable is True
    assert _PROVIDER_SECRET not in str(wrapped)


def test_unknown_failure_is_retryable_only_when_the_host_marked_it_transient() -> None:
    transient = llm_provider_failure_error(RuntimeError(_PROVIDER_SECRET), transient=True)
    terminal = llm_provider_failure_error(RuntimeError(_PROVIDER_SECRET))

    assert classify_llm_failure(transient).category == "unknown"
    assert classify_llm_failure(transient).retryable is True
    assert classify_llm_failure(terminal).retryable is False
    assert classify_llm_failure(transient=True).retryable is True
    assert classify_llm_failure().retryable is False


def test_unprintable_exception_still_classifies() -> None:
    class Unprintable(Exception):
        def __str__(self) -> str:
            raise RuntimeError("no text")

    assert classify_llm_failure(Unprintable()).category == "unknown"


def test_host_minted_client_errors_carry_their_codes() -> None:
    with pytest.raises(LLMError) as custom:
        LLMClient(
            model="m", api_key="k", api_mode="chat", base_url="https://llm.example.invalid/v1",
            allow_custom_base_url=False, inherit_ambient_openai_sdk_config=False,
        )
    assert classify_llm_failure(custom.value).category == "custom_base_url_optin"

    client = LLMClient(model="m", api_key=None, api_mode="chat", inherit_ambient_openai_sdk_config=False)
    with pytest.raises(LLMError) as missing:
        client._client_kwargs()
    assert classify_llm_failure(missing.value).category == "missing_key"


def test_hint_text_selects_language() -> None:
    hint = classify_llm_failure(code=LLM_QUOTA_EXHAUSTED_CODE)

    assert hint.text("en") == hint.en
    assert hint.text("zh") == hint.zh
    assert hint.text(None) == hint.zh


def test_record_without_failure_has_no_hint() -> None:
    record = SimpleNamespace(status="ok", observability={}, error=None, reasoning=None)

    assert failure_hint_for_call_record(record) is None
    assert failure_hint_for_public_error(None) is None
    assert failure_hint_for_public_error({"error_type": "LLMError"}) is None


def test_record_trace_status_code_is_used_when_kept() -> None:
    record = SimpleNamespace(
        status="error",
        error="llm_error: LLMError (correlation_id=corr_1)",
        observability={"failure": {"public_error": {"code": "llm_error", "error_type": "LLMError"},
                                   "internal_error": {"error_type": "APIStatusError"}}},
        reasoning={"kind": "provider_trace", "attempts": [
            {"status": "error", "error": {"error_type": "APIStatusError", "status_code": 503}},
        ]},
    )

    hint = failure_hint_for_call_record(record)

    assert hint is not None and hint.category == "server_error" and hint.retryable is True


def _failed_call_record(error: BaseException, *, persist_full_io: bool) -> tuple[Any, Any, int]:
    config = replace(DEFAULT_CONFIG, llm=replace(DEFAULT_CONFIG.llm, persist_full_io=persist_full_io))
    runtime = Runtime.open(":memory:", config=config)
    calls = 0
    try:
        pid = runtime.process.spawn(
            image="base-agent:v0", goal="classify a failing model call",
            resource_budget=ResourceBudget(max_llm_calls=3),
        )

        async def create(**_payload: Any) -> Any:
            nonlocal calls
            calls += 1
            raise error

        client = LLMClient(
            model="gpt-test", api_key="test-key", api_mode="chat", max_retries=0, timeout=10.0,
            defaults=config.llm, inherit_ambient_openai_sdk_config=False,
        )
        client._async_client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        runtime.llm.client = client
        result = runtime.run_next_process_once()
        assert result is not None and result["ok"] is False
        record, = runtime.store.list_llm_calls(pid=pid)
        return record, runtime.process.get(pid), calls
    finally:
        runtime.close()


@pytest.mark.parametrize("persist_full_io", [False, True])
@pytest.mark.parametrize(
    ("error", "category", "status"),
    [
        (_status_error(openai.RateLimitError, 429, {"code": "rate_limit_exceeded"}), "rate_limit", ProcessStatus.PAUSED),
        (
            _status_error(openai.RateLimitError, 429, {"code": "insufficient_quota", "type": "insufficient_quota"}),
            "quota",
            ProcessStatus.FAILED,
        ),
        (_status_error(openai.AuthenticationError, 401, {"code": "invalid_api_key"}), "auth", ProcessStatus.FAILED),
        (_status_error(openai.NotFoundError, 404, {"code": "model_not_found"}), "model_not_found", ProcessStatus.FAILED),
        (
            _status_error(openai.BadRequestError, 400, {"code": "context_length_exceeded"}),
            "context_length",
            ProcessStatus.FAILED,
        ),
        (_status_error(openai.InternalServerError, 503, {"code": "overloaded"}), "server_error", ProcessStatus.PAUSED),
        (openai.APIConnectionError(request=_REQUEST), "network", ProcessStatus.PAUSED),
        (openai.APITimeoutError(request=_REQUEST), "timeout", ProcessStatus.PAUSED),
        pytest.param(_DASHSCOPE_TOKEN_RATE, "rate_limit", ProcessStatus.PAUSED, id="dashscope-token-rate"),
        pytest.param(_SILICONFLOW_BALANCE, "quota", ProcessStatus.FAILED, id="siliconflow-balance"),
    ],
)
def test_records_from_failed_runtime_calls_are_classified(
    error: BaseException,
    category: str,
    status: ProcessStatus,
    persist_full_io: bool,
) -> None:
    record, process, calls = _failed_call_record(error, persist_full_io=persist_full_io)

    hint = failure_hint_for_call_record(record)

    assert calls == 1
    assert process.status is status
    assert hint is not None and hint.category == category
    assert hint.retryable is (category in _RETRYABLE)
    assert _PROVIDER_SECRET not in str(record.observability)
    _assert_fixed_text(hint)


def _host_failure_record(profile: LLMProfile) -> Any:
    config = replace(
        DEFAULT_CONFIG,
        llm=replace(DEFAULT_CONFIG.llm, persist_full_io=False, profiles={"default": LLMProfile(), "probe": profile}),
    )
    runtime = Runtime.open(":memory:", config=config)
    try:
        pid = runtime.process.spawn(
            image="base-agent:v0", goal="classify a Host failure", llm_profile_id="probe",
            resource_budget=ResourceBudget(max_llm_calls=3),
        )
        result = runtime.run_next_process_once()
        assert result is not None and result["ok"] is False
        assert runtime.process.get(pid).status is ProcessStatus.FAILED
        record, = runtime.store.list_llm_calls(pid=pid)
        return record
    finally:
        runtime.close()


def test_missing_api_key_record_is_classified(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("COD_AGENT_TEST_UNSET_LLM_KEY", raising=False)

    record = _host_failure_record(
        LLMProfile(model="m", api_key_env="COD_AGENT_TEST_UNSET_LLM_KEY", api_mode="chat")
    )

    assert record.observability["failure"]["public_error"]["code"] == LLM_CREDENTIALS_MISSING_CODE
    hint = failure_hint_for_call_record(record)
    assert hint is not None and hint.category == "missing_key" and hint.retryable is False


def test_custom_base_url_record_is_classified(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COD_AGENT_TEST_LLM_KEY", "test-key")
    monkeypatch.delenv("AGENT_LIBOS_ALLOW_CUSTOM_LLM_BASE_URL", raising=False)

    record = _host_failure_record(
        LLMProfile(
            model="m", api_key_env="COD_AGENT_TEST_LLM_KEY", api_mode="chat",
            base_url="https://llm.example.invalid/v1",
        )
    )

    hint = failure_hint_for_call_record(record)
    assert hint is not None and hint.category == "custom_base_url_optin"


def test_socks_proxy_record_is_classified(monkeypatch: pytest.MonkeyPatch) -> None:
    def socks_sdk(**_kwargs: Any) -> Any:
        raise ImportError("Using SOCKS proxy, but the 'socksio' package is not installed.")

    monkeypatch.setenv("COD_AGENT_TEST_LLM_KEY", "test-key")
    monkeypatch.setattr(openai, "AsyncOpenAI", socks_sdk)
    monkeypatch.setattr(openai, "OpenAI", socks_sdk)

    record = _host_failure_record(LLMProfile(model="m", api_key_env="COD_AGENT_TEST_LLM_KEY", api_mode="chat"))

    assert record.observability["failure"]["public_error"]["code"] == LLM_SOCKS_PROXY_UNSUPPORTED_CODE
    hint = failure_hint_for_call_record(record)
    assert hint is not None and hint.category == "proxy_socks" and hint.retryable is False


def test_classification_never_invokes_the_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("classification must stay offline")

    monkeypatch.setattr(llm_client_module, "_construct_openai_sdk_client", fail)

    hint = classify_llm_failure(_status_error(openai.RateLimitError, 429, {"code": "rate_limit_exceeded"}))

    assert hint.category == "rate_limit"
