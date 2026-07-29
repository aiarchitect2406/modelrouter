"""Unit tests for the Cyber Guardian agent's gateway auth and outage callback."""

import os
import sys
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

# agent.py reads these at import time, so they must be set before the import —
# but they are unset again immediately after. Leaving them set leaks into
# tests/e2e/conftest.py, whose gateway_url fixture would then stop skipping and
# try to reach a host that doesn't exist.
_injected = [k for k in ("GATEWAY_URL", "GATEWAY_AUDIENCE") if k not in os.environ]
for _k in _injected:
    os.environ[_k] = "http://gateway.test"
try:
    from cyber_guardian_agent import agent as cg  # noqa: E402
finally:
    for _k in _injected:
        os.environ.pop(_k, None)


@pytest.fixture(autouse=True)
def reset_token_state():
    cg._auth_headers["Authorization"] = ""
    cg._token_fetched_at = None
    yield
    cg._auth_headers["Authorization"] = ""
    cg._token_fetched_at = None


def test_first_call_fetches_token_on_freshly_booted_host():
    """time.monotonic() counts from system boot, so on a container that has only
    been up a few minutes it returns a small number. The freshness check must not
    mistake that for a recent refresh and skip the very first fetch — doing so
    sends an empty Authorization header and Cloud Run rejects the call with 403.
    """
    with patch.object(cg.time, "monotonic", return_value=42.0), \
         patch.object(cg.google.oauth2.id_token, "fetch_id_token", return_value="tok-1") as f:
        cg._refresh_bearer_token()

    f.assert_called_once()
    assert cg._auth_headers["Authorization"] == "Bearer tok-1"


def test_token_is_reused_within_refresh_window():
    with patch.object(cg.time, "monotonic", return_value=10_000.0), \
         patch.object(cg.google.oauth2.id_token, "fetch_id_token", return_value="tok-1"):
        cg._refresh_bearer_token()

    with patch.object(cg.time, "monotonic", return_value=10_060.0), \
         patch.object(cg.google.oauth2.id_token, "fetch_id_token", return_value="tok-2") as f:
        cg._refresh_bearer_token()

    f.assert_not_called()
    assert cg._auth_headers["Authorization"] == "Bearer tok-1"


def test_token_is_refreshed_after_the_window_expires():
    with patch.object(cg.time, "monotonic", return_value=10_000.0), \
         patch.object(cg.google.oauth2.id_token, "fetch_id_token", return_value="tok-1"):
        cg._refresh_bearer_token()

    later = 10_000.0 + cg._TOKEN_REFRESH_SECONDS + 1
    with patch.object(cg.time, "monotonic", return_value=later), \
         patch.object(cg.google.oauth2.id_token, "fetch_id_token", return_value="tok-2") as f:
        cg._refresh_bearer_token()

    f.assert_called_once()
    assert cg._auth_headers["Authorization"] == "Bearer tok-2"


def test_empty_header_forces_a_refetch_even_inside_the_window():
    """Defence in depth: an empty header is never valid, whatever the clock says."""
    with patch.object(cg.time, "monotonic", return_value=10_000.0), \
         patch.object(cg.google.oauth2.id_token, "fetch_id_token", return_value="tok-1"):
        cg._refresh_bearer_token()

    cg._auth_headers["Authorization"] = ""
    with patch.object(cg.time, "monotonic", return_value=10_010.0), \
         patch.object(cg.google.oauth2.id_token, "fetch_id_token", return_value="tok-2") as f:
        cg._refresh_bearer_token()

    f.assert_called_once()
    assert cg._auth_headers["Authorization"] == "Bearer tok-2"


def test_auth_headers_dict_is_shared_with_the_litellm_model():
    """LiteLlm keeps a reference to the dict passed as extra_headers, so refreshing
    in place is what makes a rotated token reach the wire."""
    assert cg.root_agent.model._additional_args["extra_headers"] is cg._auth_headers


# ── outage callback ──────────────────────────────────────────────────────────

def _request_with_text(text, role="user"):
    part = MagicMock()
    part.text = text
    content = MagicMock()
    content.role = role
    content.parts = [part]
    req = MagicMock()
    req.contents = [content]
    req.model = "openai/auto"
    return req


def test_outage_trigger_reroutes_to_quota_sim_and_strips_the_phrase():
    req = _request_with_text(f"{cg._OUTAGE_TRIGGER} Phishing report: assess this email.")
    with patch.object(cg, "_refresh_bearer_token"):
        cg.before_model(None, req)

    assert req.model == cg._OUTAGE_MODEL
    assert cg._OUTAGE_TRIGGER not in req.contents[0].parts[0].text
    assert req.contents[0].parts[0].text.startswith("Phishing report")


def test_normal_turn_leaves_the_model_on_auto():
    req = _request_with_text("Is 185.220.101.45 a Tor exit node?")
    with patch.object(cg, "_refresh_bearer_token"):
        cg.before_model(None, req)

    assert req.model == "openai/auto"


def test_outage_trigger_in_an_assistant_turn_is_ignored():
    req = _request_with_text(f"{cg._OUTAGE_TRIGGER} echo", role="model")
    with patch.object(cg, "_refresh_bearer_token"):
        cg.before_model(None, req)

    assert req.model == "openai/auto"


def test_before_model_refreshes_the_token_every_turn():
    req = _request_with_text("hello")
    with patch.object(cg, "_refresh_bearer_token") as r:
        cg.before_model(None, req)
    r.assert_called_once()


# ── routing footer ───────────────────────────────────────────────────────────

def _response_with_text(text, partial=False):
    part = MagicMock()
    part.text = text
    content = MagicMock()
    content.parts = [part]
    resp = MagicMock()
    resp.content = content
    resp.partial = partial
    return resp


@pytest.fixture
def telemetry():
    token = cg._telemetry_ctx.set({
        "intent": "CODE",
        "selected_model": "claude-sonnet-5",
        "tenant_id": "dev-team",
        "cost_est_usd": 0.009753,
        "total_tokens": 3251,
        "fallback_triggered": False,
    })
    yield
    cg._telemetry_ctx.reset(token)


def test_footer_names_the_model_that_actually_served_the_turn(telemetry):
    resp = _response_with_text("Here is the containment script.")
    cg.after_model(None, resp)

    text = resp.content.parts[0].text
    assert "Here is the containment script." in text
    assert "claude-sonnet-5" in text
    assert "CODE" in text
    assert "3,251 tokens" in text


def test_footer_names_both_sides_of_a_failover(telemetry):
    """Printing only selected_model made both sides of the arrow read the same
    ('failed over to gemini-3.6-flash' on a gemini-3.6-flash-quota-sim turn),
    which looks like a retry rather than a failover.
    """
    cg._telemetry_ctx.set({
        **cg._telemetry_ctx.get(),
        "fallback_triggered": True,
        "requested_model": "gemini-3.6-flash-quota-sim",
        "selected_model": "claude-sonnet-5",
    })
    resp = _response_with_text("Phishing analysis follows.")
    cg.after_model(None, resp)

    text = resp.content.parts[0].text
    assert "429" in text
    assert "gemini-3.6-flash-quota-sim" in text
    assert "claude-sonnet-5" in text


def test_before_model_records_the_requested_model_without_provider_prefix():
    req = _request_with_text(f"{cg._OUTAGE_TRIGGER} phishing report")
    with patch.object(cg, "_refresh_bearer_token"):
        cg.before_model(None, req)

    assert cg._requested_ctx.get() == "gemini-3.6-flash-quota-sim"


def test_requested_model_on_a_normal_turn_is_auto():
    req = _request_with_text("Is 185.220.101.45 a Tor exit node?")
    with patch.object(cg, "_refresh_bearer_token"):
        cg.before_model(None, req)

    assert cg._requested_ctx.get() == "auto"


def test_no_footer_when_the_gateway_sent_no_telemetry():
    cg._telemetry_ctx.set(None)
    resp = _response_with_text("plain answer")
    cg.after_model(None, resp)

    assert resp.content.parts[0].text == "plain answer"


def test_partial_streaming_chunks_are_not_stamped(telemetry):
    resp = _response_with_text("chunk", partial=True)
    cg.after_model(None, resp)

    assert resp.content.parts[0].text == "chunk"


def test_footer_is_disabled_by_env_flag(telemetry):
    resp = _response_with_text("plain answer")
    with patch.object(cg, "SHOW_ROUTING_FOOTER", False):
        cg.after_model(None, resp)

    assert resp.content.parts[0].text == "plain answer"


def test_footer_is_stripped_from_replayed_assistant_turns():
    """Left in place, the model imitates the footer and invents an intent and a
    model name that never existed — observed live as 'intent EDR_CONTAINMENT ->
    gemini-3.6-pro'. History must go back to the model clean.
    """
    stamped = "Real answer." + cg._format_routing_footer(
        {"intent": "GENERAL", "selected_model": "gemini-3.6-flash"}
    )
    req = _request_with_text(stamped, role="model")
    with patch.object(cg, "_refresh_bearer_token"):
        cg.before_model(None, req)

    assert req.contents[0].parts[0].text == "Real answer."


def test_stripping_leaves_user_turns_untouched():
    """A user pasting the footer text back is their content, not our annotation."""
    text = "Why did it say" + cg._format_routing_footer({"intent": "CODE"})
    req = _request_with_text(text, role="user")
    with patch.object(cg, "_refresh_bearer_token"):
        cg.before_model(None, req)

    assert req.contents[0].parts[0].text == text
