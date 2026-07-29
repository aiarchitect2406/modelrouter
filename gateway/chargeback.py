"""Cloud Logging chargeback events with configurable custom billing labels.

Each LLM request produces one structured log entry in `ai-gateway-chargeback`.
Platform teams configure BigQuery export and log-based metrics in Terraform to
build per-tenant, per-model, and per-cost-center billing dashboards.

Custom labels (from the Firestore identity registry) are flattened into the log
entry so they appear as queryable first-class fields in Cloud Logging and BigQuery.

GCP billing connection:
    The custom_labels in each identity record (e.g. cost_center, team, env)
    correspond to GCP billing labels / resource labels. Platform teams configure
    BigQuery export of these logs and query by cost_center to produce per-team
    billing reports — without any additional billing infrastructure.
"""

import logging
import os
import time
import uuid
from typing import Any

from google.cloud import logging as cloud_logging
from google.cloud.logging import Resource

logger = logging.getLogger(__name__)

_LOG_NAME = "ai-gateway-chargeback"


class ChargebackLogger:
    """Writes structured chargeback events to Cloud Logging."""

    def __init__(self):
        project = os.environ.get("VERTEX_PROJECT", "")
        self._client = cloud_logging.Client(project=project)
        self._cloud_logger = self._client.logger(_LOG_NAME)
        self._project = project
        self._region = os.environ.get("VERTEX_REGION", "us-central1")

    def log(
        self,
        tenant_id: str,
        identity: str,
        model: str,
        intent: str,
        usage: Any,
        custom_labels: dict,
    ) -> None:
        """Write a chargeback event to Cloud Logging.

        Args:
            tenant_id: Tenant/team identifier from the identity registry.
            identity: IAP caller email (user or service account).
            model: Gateway model ID (e.g. "gemini-3.6-flash").
            intent: Classified intent or "EXPLICIT" for direct model requests.
            usage: GenAI SDK usage_metadata with token counts.
            custom_labels: Platform-defined key-value pairs from the identity
                           registry (e.g. {"cost_center": "CC-001", "team": "search"}).
                           These map to GCP billing labels and appear as queryable
                           fields in the BigQuery usage_events table.
        """
        if isinstance(usage, dict):
            input_tokens = usage.get("prompt_tokens", 0)
            output_tokens = usage.get("completion_tokens", 0)
            total_tokens = usage.get("total_tokens", 0)
        else:
            input_tokens = getattr(usage, "prompt_token_count", 0) or 0
            output_tokens = getattr(usage, "candidates_token_count", 0) or 0
            total_tokens = getattr(usage, "total_token_count", 0) or 0

        entry = {
            "log_name": _LOG_NAME,
            "tenant_id": tenant_id,
            "identity": identity,
            "model": model,
            "intent": intent,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": total_tokens,
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "request_id": str(uuid.uuid4()),
        }
        # Merge platform-defined custom labels at the top level so they appear
        # as first-class fields in Cloud Logging and BigQuery.
        # Example: {"cost_center": "CC-001", "team": "search", "env": "prod"}
        entry.update(custom_labels)

        try:
            resource = Resource(
                type="cloud_run_revision",
                labels={
                    "project_id": self._project,
                    "location": self._region,
                    "service_name": "ai-gateway",
                    "revision_name": os.environ.get("K_REVISION", ""),
                },
            )
            self._cloud_logger.log_struct(entry, resource=resource, severity="INFO")
        except Exception as exc:
            # Never block the response on a logging failure
            logger.error("Chargeback logging failed: %s", exc)
