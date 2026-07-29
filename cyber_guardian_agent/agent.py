"""Cyber Guardian — enterprise SOC triage agent that routes every model call
through the Model Router Gateway (OpenAI wire format, OIDC bearer auth).
"""

import contextvars
import logging
import os
import time

import google.auth.transport.requests
import google.oauth2.id_token
from google.adk import Agent
from google.adk.models.lite_llm import LiteLlm, LiteLLMClient

logger = logging.getLogger(__name__)

GATEWAY_URL = os.environ["GATEWAY_URL"].rstrip("/")
GATEWAY_AUDIENCE = os.environ.get("GATEWAY_AUDIENCE", GATEWAY_URL)

# Append a one-line routing summary to each answer. On by default because the
# whole point of the demo is that the routing decision is visible; set
# SHOW_ROUTING_FOOTER=false for a clean transcript.
SHOW_ROUTING_FOOTER = os.environ.get("SHOW_ROUTING_FOOTER", "true").lower() == "true"

# ID tokens are valid ~1h; Agent Engine instances can live far longer than a
# single turn, so refresh a bit before expiry rather than minting one per call.
_TOKEN_REFRESH_SECONDS = 45 * 60

_OUTAGE_TRIGGER = "[SIMULATE OUTAGE]"
_OUTAGE_MODEL = "openai/gemini-3.6-flash-quota-sim"

_auth_headers = {"Authorization": ""}
# None until the first successful fetch. Must not be 0.0: time.monotonic() counts
# from an arbitrary origin (system boot on Linux), so on a freshly started
# container `monotonic() - 0.0` is small and would read as "just refreshed",
# skipping the very first fetch and sending an empty Authorization header.
_token_fetched_at: float | None = None
_auth_request = google.auth.transport.requests.Request()


def _refresh_bearer_token() -> None:
    global _token_fetched_at
    now = time.monotonic()
    fresh = (
        _token_fetched_at is not None
        and now - _token_fetched_at < _TOKEN_REFRESH_SECONDS
        and _auth_headers["Authorization"]
    )
    if fresh:
        return
    token = google.oauth2.id_token.fetch_id_token(_auth_request, GATEWAY_AUDIENCE)
    _auth_headers["Authorization"] = f"Bearer {token}"
    _token_fetched_at = now
    logger.info("Refreshed gateway OIDC ID token (audience=%s)", GATEWAY_AUDIENCE)


# ── Routing telemetry capture ────────────────────────────────────────────────
# The gateway returns a non-standard "telemetry" block alongside the OpenAI
# response (intent, selected_model, fallback_triggered, cost_est_usd). litellm
# preserves it as an extra field, but ADK's LlmResponse only carries content and
# model_version, so the block is dropped before after_model_callback sees it.
# Capturing it at the client boundary is the only place it still exists.
#
# A ContextVar rather than a module global: the capture and the callback that
# reads it run in the same asyncio task, so concurrent sessions can't read each
# other's routing decision.
_telemetry_ctx: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "gateway_telemetry", default=None
)

# What the caller asked for, before the gateway resolved it. The telemetry block
# reports only the model that finally served the turn, so on a failover both
# sides of the arrow would read the same — set by before_model each turn.
_requested_ctx: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "gateway_requested_model", default=None
)


class TelemetryCapturingClient(LiteLLMClient):
    """LiteLLMClient that stashes the gateway's telemetry block for the callback."""

    async def acompletion(self, *args, **kwargs):
        response = await super().acompletion(*args, **kwargs)
        # Streaming returns a wrapper with no model_extra, and a gateway that
        # predates the telemetry block simply omits it — neither is an error,
        # the footer is just skipped.
        extra = getattr(response, "model_extra", None) or {}
        telemetry = dict(extra.get("telemetry") or {})
        if telemetry:
            usage = getattr(response, "usage", None)
            if usage is not None:
                telemetry["total_tokens"] = getattr(usage, "total_tokens", None)
            telemetry["requested_model"] = _requested_ctx.get()
        _telemetry_ctx.set(telemetry or None)
        return response


# Marks the start of an appended footer. Also used to strip footers back out of
# conversation history: the stamped answer is replayed to the model as assistant
# context on the next turn, and the model imitates the format — inventing an
# intent and a model name that never existed. Strip before send, not after.
_FOOTER_MARKER = "\n\n---\n*Model Router — "


def _format_routing_footer(telemetry: dict) -> str:
    intent = telemetry.get("intent", "?")
    model = telemetry.get("selected_model", "?")
    bits = [f"intent `{intent}` → **{model}**"]

    tokens = telemetry.get("total_tokens")
    if tokens:
        bits.append(f"{tokens:,} tokens")
    cost = telemetry.get("cost_est_usd")
    if cost is not None:
        bits.append(f"${cost:.6f}")
    tenant = telemetry.get("tenant_id")
    if tenant:
        bits.append(f"tenant `{tenant}`")

    footer = _FOOTER_MARKER + " · ".join(bits) + "*"
    if telemetry.get("fallback_triggered"):
        requested = telemetry.get("requested_model") or "the primary model"
        footer += (
            f"\n*⚠️ **{requested}** returned 429 — transparently failed over to"
            f" **{model}**. The caller saw one successful response.*"
        )
    return footer


def after_model(callback_context, llm_response):
    """Stamp each answer with the model the gateway actually routed it to."""
    if not SHOW_ROUTING_FOOTER:
        return None

    telemetry = _telemetry_ctx.get()
    if not telemetry or not llm_response or not llm_response.content:
        return None

    parts = llm_response.content.parts or []
    # Only stamp a turn that produced visible prose. A tool-call-only response
    # has no text part, and a partial streaming chunk would get one footer per
    # chunk rather than one per answer.
    text_parts = [p for p in parts if getattr(p, "text", None)]
    if not text_parts or getattr(llm_response, "partial", False):
        return None

    text_parts[-1].text += _format_routing_footer(telemetry)
    return llm_response


def before_model(callback_context, llm_request):
    """Runs before every model call: refresh the bearer token, and reroute to the
    quota-sim sentinel model when the demo operator types the outage trigger
    phrase — this exercises the gateway's real 429 fallback chain for scenario 3.
    """
    _refresh_bearer_token()

    contents = llm_request.contents or []

    # Drop routing footers from replayed assistant turns (see _FOOTER_MARKER).
    for content in contents:
        if content.role == "user":
            continue
        for part in content.parts or []:
            text = getattr(part, "text", None)
            if text and _FOOTER_MARKER in text:
                part.text = text.split(_FOOTER_MARKER)[0].rstrip()

    if contents:
        last = contents[-1]
        text_parts = [p.text for p in (last.parts or []) if getattr(p, "text", None)]
        last_text = "".join(text_parts)
        if last.role == "user" and _OUTAGE_TRIGGER in last_text:
            for part in last.parts:
                if getattr(part, "text", None):
                    part.text = part.text.replace(_OUTAGE_TRIGGER, "").strip()
            llm_request.model = _OUTAGE_MODEL
            logger.info("Outage trigger detected — rerouting turn to %s", _OUTAGE_MODEL)

    # litellm strips the "openai/" provider prefix before it hits the wire;
    # record what the gateway will actually see as the requested model.
    requested = (llm_request.model or "").split("/", 1)[-1]
    _requested_ctx.set(requested or None)

    return None


CYBER_GUARDIAN_INSTRUCTIONS = """You are Cyber Guardian, an enterprise Cybersecurity Incident Response Agent powered by Google ADK and Google Cloud Model Router Gateway.

Your job is to analyze security events and perform automated incident triage for three primary scenario types:

1. **EDR Detections (e.g. Malicious PowerShell / Code Execution)**:
   - Deobfuscate encoded commands (Base64 / XOR / PowerShell -enc).
   - Identify MITRE ATT&CK techniques, process tree anomalies, and threat severity.
   - Provide step-by-step host containment and remediation actions.

2. **IOC Matches (e.g. Malicious External IP / C2 Communication)**:
   - Analyze network egress logs, protocol anomalies, and frequency spikes.
   - Assess threat score and C2 infrastructure indicators.
   - Generate exact firewall block rules and threat intelligence context.

3. **Phishing Email Analysis (e.g. Malicious / Spoofed Domain)**:
   - Analyze email headers, DKIM/SPF failures, and domain spoofing (homoglyphs/typosquatting).
   - Flag malicious URL redirects and credential harvesting risks.
   - Provide email domain sinkholing and SOC alert recommendations.

Respond clearly, concisely, and structure your output with markdown headers, threat scores, and actionable recommendations.
"""

root_agent = Agent(
    name="cyber_guardian_agent",
    description="Enterprise Cybersecurity Incident Response & Triage Agent routed through Google Cloud Model Router",
    instruction=CYBER_GUARDIAN_INSTRUCTIONS,
    model=LiteLlm(
        model="openai/auto",
        api_base=f"{GATEWAY_URL}/v1",
        api_key="unused",
        extra_headers=_auth_headers,
        llm_client=TelemetryCapturingClient(),
    ),
    before_model_callback=before_model,
    after_model_callback=after_model,
)
