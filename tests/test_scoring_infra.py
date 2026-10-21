from app.services.scoring import detect_infra_failure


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
