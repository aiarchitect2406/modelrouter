# AGENTS.md — Repository Operational Guide for AI Agents

Welcome to **Model Router**. This document serves as the primary operational and architectural guide for AI Coding Agents and developers maintaining or extending this codebase.

---

## 1. System Architecture Overview

Model Router is an enterprise architecture pattern that **repurposes and reuses native Google Cloud infrastructure primitives**:

```mermaid
flowchart TD
    classDef caller fill:#f8f9fa,stroke:#5f6368,stroke-width:2px,color:#202124;
    classDef ingress fill:#e8f0fe,stroke:#4285f4,stroke-width:2px,color:#1a73e8;
    classDef auth fill:#fce8e6,stroke:#ea4335,stroke-width:2px,color:#c5221f;
    classDef control fill:#feefc3,stroke:#fbbc04,stroke-width:2px,color:#b06000;
    classDef models fill:#f3e8fd,stroke:#a142f4,stroke-width:2px,color:#7627bb;

    APP["Caller App / ADK Agent\n(OpenAI / Anthropic / Vertex Wire Format)"]:::caller
    ALB["Google Cloud ALB (L7 Ingress)"]:::ingress
    IAP["Identity-Aware Proxy (IAP)\nEdge Authentication · Zero Trust"]:::auth
    EXT["Model Router (Cloud Run)\nIdentity Lookup · Rate Limiting · Semantic Cache\nIntent Classifier · Quota Fallback · Chargeback"]:::control
    VERTEX["Vertex AI Model Garden Global Endpoints\nGemini 3.6 Flash · Gemini 3.5 Flash-Lite · Claude Sonnet 5 · Claude Opus 5 · Grok 4.20 Reasoning"]:::models

    APP --> ALB
    ALB --> IAP
    IAP --> EXT
    EXT --> VERTEX
```

---

## 2. Directory Structure & Component Map

| Directory / File | Description & Responsibilities |
|---|---|
| `gateway/server.py` | Primary HTTP server entrypoint for Cloud Run. Handles request routing, auth extraction, rate limits, cache lookup, intent classification, fallback execution, and response serialization. |
| `gateway/llm_client.py` | Multi-provider LLM client wrapping Vertex AI GenAI SDK, Anthropic Vertex SDK, and custom HTTP endpoints. Converts wire formats seamlessly. |
| `gateway/classifier.py` | Intent classification engine using Gemini 3.5 Flash-Lite to map prompts (`CODE`, `ANALYSIS`, `CREATIVE`, `GENERAL`) to target models. |
| `gateway/identity_registry.py` | Reads identity policies from Firestore with 60-second in-memory TTL cache and optional auto-provisioning. |
| `gateway/rate_limiter.py` | Enforces RPM and TPM limits using atomic Firestore counters or Memorystore Redis sliding windows. |
| `gateway/semantic_cache.py` | Caches responses using Vertex AI embeddings (`text-embedding-004`) and Firestore Vector Search cosine similarity. |
| `gateway/model_armor_guard.py` | Optional integration with Google Cloud Model Armor to sanitize or block prompts/responses. |
| `gateway/chargeback.py` | Emits structured JSON log records to Cloud Logging (log name `ai-gateway-chargeback`), exported by a log sink into BigQuery dataset `ai_gateway` (sink-created table `ai_gateway_chargeback`). |
| `infra/` | Terraform modules for VPC, ALB, Cloud Run, Firestore, BigQuery, Redis, and Model Armor. |
| `scripts/` | Operations and demo tooling — `seed_identities.py`, `apply_config.py`, `query_usage.py`, `build_and_push.sh`, plus `demo_showcase.py`, `trace.py` and `verify_backend.sh` for driving and inspecting a live gateway. See [scripts/README.md](scripts/README.md). |
| `cyber_guardian_agent/` | Google ADK Cyber Guardian demo agent — deploys to Vertex AI Agent Engine and calls the gateway through the ALB. |
| `tests/e2e/` | Standalone end-to-end test runner (`run_tests.py`) against a deployed gateway. |

---

## 3. Rules & Guidelines for AI Agents

When working on this repository, agents MUST strictly follow these rules:

1. **Wire Format Compatibility**:
   - Maintain 100% backward compatibility for all three supported wire formats:
     - OpenAI ChatCompletions (`POST /v1/chat/completions`)
     - Anthropic Messages API (`POST /v1/messages`)
     - Vertex AI generateContent (`POST /v1/projects/.../models/{model}:generateContent` or `/v1/models/{model}:generateContent`)
   - Never alter request or response schemas in a way that breaks standard OpenAI, Anthropic, or Vertex AI SDK clients.

2. **Test Suite Enforcement**:
   - Always run tests after making code edits:
     ```bash
     python3 -m pytest
     ```
   - Ensure the full suite (135 tests across `gateway/tests/` and
     `cyber_guardian_agent/tests/`) passes before completing any task.

3. **GCP Native First**:
   - Do not introduce custom external dependencies when GCP native primitives exist (e.g. use Firestore Vector Search instead of Redis Vector, Cloud Logging/BigQuery instead of external analytics).

4. **Zero-Trust Identity**:
   - Authentication must support IAP JWT assertions (`x-goog-iap-jwt-assertion`), OIDC Bearer tokens, and test identity headers (`x-test-identity` when `skip_iap_verification=true`). Never hardcode secrets.

---

## 4. Key Development & Operational Commands

```bash
# Run pytest unit test suite
python3 -m pytest

# Run specific test file
python3 -m pytest gateway/tests/test_server_fallback.py

# Build and push gateway container image
./scripts/build_and_push.sh PROJECT_ID us-central1

# Deploy via Terraform
cd infra && terraform init && terraform apply

# Seed or manage identity in Firestore
python3 scripts/seed_identities.py create --project PROJECT_ID --identity user@domain.com --tenant dev-team --models gemini-3.6-flash --rpm 100

# Query chargeback usage
python3 scripts/query_usage.py summary --project PROJECT_ID

# Run the ADK Cyber Guardian agent locally against the gateway
adk run cyber_guardian_agent

# Governance feature showcase against a deployed gateway
python3 scripts/demo_showcase.py --gateway-url http://GATEWAY_IP
```
