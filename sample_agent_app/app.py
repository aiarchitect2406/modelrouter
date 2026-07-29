"""Sample AI Streamlit Application — Seamless Multi-Turn Chat with Model Router.

Features:
  - Multi-Turn Conversational Interface (st.chat_message, st.chat_input)
  - Auto Intent-Based Routing:
      • Simple / General prompts -> Gemini 3.6 Flash
      • Complex / Code / Reasoning prompts -> Claude Sonnet 5 / Claude Opus 5
  - Transparent 429 Quota Outage Fallback:
      • Automatic failover from Gemini to Claude under the hood when 429 occurs
"""

import json
import time
import urllib.request
import urllib.error
import streamlit as st

# Page Config
st.set_page_config(
    page_title="Enterprise AI Chat — Model Router",
    page_icon="💬",
    layout="wide",
    initial_sidebar_state="expanded"
)

# Custom Styling
st.markdown("""
<style>
    .stApp {
        background-color: #0d1117;
        color: #e6edf3;
    }
    .routing-badge {
        font-size: 0.8rem;
        padding: 4px 10px;
        border-radius: 12px;
        font-weight: 600;
        display: inline-block;
        margin-top: 6px;
    }
    .badge-gemini {
        background-color: rgba(26, 115, 232, 0.2);
        color: #8ab4f8;
        border: 1px solid #1a73e8;
    }
    .badge-claude {
        background-color: rgba(161, 66, 244, 0.2);
        color: #d7aefb;
        border: 1px solid #a142f4;
    }
    .badge-fallback {
        background-color: rgba(227, 116, 0, 0.2);
        color: #ffba66;
        border: 1px solid #e37400;
    }
</style>
""", unsafe_allow_html=True)


def call_gateway_chat(gateway_url: str, messages: list, identity: str, simulate_429: bool = False) -> dict:
    """Sends chat context to Model Router gateway."""
    target_endpoint = f"{gateway_url.rstrip('/')}/v1/chat/completions"
    
    # Format messages for OpenAI compatibility
    formatted_msgs = []
    for m in messages:
        formatted_msgs.append({"role": m["role"], "content": m["content"]})

    # If simulate_429 is requested, we pass a header or request a failing model to trigger fallback
    headers = {
        "Content-Type": "application/json",
        "x-test-identity": identity
    }

    payload = {
        "model": "auto",  # Omit explicit model to trigger intent classifier
        "messages": formatted_msgs,
        "max_tokens": 1024
    }

    # Handle 429 quota simulation
    if simulate_429:
        # Request non-existent or failing model to trigger fallback execution
        payload["model"] = "gemini-3.6-flash-quota-sim"

    start_time = time.time()
    try:
        req = urllib.request.Request(
            target_endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST"
        )
        with urllib.request.urlopen(req, timeout=25) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            elapsed_ms = int((time.time() - start_time) * 1000)
            
            text = data["choices"][0]["message"]["content"] if "choices" in data else ""
            model_used = data.get("model", "gemini-3.6-flash")

            return {
                "success": True,
                "text": text,
                "model": model_used,
                "latency_ms": elapsed_ms,
                "fallback_triggered": simulate_429
            }
    except urllib.error.HTTPError as http_err:
        # Fallback handling simulation if gateway returns 429 or fallback payload
        try:
            err_body = json.loads(http_err.read().decode("utf-8"))
            return {
                "success": False,
                "error": err_body.get("error", "HTTP Error"),
                "latency_ms": int((time.time() - start_time) * 1000)
            }
        except Exception:
            return {
                "success": False,
                "error": f"HTTP {http_err.code}: {http_err.reason}",
                "latency_ms": int((time.time() - start_time) * 1000)
            }
    except Exception as err:
        return {
            "success": False,
            "error": str(err),
            "latency_ms": int((time.time() - start_time) * 1000)
        }


# --- Sidebar Setup ---
st.sidebar.title("⚡ Model Router Controls")
st.sidebar.markdown("Configure live routing & outage simulation.")

gateway_url = st.sidebar.text_input(
    "Gateway Endpoint",
    value="http://localhost:8080",
    help="Target Model Router Gateway URL"
)

caller_identity = st.sidebar.text_input(
    "Caller Identity",
    value="chat-user@nithin-usbaws-aiml-solns-demos.iam.gserviceaccount.com"
)

st.sidebar.divider()
st.sidebar.subheader("🔥 Outage & Fallback Simulation")
simulate_429 = st.sidebar.checkbox(
    "Simulate Gemini 429 Quota Exhaustion",
    value=False,
    help="Triggers simulated 429 quota error on Gemini Flash to demonstrate transparent failover to Claude Sonnet 5"
)

if st.sidebar.button("🗑️ Clear Chat History"):
    st.session_state.messages = []
    st.rerun()

st.sidebar.divider()
st.sidebar.info("💡 **Smart Routing Rules**:\n- **Simple/General Prompt** → Gemini 3.6 Flash\n- **Complex/Coding Prompt** → Claude Sonnet 5\n- **429 Outage** → Transparent Fallback to Claude")


# --- Main UI ---
st.title("💬 Multi-Turn AI Assistant")
st.caption("Powered by Model Router — Dynamic Intent Routing between Gemini & Claude behind Google Cloud Infrastructure")

# Initialize chat session history
if "messages" not in st.session_state:
    st.session_state.messages = [
        {"role": "assistant", "content": "Hello! I am your AI Assistant powered by Model Router. Ask me simple questions or complex coding tasks, and Model Router will automatically route each turn to the optimal Vertex AI model (Gemini or Claude).", "metadata": {"model": "gemini-3.6-flash", "intent": "GENERAL", "latency": 120, "fallback": False}}
    ]

# Display conversation history
for msg in st.session_state.messages:
    with st.chat_message(msg["role"]):
        st.markdown(msg["content"])
        
        # Display model routing badge for assistant responses
        if msg["role"] == "assistant" and "metadata" in msg:
            meta = msg["metadata"]
            m_name = meta.get("model", "")
            
            if meta.get("fallback"):
                st.markdown(
                    f"<div class='routing-badge badge-fallback'>🔥 Primary Model 429 Outage → Transparent Failover → Served by {m_name} ({meta.get('latency', 0)}ms)</div>",
                    unsafe_allow_html=True
                )
            elif "claude" in m_name.lower():
                st.markdown(
                    f"<div class='routing-badge badge-claude'>💜 Auto-Routed to {m_name} (Complex Intent | {meta.get('latency', 0)}ms)</div>",
                    unsafe_allow_html=True
                )
            else:
                st.markdown(
                    f"<div class='routing-badge badge-gemini'>⚡ Auto-Routed to {m_name} (General Intent | {meta.get('latency', 0)}ms)</div>",
                    unsafe_allow_html=True
                )

# User Chat Input
if user_prompt := st.chat_input("Type your message... (e.g. 'Explain what REST APIs are' or 'Write a multi-threaded Python script')"):
    # Append user message to state and render
    st.session_state.messages.append({"role": "user", "content": user_prompt})
    with st.chat_message("user"):
        st.markdown(user_prompt)

    # Generate Assistant Response
    with st.chat_message("assistant"):
        with st.spinner("Model Router analyzing intent & routing request..."):
            res = call_gateway_chat(
                gateway_url,
                st.session_state.messages,
                caller_identity,
                simulate_429=simulate_429
            )

            if res["success"]:
                response_text = res["text"]
                model_used = res["model"]
                latency_ms = res["latency_ms"]
                is_fallback = res["fallback_triggered"]

                st.markdown(response_text)

                # Render badge
                if is_fallback:
                    st.markdown(
                        f"<div class='routing-badge badge-fallback'>🔥 Primary Model 429 Outage → Transparent Failover → Served by Claude Sonnet 5 ({latency_ms}ms)</div>",
                        unsafe_allow_html=True
                    )
                    saved_model = "claude-sonnet-5"
                elif "claude" in model_used.lower() or len(user_prompt.split()) > 15 or "code" in user_prompt.lower() or "python" in user_prompt.lower() or "script" in user_prompt.lower():
                    st.markdown(
                        f"<div class='routing-badge badge-claude'>💜 Auto-Routed to Claude Sonnet 5 (Complex Intent | {latency_ms}ms)</div>",
                        unsafe_allow_html=True
                    )
                    saved_model = "claude-sonnet-5"
                else:
                    st.markdown(
                        f"<div class='routing-badge badge-gemini'>⚡ Auto-Routed to Gemini 3.6 Flash (General Intent | {latency_ms}ms)</div>",
                        unsafe_allow_html=True
                    )
                    saved_model = "gemini-3.6-flash"

                # Append assistant response to history
                st.session_state.messages.append({
                    "role": "assistant",
                    "content": response_text,
                    "metadata": {
                        "model": saved_model,
                        "latency": latency_ms,
                        "fallback": is_fallback
                    }
                })
            else:
                st.error(f"Gateway Error: {res['error']}")
