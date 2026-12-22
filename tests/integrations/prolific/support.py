import json
from pathlib import Path

from integrations.prolific import ProlificClient
from integrations.prolific.studies import CompletionCode
from integrations.prolific.transport import RecordedTransport, Response

TOKEN = "test-token-not-a-secret"
STUDY_ID = "60d9aadeb86739de712faee0"
CASSETTE_DIR = Path(__file__).parent / "cassettes"
ENTRY_URL = (
    "https://parley.example/enter"
    "?PROLIFIC_PID={{%PROLIFIC_PID%}}&STUDY_ID={{%STUDY_ID%}}&SESSION_ID={{%SESSION_ID%}}"
)


class Request:
    def __init__(self, method, url, headers, body):
        self.method = method
        self.url = url
        self.headers = dict(headers)
        self.body = body

    @property
    def json(self):
        return json.loads(self.body) if self.body is not None else None


class StubTransport:
    def __init__(self, *responses):
        self.requests = []
        self._responses = list(responses)

    def request(self, method, url, headers, body=None):
        self.requests.append(Request(method, url, headers, body))
        if not self._responses:
            raise AssertionError(f"No stubbed response left for {method} {url}")
        return self._responses.pop(0)


def json_response(status, payload):
    return Response(status, {"Content-Type": "application/json"}, json.dumps(payload).encode())


def make_client(cassette_name):
    transport = RecordedTransport.load(CASSETTE_DIR / f"{cassette_name}.json")
    return ProlificClient(TOKEN, transport=transport), transport


def draft_study_kwargs():
    return {
        "name": "Parley conversation (English first language)",
        "description": "Placeholder study description supplied by the operator.",
        "external_study_url": ENTRY_URL,
        "total_available_places": 10,
        "estimated_completion_time": 30,
        "reward": 300,
        "internal_name": "parley-en-2026-12",
        "maximum_allowed_time": 75,
        "completion_codes": [
            CompletionCode("PARLEYCOMPLETED", "COMPLETED", actions=["MANUALLY_REVIEW"]),
            CompletionCode("PARLEYNOPARTNER", "OTHER", actions=["AUTOMATICALLY_APPROVE"]),
        ],
        "filters": [
            {"filter_id": "first_language", "selected_values": ["e00000000000000000000001"]}
        ],
        "device_compatibility": ["desktop"],
        "peripheral_requirements": ["audio", "microphone"],
    }


def study_payload(**overrides):
    payload = {
        "id": STUDY_ID,
        "name": "Parley conversation",
        "description": "Placeholder study description supplied by the operator.",
        "external_study_url": ENTRY_URL,
        "prolific_id_option": "url_parameters",
        "total_available_places": 10,
        "estimated_completion_time": 30,
        "reward": 300,
        "status": "UNPUBLISHED",
    }
    payload.update(overrides)
    return payload
