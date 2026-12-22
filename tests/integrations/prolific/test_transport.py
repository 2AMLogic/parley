import io
import json
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from urllib.response import addinfourl

import pytest

from integrations.prolific.transport import (
    NoRecordingFound,
    RecordedTransport,
    Response,
    TransportError,
    UrllibTransport,
)

CASSETTE_DIR = Path(__file__).parent / "cassettes"
BASE = "https://api.prolific.com/api/v1"
AUTH = {"Authorization": "Token test-token-not-a-secret"}


class FakeResponse:
    def __init__(self, status, body=b"{}", content_type="application/json"):
        self.status = status
        self.code = status
        headers = Message()
        headers["Content-Type"] = content_type
        self.headers = headers
        self._body = io.BytesIO(body)

    def read(self, *args):
        return self._body.read()


class FakeOpener:
    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    def __call__(self, request, timeout=None):
        self.calls.append((request, timeout))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def http_error(status, body=b"", retry_after=None):
    headers = Message()
    if retry_after is not None:
        headers["Retry-After"] = str(retry_after)
    return urllib.error.HTTPError(
        "https://api.prolific.com/x", status, "error", headers, io.BytesIO(body)
    )


def recorded(*interactions):
    return RecordedTransport(
        [
            {
                "name": f"interaction {index}",
                "request": request,
                "response": {"status": 200, "json": {"n": index}},
            }
            for index, request in enumerate(interactions)
        ]
    )


def test_recorded_transport_replays_matching_interactions_in_order():
    transport = recorded(
        {"method": "GET", "path": "/api/v1/a/", "query": {}},
        {"method": "GET", "path": "/api/v1/a/", "query": {}},
        {"method": "POST", "path": "/api/v1/b/", "query": {}, "json": {"x": 1}},
    )

    first = transport.request("GET", f"{BASE}/a/", AUTH)
    second = transport.request("GET", f"{BASE}/a/", AUTH)
    third = transport.request("POST", f"{BASE}/b/", AUTH, json.dumps({"x": 1}).encode())

    assert [response.status for response in (first, second, third)] == [200, 200, 200]
    assert [json.loads(response.body) for response in (first, second, third)] == [
        {"n": 0},
        {"n": 1},
        {"n": 2},
    ]
    assert first.headers["Content-Type"] == "application/json"


def test_recorded_transport_needs_the_recorded_body():
    transport = recorded({"method": "POST", "path": "/api/v1/b/", "query": {}, "json": {"x": 1}})

    with pytest.raises(NoRecordingFound) as info:
        transport.request("POST", f"{BASE}/b/", AUTH, json.dumps({"x": 2}).encode())

    assert "x" in str(info.value)


def test_recorded_transport_ignores_query_parameter_order():
    transport = recorded(
        {"method": "GET", "path": "/api/v1/a/", "query": {"page": "1", "study": "s"}}
    )

    response = transport.request("GET", f"{BASE}/a/?study=s&page=1", AUTH)

    assert response.status == 200


def test_recorded_transport_refuses_an_unrecorded_request():
    transport = recorded({"method": "GET", "path": "/api/v1/a/", "query": {}})

    with pytest.raises(NoRecordingFound) as info:
        transport.request("DELETE", f"{BASE}/zzz/", AUTH)

    message = str(info.value)
    assert "DELETE /api/v1/zzz/" in message
    assert "GET /api/v1/a/" in message


def test_load_reads_a_cassette_file():
    transport = RecordedTransport.load(CASSETTE_DIR / "studies.json")

    response = transport.request("GET", f"{BASE}/users/me/", AUTH)

    assert response.status == 200
    assert json.loads(response.body)["email"] == "researcher@example.com"


def test_urllib_transport_sends_the_method_headers_body_and_timeout():
    opener = FakeOpener(FakeResponse(201, b'{"id": "s1"}'))
    transport = UrllibTransport(timeout=7.5, opener=opener)

    response = transport.request(
        "POST",
        f"{BASE}/studies/",
        AUTH | {"Content-Type": "application/json"},
        b'{"name": "n"}',
    )

    assert response == Response(201, {"Content-Type": "application/json"}, b'{"id": "s1"}')
    request, timeout = opener.calls[0]
    assert request.get_method() == "POST"
    assert request.full_url == f"{BASE}/studies/"
    assert request.get_header("Authorization") == "Token test-token-not-a-secret"
    assert request.get_header("Content-type") == "application/json"
    assert request.data == b'{"name": "n"}'
    assert timeout == 7.5


def test_urllib_transport_turns_an_http_error_into_a_response():
    opener = FakeOpener(http_error(400, b'{"detail": "bad"}'))

    response = UrllibTransport(opener=opener).request("GET", f"{BASE}/users/me/", AUTH)

    assert response.status == 400
    assert response.body == b'{"detail": "bad"}'


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
@pytest.mark.parametrize(("method", "body"), [("GET", None), ("POST", b"{}")])
@pytest.mark.parametrize("location", ["/new-path", "https://redirect.example/new-path"])
def test_default_urllib_transport_refuses_redirects(monkeypatch, status, method, body, location):
    url = f"{BASE}/studies/"
    requests = []
    sleeps = []

    def respond(self, request):
        assert not requests, "A redirect must not send a second request"
        requests.append(request)
        headers = Message()
        headers["Location"] = location
        response = addinfourl(io.BytesIO(b"redirect"), headers, url, status)
        response.msg = "Redirect"
        return response

    monkeypatch.setattr(urllib.request.HTTPSHandler, "https_open", respond)
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {})
    transport = UrllibTransport(sleep=sleeps.append)

    response = transport.request(method, url, AUTH, body)

    assert response == Response(status, {"Location": location}, b"redirect")
    assert len(requests) == 1
    assert requests[0].get_method() == method
    assert requests[0].data == body
    assert sleeps == []


def test_a_rate_limited_get_waits_for_retry_after_and_tries_again():
    sleeps = []
    opener = FakeOpener(http_error(429, retry_after=2), FakeResponse(200, b'{"ok": true}'))
    transport = UrllibTransport(opener=opener, sleep=sleeps.append)

    response = transport.request("GET", f"{BASE}/users/me/", AUTH)

    assert response.status == 200
    assert len(opener.calls) == 2
    assert sleeps == [2.0]


def test_a_server_error_on_get_is_retried_only_up_to_the_limit():
    sleeps = []
    opener = FakeOpener(FakeResponse(500), FakeResponse(500), FakeResponse(500), FakeResponse(200))
    transport = UrllibTransport(
        opener=opener, max_retries=2, backoff_seconds=0.5, sleep=sleeps.append
    )

    response = transport.request("GET", f"{BASE}/users/me/", AUTH)

    assert response.status == 500
    assert len(opener.calls) == 3
    assert sleeps == [0.5, 1.0]


@pytest.mark.parametrize("status", [429, 500, 502, 503])
def test_a_write_is_never_retried(status):
    sleeps = []
    opener = FakeOpener(http_error(status, retry_after=1), FakeResponse(200))
    transport = UrllibTransport(opener=opener, sleep=sleeps.append)

    response = transport.request("POST", f"{BASE}/submissions/x/transition/", AUTH, b"{}")

    assert response.status == status
    assert len(opener.calls) == 1
    assert sleeps == []


def test_a_network_error_on_get_is_retried_and_then_reported():
    sleeps = []
    opener = FakeOpener(
        urllib.error.URLError("connection reset"),
        urllib.error.URLError("connection reset"),
        urllib.error.URLError("connection reset"),
    )
    transport = UrllibTransport(opener=opener, max_retries=2, sleep=sleeps.append)

    with pytest.raises(TransportError, match="connection reset"):
        transport.request("GET", f"{BASE}/users/me/", AUTH)

    assert len(opener.calls) == 3


def test_a_network_error_on_a_write_is_reported_at_once():
    opener = FakeOpener(urllib.error.URLError("connection reset"), FakeResponse(200))

    with pytest.raises(TransportError):
        UrllibTransport(opener=opener).request(
            "POST", f"{BASE}/submissions/x/transition/", AUTH, b"{}"
        )

    assert len(opener.calls) == 1
