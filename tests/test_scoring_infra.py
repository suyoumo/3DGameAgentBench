from app.services.scoring import JudgeUnmeasurable, detect_infra_failure
import pytest


PLUGIN_WARNING = (
    '2026-10-20T02:43:04Z WARN codex_core_plugins::manager: failed to warm '
    'featured plugin ids cache error=remote featured plugin request to '
    'https://chatgpt.com/backend-api/plugins/featured failed with status '
    '401 Unauthorized: {"detail":"Unauthorized"}'
)


def test_optional_plugin_auth_warning_is_not_a_model_auth_failure():
    assert detect_infra_failure(PLUGIN_WARNING) is None


def test_t068_disconnect_remains_retryable_despite_plugin_warning():
    log = PLUGIN_WARNING + '\nWARN codex_core::responses_retry: stream disconnected before completion: idle timeout waiting for SSE\n'
    assert detect_infra_failure(log)[0] == "stream_idle"


def test_actual_model_auth_failure_is_still_non_retryable():
    assert detect_infra_failure(PLUGIN_WARNING + '\nError: HTTP 401 Unauthorized from inference provider')[0] == "auth"


def test_gateway_html_403_is_a_non_retryable_denial_not_bad_adapter_or_quota():
    log = 'ERROR: unexpected status 403 Forbidden: <html>\n<head><title>403 Forbidden</title></head>\n</html>'
    failure = detect_infra_failure(PLUGIN_WARNING + '\n' + log)
    assert failure[0] == 'access_denied'
    assert not JudgeUnmeasurable(*failure).retryable
    assert detect_infra_failure('inspect source line 403; forbidden moves are rejected') is None


@pytest.mark.parametrize("message,kind,retryable", [
    ("rate limit exceeded; retry after 30 seconds", "rate_limit", True),
    ("You reached your rate limit", "rate_limit", True),
    ("rate_limit_exceeded", "rate_limit", True),
    ("Too many requests", "rate_limit", True),
    ("HTTP 429 from inference provider", "rate_limit", True),
    ("quota exceeded", "quota", False),
    ("insufficient balance", "quota", False),
    ("insufficient_quota", "quota", False),
    ("HTTP 429 rate limit error: insufficient_quota", "quota", False),
    ('HTTP 429 {"type":"rate_limit_error","message":"已达到 Token Plan 用量上限：'
     '请升级 Token Plan 套餐或购买积分补充用量。 (2056)"}', "quota", False),
    ('HTTP 429 {"type":"rate_limit_error","message":"已达到 Token Plan 速率限制：'
     '请升级 Token Plan 套餐或切换为按量付费 API 使用。 (2062)"}', "rate_limit", True),
    ("You exceeded your current quota; check billing details", "quota", False),
    ("HTTP 401 unauthorized", "auth", False),
])
def test_temporary_rate_limit_is_distinct_from_exhausted_quota(message, kind, retryable):
    failure = detect_infra_failure(message)
    assert failure and failure[0] == kind
    assert JudgeUnmeasurable(*failure).retryable is retryable


@pytest.mark.parametrize("text", [
    "Inspect source line 2056; expected score 2062.",
    '{"code":2056,"reasoning":"The scene contains 2056 particles."}',
])
def test_provider_error_numbers_alone_do_not_classify_model_text(text):
    assert detect_infra_failure(text) is None
