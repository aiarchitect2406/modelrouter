"""E2E test configuration and shared fixtures.

E2E tests require a deployed gateway and a test identity provisioned in Firestore.
Set the following environment variables before running:

    GATEWAY_URL         - ALB URL (e.g. https://gateway.my-company.com)
    TEST_IAP_TOKEN      - Valid IAP bearer token for the test identity
    TEST_TENANT_ID      - Tenant ID of the test identity in Firestore
    GCP_PROJECT         - GCP project ID (for log verification)

Run:
    pytest tests/e2e/ -v --timeout=60
"""

import os
import pytest
import requests


@pytest.fixture(scope="session")
def gateway_url() -> str:
    url = os.environ.get("GATEWAY_URL", "")
    if not url:
        pytest.skip("GATEWAY_URL not set — skipping e2e tests")
    return url.rstrip("/")


@pytest.fixture(scope="session")
def iap_token() -> str:
    token = os.environ.get("TEST_IAP_TOKEN", "")
    if not token:
        pytest.skip("TEST_IAP_TOKEN not set — skipping e2e tests")
    return token


@pytest.fixture(scope="session")
def valid_headers(iap_token) -> dict:
    """Headers with a valid IAP assertion for an authorized test identity."""
    return {
        "x-goog-iap-jwt-assertion": iap_token,
        "Content-Type": "application/json",
    }


@pytest.fixture(scope="session")
def http() -> requests.Session:
    session = requests.Session()
    session.verify = True
    return session


CHAT_ENDPOINT = "/v1/chat/completions"
