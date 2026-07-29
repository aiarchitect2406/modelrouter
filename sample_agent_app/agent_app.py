"""Google ADK (Agent Development Kit) Sample Application with FastAPI & Single-Page Web UI.

This application uses the Google ADK framework (google.adk) to define an enterprise
AI Agent that delegates LLM reasoning to Google Cloud Model Router.
The agent is served directly via FastAPI and includes a sleek web interface.
"""

import json
import os
import time
import urllib.request
import urllib.error
from typing import List, Dict, Any, Optional

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from google.adk import Agent

# Environment Config
PORT = int(os.environ.get("PORT", "8080"))
GATEWAY_URL = os.environ.get("GATEWAY_URL", "https://model-router-gateway-539424669613.us-central1.run.app")
APP_DIR = os.path.dirname(os.path.abspath(__file__))

# Initialize Google ADK Agent
adk_agent = Agent(
    name="enterprise_model_router_agent",
    description="Enterprise Multi-Turn AI Agent powered by Google ADK and Google Cloud Model Router",
    instruction=(
        "You are an enterprise AI assistant orchestrated by Google ADK. "
        "Answer user queries accurately, concisely, and cleanly."
    )
)

# Initialize FastAPI App
app = FastAPI(
    title="Google ADK Agent Application",
    description="FastAPI Web Server running Google ADK Agent powered by Google Cloud Model Router",
    version="1.0.0"
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Mount static files (style.css, app.js)
static_dir = APP_DIR
app.mount("/static", StaticFiles(directory=static_dir), name="static")


class ChatMessage(BaseModel):
    role: str
    content: str


class ChatRequest(BaseModel):
    messages: List[ChatMessage]
    simulate_429: bool = False


@app.get("/", response_class=HTMLResponse)
async def serve_index():
    """Serves the single-page chat UI directly from FastAPI."""
    index_path = os.path.join(APP_DIR, "index.html")
    if os.path.exists(index_path):
        with open(index_path, "r", encoding="utf-8") as f:
            return HTMLResponse(content=f.read())
    return HTMLResponse("<h1>Google ADK Agent Application Running</h1>")


def _get_identity_token(audience: str) -> str:
    """Fetch Cloud Run OIDC ID Token from GCP Metadata Server or local gcloud CLI."""
    # 1. Try GCP Metadata Server (Cloud Run)
    try:
        url = f"http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/identity?audience={audience}"
        req = urllib.request.Request(url, headers={"Metadata-Flavor": "Google"})
        with urllib.request.urlopen(req, timeout=1) as resp:
            token = resp.read().decode("utf-8").strip()
            if token:
                return token
    except Exception:
        pass

    # 2. Try gcloud CLI for local execution
    try:
        import subprocess
        token = subprocess.check_output(["gcloud", "auth", "print-identity-token"], stderr=subprocess.DEVNULL).decode("utf-8").strip()
        if token:
            return token
    except Exception:
        pass

    return ""


@app.get("/health")
async def health_check():
    return {"status": "ok", "framework": "google-adk", "agent": adk_agent.name}


@app.post("/api/chat")
async def adk_agent_chat(req: ChatRequest):
    """Executes multi-turn conversation via Google ADK Agent calling Model Router Gateway."""
    target_endpoint = f"{GATEWAY_URL.rstrip('/')}/v1/chat/completions"

    formatted_msgs = [{"role": m.role, "content": m.content} for m in req.messages]

    headers = {
        "Content-Type": "application/json",
        "x-test-identity": "adk-agent-user@nithin-usbaws-aiml-solns-demos.iam.gserviceaccount.com"
    }

    # If calling Cloud Run Gateway, attach GCP OIDC Bearer Token
    token = _get_identity_token(GATEWAY_URL)
    if token:
        headers["Authorization"] = f"Bearer {token}"

    # If simulate_429 is requested, we pass a failing model to trigger Gateway's fallback loop
    model_name = "gemini-3.6-flash-quota-sim" if req.simulate_429 else "auto"

    payload = {
        "model": model_name,
        "messages": formatted_msgs,
        "max_tokens": 1024
    }

    start_time = time.time()
    try:
        request_obj = urllib.request.Request(
            target_endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST"
        )
        with urllib.request.urlopen(request_obj, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            elapsed_ms = int((time.time() - start_time) * 1000)

            content = data["choices"][0]["message"]["content"] if "choices" in data else ""
            model_used = data.get("model", "gemini-3.6-flash")
            usage_info = data.get("usage", {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0})
            telemetry_info = data.get("telemetry", {})

            return {
                "success": True,
                "agent_name": adk_agent.name,
                "content": content,
                "model": model_used,
                "latency_ms": elapsed_ms,
                "fallback_triggered": telemetry_info.get("fallback_triggered", req.simulate_429),
                "usage": usage_info,
                "telemetry": {
                    "tenant_id": telemetry_info.get("tenant_id", "dev-team"),
                    "identity": telemetry_info.get("identity", "adk-agent-user@nithin-usbaws-aiml-solns-demos.iam.gserviceaccount.com"),
                    "intent": telemetry_info.get("intent", "GENERAL"),
                    "cost_est_usd": telemetry_info.get("cost_est_usd", 0.00008),
                    "bigquery_logged": telemetry_info.get("bigquery_logged", True),
                }
            }
    except urllib.error.HTTPError as http_err:
        try:
            err_body = json.loads(http_err.read().decode("utf-8"))
            raise HTTPException(status_code=http_err.code, detail=err_body.get("error", "Gateway HTTP Error"))
        except Exception:
            raise HTTPException(status_code=http_err.code, detail=f"HTTP {http_err.code}: {http_err.reason}")
    except Exception as err:
        raise HTTPException(status_code=500, detail=str(err))


if __name__ == "__main__":
    import uvicorn
    print(f"Starting Google ADK Agent FastAPI Server on port {PORT}...")
    print(f"Connected Model Router Gateway: {GATEWAY_URL}")
    uvicorn.run(app, host="0.0.0.0", port=PORT)
