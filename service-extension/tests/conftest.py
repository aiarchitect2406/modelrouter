"""conftest.py — stub gRPC proto and GCP client modules for local unit tests.

The service-extension Dockerfile generates protodef/ from the Envoy ext_proc
protos at build time (via buf). For unit tests we don't need the real protos
or GCP credentials — we stub the relevant modules before imports happen.
"""

import sys
import types
from unittest.mock import MagicMock


def _mod(name: str, **attrs) -> types.ModuleType:
    m = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(m, k, v)
    return m


# ── Fake proto objects used by _immediate_response() ─────────────────────────

class _FakeHttpStatus:
    def __init__(self, code=200):
        self.code = code

    def CopyFrom(self, other):
        self.code = other.code


class _FakeHeaderEntry:
    def __init__(self):
        self.header = MagicMock()
        self.header.key = ""
        self.header.value = ""


class _FakeRepeatedField:
    """Emulates a protobuf repeated field with an .add() method."""
    def __init__(self):
        self._items = []

    def add(self):
        e = _FakeHeaderEntry()
        self._items.append(e)
        return e

    def __iter__(self):
        return iter(self._items)

    def __len__(self):
        return len(self._items)


class _FakeHeaderMutation:
    def __init__(self):
        self.set_headers = _FakeRepeatedField()


class _FakeImmediateResponse:
    def __init__(self):
        self.status = _FakeHttpStatus()
        self.body = b""
        self.headers = _FakeHeaderMutation()


class _FakeProcessingResponse:
    def __init__(self, immediate_response=None):
        self.immediate_response = immediate_response or _FakeImmediateResponse()

    def HasField(self, name):
        return name == "immediate_response"


# ── CalloutServer stub ────────────────────────────────────────────────────────

class _CalloutServer:
    def __init__(self, *args, **kwargs):
        pass

    @classmethod
    def run(cls, port=8080):
        pass


# ── Build all stub modules ────────────────────────────────────────────────────

_ext_proc_pb2 = _mod(
    "envoy.service.ext_proc.v3.external_processor_pb2",
    ProcessingResponse=_FakeProcessingResponse,
    ImmediateResponse=_FakeImmediateResponse,
)
_http_status_pb2 = _mod(
    "envoy.type.v3.http_status_pb2",
    HttpStatus=_FakeHttpStatus,
)
_callout_server_mod = _mod(
    "extproc.service.callout_server",
    CalloutServer=_CalloutServer,
)
_callout_tools_mod = _mod(
    "extproc.service.callout_tools",
    add_header_mutation=MagicMock(return_value=MagicMock()),
)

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
    # envoy proto hierarchy
    "envoy":                                          _mod("envoy"),
    "envoy.service":                                  _mod("envoy.service"),
    "envoy.service.ext_proc":                         _mod("envoy.service.ext_proc"),
    "envoy.service.ext_proc.v3":                      _mod("envoy.service.ext_proc.v3"),
    "envoy.service.ext_proc.v3.external_processor_pb2": _ext_proc_pb2,
    "envoy.type":                                     _mod("envoy.type"),
    "envoy.type.v3":                                  _mod("envoy.type.v3"),
    "envoy.type.v3.http_status_pb2":                  _http_status_pb2,
    # extproc callout helpers
    "extproc":                                        _mod("extproc"),
    "extproc.service":                                _mod("extproc.service"),
    "extproc.service.callout_server":                 _callout_server_mod,
    "extproc.service.callout_tools":                  _callout_tools_mod,
    # Google Cloud clients
    "google.cloud.firestore":                         _firestore_mod,
    "google.cloud.logging":                           _logging_mod,
    "google.cloud.storage":                           _storage_mod,
    "google.cloud.modelarmor_v1":                     _modelarmor_v1_mod,
    "google.api_core.client_options":                 _api_core_options_mod,
}

for _name, _mod_obj in STUBS.items():
    sys.modules.setdefault(_name, _mod_obj)
