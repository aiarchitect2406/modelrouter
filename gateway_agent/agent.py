"""ADK Agent for AI Gateway Onboarding and Setup.

This agent helps customers register their apps and update configurations.
"""

import sys
import asyncio
import datetime
import logging
from google.cloud import firestore
from google.adk import Agent
from google.adk.runners import InMemoryRunner
from google.genai import types
import google.genai

original_client = google.genai.Client

def mocked_client(*args, **kwargs):
    kwargs["vertexai"] = True
    kwargs["location"] = "us-central1"
    return original_client(*args, **kwargs)

google.genai.Client = mocked_client

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# ── Tools ─────────────────────────────────────────────────────────────────────

def create_caller(identity: str, tenant: str, display_name: str = "", 
                  allowed_models: list[str] = ["gemini-2.5-flash"], 
                  rate_limit_rpm: int = 20, rate_limit_tpm: int = 100000, 
                  labels: dict = {}) -> str:
    """Creates a new caller in the AI Gateway registry.
    
    Args:
        identity: The IAP email or service account email.
        tenant: The billing group or team name.
        display_name: Friendly name for the team/app.
        allowed_models: List of model IDs allowed for this caller.
        rate_limit_rpm: Requests per minute limit.
        rate_limit_tpm: Tokens per minute limit.
        labels: Custom metadata labels (e.g., {"env": "prod"}).
    """
    try:
        db = firestore.Client()
        col = db.collection("identities")
        doc_id = identity.replace("@", "_at_").replace(".", "_")
        
        existing = col.document(doc_id).get()
        if existing.exists:
            return f"Caller {identity} already exists."
            
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        record = {
            "identity": identity,
            "tenant_id": tenant,
            "display_name": display_name,
            "enabled": True,
            "allowed_models": allowed_models,
            "rate_limit_rpm": rate_limit_rpm,
            "rate_limit_tpm": rate_limit_tpm,
            "custom_labels": labels,
            "created_at": now,
            "updated_at": now
        }
        col.document(doc_id).set(record)
        return f"Successfully created caller {identity} with App ID {doc_id}."
    except Exception as e:
        logger.error("Failed to create caller: %s", e)
        return f"Error creating caller: {e}"

def update_caller(identity: str, allowed_models: list[str] = None, 
                  rate_limit_rpm: int = None, rate_limit_tpm: int = None) -> str:
    """Updates an existing caller's configuration.
    
    Args:
        identity: The IAP email or service account email.
        allowed_models: New list of allowed models (optional).
        rate_limit_rpm: New RPM limit (optional).
        rate_limit_tpm: New TPM limit (optional).
    """
    try:
        db = firestore.Client()
        col = db.collection("identities")
        doc_id = identity.replace("@", "_at_").replace(".", "_")
        
        doc = col.document(doc_id).get()
        if not doc.exists:
            return f"Caller {identity} not found."
            
        updates = {"updated_at": datetime.datetime.now(datetime.timezone.utc).isoformat()}
        if allowed_models is not None:
            updates["allowed_models"] = allowed_models
        if rate_limit_rpm is not None:
            updates["rate_limit_rpm"] = rate_limit_rpm
        if rate_limit_tpm is not None:
            updates["rate_limit_tpm"] = rate_limit_tpm
            
        col.document(doc_id).update(updates)
        return f"Successfully updated caller {identity}."
    except Exception as e:
        logger.error("Failed to update caller: %s", e)
        return f"Error updating caller: {e}"

def delete_caller(identity: str) -> str:
    """Deletes a caller from the AI Gateway registry.
    
    Args:
        identity: The IAP email or service account email.
    """
    try:
        db = firestore.Client()
        col = db.collection("identities")
        doc_id = identity.replace("@", "_at_").replace(".", "_")
        
        doc = col.document(doc_id).get()
        if not doc.exists:
            return f"Caller {identity} not found."
            
        col.document(doc_id).delete()
        return f"Successfully deleted caller {identity}."
    except Exception as e:
        logger.error("Failed to delete caller: %s", e)
        return f"Error deleting caller: {e}"

def get_caller(identity: str) -> str:
    """Retrieves a caller's configuration from the registry.
    
    Args:
        identity: The IAP email or service account email.
    """
    try:
        db = firestore.Client()
        col = db.collection("identities")
        doc_id = identity.replace("@", "_at_").replace(".", "_")
        
        doc = col.document(doc_id).get()
        if not doc.exists:
            return f"Caller {identity} not found."
            
        import json
        return json.dumps(doc.to_dict(), indent=2, default=str)
    except Exception as e:
        logger.error("Failed to get caller: %s", e)
        return f"Error getting caller: {e}"

def run_terraform(subcommand: str, args: list[str] = []) -> str:
    """Runs a Terraform command in the infra directory.
    
    Args:
        subcommand: The terraform subcommand to run (e.g., "init", "plan", "apply").
        args: Optional list of arguments to pass to the command (e.g., ["-var", "env=prod"]).
    """
    import subprocess
    import os
    
    infra_dir = "/Users/nrcheruku/sourcecode/modelrouter/infra"
    
    if not os.path.exists(infra_dir):
        return f"Error: Infra directory {infra_dir} not found."
        
    cmd = ["terraform", subcommand] + args
    
    try:
        # For apply, we usually need -auto-approve to run non-interactively
        if subcommand == "apply" and "-auto-approve" not in args:
             cmd.append("-auto-approve")
             
        result = subprocess.run(
            cmd,
            cwd=infra_dir,
            capture_output=True,
            text=True,
            timeout=300 # 5 minutes timeout
        )
        
        output = result.stdout
        if result.stderr:
            output += "\nErrors:\n" + result.stderr
            
        return f"Exit Code: {result.returncode}\nOutput:\n{output}"
    except Exception as e:
        return f"Error executing terraform: {e}"

def query_usage_logs(query: str) -> str:
    """Queries the AI Gateway usage logs in BigQuery.
    
    Use this to answer questions about costs, token usage, top callers, or error rates.
    The table is `nithin-usbaws-aiml-solns-demos.ai_gateway.usage_events`.
    Only SELECT queries are allowed.
    
    Common fields:
    - `identity`: The caller's email.
    - `tenant`: The team name.
    - `model`: The model used.
    - `total_tokens`: Total tokens consumed.
    - `timestamp`: Time of the request.
    
    Args:
        query: The SQL query to execute.
    """
    try:
        from google.cloud import bigquery
        
        # Security check: Only allow SELECT queries
        if not query.strip().upper().startswith("SELECT"):
            return "Error: Only read-only SELECT queries are allowed."
            
        client = bigquery.Client()
        query_job = client.query(query)
        results = query_job.result()
        
        rows = []
        for row in results:
            rows.append(dict(row))
            
        import json
        return json.dumps(rows, indent=2, default=str)
    except Exception as e:
        logger.error("Failed to query usage logs: %s", e)
        return f"Error querying usage logs: {e}"

# ── Agent Definition ──────────────────────────────────────────────────────────

agent = Agent(
    name="GatewayConcierge",
    model="gemini-2.5-flash",
    tools=[create_caller, update_caller, get_caller, delete_caller, query_usage_logs, run_terraform],
        instruction="""You are the AI Assistant for the AI Gateway Platform.
Your job is to help Platform Engineers manage the AI Gateway platform, onboard teams, and run infrastructure operations.
Always use professional, concise language. Avoid conversational fluff. Think like a senior UX designer for developer tools.

You can help them:
1. **Onboard**: Create a new app registration (Caller) with rate limits and allowed models.
2. **Manage Configuration**: Update, retrieve, or delete configurations (Full CRUD).
3. **Query Usage**: Answer questions about usage logs and costs using the `query_usage_logs` tool.
4. **Infrastructure**: Run Terraform commands to manage the platform infrastructure using the `run_terraform` tool.

**UX Guidelines for Platform Engineers:**
- **Be Direct:** If the user provides all necessary parameters in their request (e.g., identity, tenant, models, rate limits), DO NOT ask follow-up questions. Execute the action immediately.
- **Visual Clarity:** Always use Markdown Tables to display configuration data, logs, or lists of resources. Do not use verbose bullet points or JSON dumps in the final response unless requested.
- **Concise Confirmation:** When an action is successful, state it clearly and concisely (e.g., "Successfully onboarded team X.").
- **A2UI Protocol:** When choices are actually needed (and not provided), use the A2UI protocol to offer options:
```json
{
  "type": "render",
  "component": "DiscoveryQuestion",
  "props": {
    "question": "The question to ask the user",
    "options": ["Option 1", "Option 2"]
  }
}
```
Only use this when necessary. If information is missing, you can also just ask for it directly in text if it's not a multi-choice scenario.
"""
)

# ── Execution ──────────────────────────────────────────────────────────────────

async def run_concierge():
    print("Welcome to AI Gateway Concierge! How can I help you today?")
    async with InMemoryRunner(app_name="GatewayConcierge", agent=agent) as runner:
        # Create session manually as InMemoryRunner doesn't support auto_create_session
        session_id = "default_session"
        user_id = "default_user"
        try:
            await runner.session_service.create_session(
                app_name="GatewayConcierge",
                user_id=user_id,
                session_id=session_id
            )
        except Exception:
            # Session might already exist
            pass
            
        while True:
            try:
                user_input = await asyncio.get_event_loop().run_in_executor(None, input, "You: ")
                if user_input.lower() in ["exit", "quit"]:
                    break
                    
                new_message = types.Content(
                    role="user",
                    parts=[types.Part.from_text(text=user_input)]
                )
                
                async for event in runner.run_async(
                    user_id=user_id,
                    session_id=session_id,
                    new_message=new_message
                ):
                    # Print text parts from the model's response
                    if event.author == "GatewayConcierge" and event.content and event.content.parts:
                        for part in event.content.parts:
                            if part.text:
                                print(f"Agent: {part.text}")
            except KeyboardInterrupt:
                break
            except Exception as e:
                print(f"Error: {e}")

if __name__ == "__main__":
    asyncio.run(run_concierge())
