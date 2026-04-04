"""Cloud Logging chargeback events with ISV-configurable custom labels.

Each LLM request produces one structured log entry in `isv-gateway-chargeback`.
ISVs configure BigQuery export and log-based metrics in Terraform to build
per-tenant, per-model, and per-cost-center billing dashboards.

Custom labels (from Firestore identity registry) are flattened into the log
entry so they appear as queryable fields in Cloud Logging and BigQuery.
"""

import logging
import os
import time
import uuid
from typing import Any

from google.cloud import logging as cloud_logging
from google.cloud.logging import Resource

logger = logging.getLogger(__name__)

_LOG_NAME = "isv-gateway-chargeback"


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
            tenant_id: ISV tenant identifier from the identity registry.
            identity: IAP email / service-account email of the caller.
            model: Gateway model ID (e.g. "gemini-2.5-pro").
            intent: Classified intent or "EXPLICIT" for direct model requests.
            usage: GenAI SDK usage_metadata object with token counts.
            custom_labels: ISV-defined key-value pairs from identity registry
                           (e.g. {"env": "prod", "cost_center": "CC-001"}).
        """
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
        # Merge ISV-defined custom labels into the top-level entry so they
        # are queryable as first-class fields in Cloud Logging and BigQuery.
        entry.update(custom_labels)

        try:
            resource = Resource(
                type="cloud_run_revision",
                labels={
                    "project_id": self._project,
                    "location": self._region,
                    "service_name": "isv-gateway",
                    "revision_name": os.environ.get("K_REVISION", ""),
                },
            )
            self._cloud_logger.log_struct(entry, resource=resource, severity="INFO")
        except Exception as exc:
            # Log locally but never block the response on a logging failure
            logger.error("Chargeback logging failed: %s", exc)
