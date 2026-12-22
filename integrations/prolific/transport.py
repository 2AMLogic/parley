"""HTTP transport for the Prolific client: the real one, and a replay-only one for tests."""

from __future__ import annotations

import http.client
import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple, Protocol
from urllib.parse import parse_qs, urlsplit

from integrations.prolific.errors import TransportError

MAX_RETRY_AFTER_SECONDS = 30.0
RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})
JSON_CONTENT_TYPE = "application/json"


@dataclass(frozen=True)
class Response:
    status: int
    headers: Mapping[str, str]
    body: bytes

    def json(self) -> Any:
        return json.loads(self.body)


class Transport(Protocol):
    def request(
        self, method: str, url: str, headers: Mapping[str, str], body: bytes | None = None
    ) -> Response: ...


class SentRequest(NamedTuple):
    method: str
    url: str
    headers: Mapping[str, str]
    body: bytes | None

    @property
    def json(self) -> Any:
        return json.loads(self.body) if self.body is not None else None


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def http_error_302(self, req, fp, code, msg, headers) -> None:
        # Let urllib raise an HTTPError with the original response.
        return None

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


class UrllibTransport:
    """Sends requests with urllib. Only GET is retried, because repeating a write can pay twice."""

    def __init__(
        self,
        *,
        timeout: float = 30.0,
        max_retries: int = 2,
        backoff_seconds: float = 0.5,
        sleep: Callable[[float], None] = time.sleep,
        opener: Callable[..., Any] | None = None,
    ) -> None:
        self._timeout = timeout
        self._max_retries = max_retries
        self._backoff_seconds = backoff_seconds
        self._sleep = sleep
        self._opener = (
            opener if opener is not None else urllib.request.build_opener(_NoRedirectHandler()).open
        )

    def request(
        self, method: str, url: str, headers: Mapping[str, str], body: bytes | None = None
    ) -> Response:
        request = urllib.request.Request(url, data=body, headers=dict(headers), method=method)
        attempt = 0
        while True:
            try:
                response = self._send(request)
            except (
                urllib.error.URLError,
                TimeoutError,
                ConnectionError,
                http.client.HTTPException,
            ) as err:
                if method != "GET" or attempt >= self._max_retries:
                    raise TransportError(
                        f"Prolific API request failed: {method} {url}: {err}"
                    ) from err
                self._sleep(self._backoff_seconds * 2**attempt)
                attempt += 1
                continue
            if (
                method == "GET"
                and response.status in RETRYABLE_STATUSES
                and attempt < self._max_retries
            ):
                self._sleep(self._delay(response, attempt))
                attempt += 1
                continue
            return response

    def _send(self, request: urllib.request.Request) -> Response:
        try:
            response = self._opener(request, timeout=self._timeout)
        except urllib.error.HTTPError as err:
            response = err
        try:
            status = int(getattr(response, "status", None) or response.code)
            return Response(status, dict(response.headers.items()), response.read())
        finally:
            close = getattr(response, "close", None)
            if close is not None:
                close()

    def _delay(self, response: Response, attempt: int) -> float:
        delay = self._backoff_seconds * 2**attempt
        retry_after = _header(response.headers, "Retry-After")
        if retry_after is not None:
            try:
                delay = max(delay, float(retry_after))
            except ValueError:
                pass
        return min(delay, MAX_RETRY_AFTER_SECONDS)


def _header(headers: Mapping[str, str], name: str) -> str | None:
    for key, value in headers.items():
        if key.lower() == name.lower():
            return value
    return None


class NoRecordingFound(AssertionError):
    """A test made a request that no recorded interaction matches."""


class RecordedTransport:
    """Replays recorded interactions. It has no network code, so a miss can only fail."""

    def __init__(self, interactions: Sequence[Mapping[str, Any]]) -> None:
        self._interactions = list(interactions)
        self._consumed: set[int] = set()
        self.requests: list[SentRequest] = []

    @classmethod
    def load(cls, path: Path | str) -> RecordedTransport:
        with Path(path).open(encoding="utf-8") as handle:
            return cls(json.load(handle)["interactions"])

    @property
    def consumed(self) -> list[str]:
        return [
            str(self._interactions[index].get("name", index)) for index in sorted(self._consumed)
        ]

    def request(
        self, method: str, url: str, headers: Mapping[str, str], body: bytes | None = None
    ) -> Response:
        parts = urlsplit(url)
        payload = json.loads(body) if body else None
        index = self._find(
            method, parts.path, parse_qs(parts.query, keep_blank_values=True), payload
        )
        self.requests.append(SentRequest(method, url, headers, body))
        self._consumed.add(index)
        return _recorded_response(self._interactions[index]["response"])

    def _find(self, method: str, path: str, query: Mapping[str, list[str]], payload: Any) -> int:
        for index, interaction in enumerate(self._interactions):
            if index in self._consumed:
                continue
            request = interaction["request"]
            if request["method"] != method or request["path"] != path:
                continue
            if _recorded_query(request.get("query", {})) != query:
                continue
            if "json" in request and request["json"] != payload:
                continue
            return index
        raise NoRecordingFound(self._describe_miss(method, path, payload))

    def _describe_miss(self, method: str, path: str, payload: Any) -> str:
        open_requests = [
            interaction["request"]
            for index, interaction in enumerate(self._interactions)
            if index not in self._consumed
        ]
        same_target = [request for request in open_requests if request["path"] == path]
        hint = ""
        if same_target:
            hint = (
                f"; {len(same_target)} recording(s) exist for this path but not for this method, "
                f"query or body (sent body: {payload!r})"
            )
        available = ", ".join(f"{r['method']} {r['path']}" for r in open_requests) or "none"
        return (
            f"No recorded interaction for {method} {path}{hint}. Unconsumed recordings: {available}"
        )


def _recorded_query(recorded: Mapping[str, Any]) -> dict[str, list[str]]:
    return {
        key: list(value) if isinstance(value, (list, tuple)) else [str(value)]
        for key, value in recorded.items()
    }


def _recorded_response(spec: Mapping[str, Any]) -> Response:
    if "json" in spec:
        body = json.dumps(spec["json"]).encode("utf-8")
    else:
        body = str(spec.get("text", "")).encode("utf-8")
    headers = spec.get("headers", {"Content-Type": JSON_CONTENT_TYPE})
    return Response(int(spec["status"]), headers, body)
