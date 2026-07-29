"""conftest.py — stub GCP client modules for local unit tests.

Unit tests import the gateway modules directly, which would otherwise construct
Firestore / Cloud Logging / Model Armor clients at import time and need real
credentials and network access. Stub them before imports happen.
"""

import sys
import types
from unittest.mock import MagicMock


def _mod(name: str, **attrs) -> types.ModuleType:
    m = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(m, k, v)
    return m


# Google Cloud stubs (avoid needing real credentials / network at import time)
_firestore_mod        = _mod("google.cloud.firestore", Client=MagicMock())
_logging_mod          = _mod("google.cloud.logging",  Client=MagicMock(), Resource=MagicMock())
_storage_mod          = _mod("google.cloud.storage",  Client=MagicMock())
_modelarmor_v1_mod    = _mod(
    "google.cloud.modelarmor_v1",
    ModelArmorClient=MagicMock(),
    SanitizeUserPromptRequest=MagicMock(),
    SanitizeModelResponseRequest=MagicMock(),
    DataItem=MagicMock(),
)
_api_core_options_mod = _mod("google.api_core.client_options", ClientOptions=MagicMock())

STUBS: dict[str, types.ModuleType] = {
    "google.cloud.firestore":         _firestore_mod,
    "google.cloud.logging":           _logging_mod,
    "google.cloud.storage":           _storage_mod,
    "google.cloud.modelarmor_v1":     _modelarmor_v1_mod,
    "google.api_core.client_options": _api_core_options_mod,
}

for _name, _mod_obj in STUBS.items():
    sys.modules.setdefault(_name, _mod_obj)
