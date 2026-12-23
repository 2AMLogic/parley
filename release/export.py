"""Read the export Worker's routes with its credential.

The Worker serves three read-only routes behind ``Authorization: Bearer <token>``: the index, one
session's export and one track's normalised audio (``site/README.md``, "Dataset export"). The
credential goes to that Worker alone: over HTTPS, or over plain HTTP to this machine only, and never
after a redirect.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

Transport = Callable[[str, dict[str, str]], tuple[int, bytes]]
TIMEOUT = 300  # seconds: a normalised track of a long session is a large file
SESSION = re.compile(r"SE[0-9]{4}")
TRACK = re.compile(r"T[0-9]{4}")


class ExportError(Exception):
    """The export Worker could not be read."""


class Refused(ExportError):
    """The export Worker refused the credential."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is refused: following one would hand the credential to another address."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ExportError(f"{req.full_url} answers with a redirect to {newurl}; not followed")


_opener = urllib.request.build_opener(NoRedirect)


def fetch(url: str, headers: dict[str, str], timeout: float = TIMEOUT) -> tuple[int, bytes]:
    """``(status, body)`` of ``url``, read once."""
    try:
        with _opener.open(
            urllib.request.Request(url, headers=headers), timeout=timeout
        ) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, b""


def origin(endpoint: str) -> str:
    """``endpoint`` as the origin the credential may be sent to."""
    parts = urllib.parse.urlsplit(endpoint)
    local = parts.hostname in ("127.0.0.1", "::1", "localhost")
    if (
        parts.scheme not in (("https", "http") if local else ("https",))
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
    ):
        raise ExportError(
            f"{endpoint!r} is not the origin of an export Worker; write https://<host>"
        )
    return endpoint.rstrip("/")


class Export:
    """The export Worker at ``endpoint``, read with ``token`` through ``transport``."""

    def __init__(self, endpoint: str, token: str, transport: Transport | None = None):
        self.origin = origin(endpoint)
        self._headers = {"Authorization": "Bearer " + token}
        self._transport: Transport = transport or fetch

    def _read(self, path: str) -> bytes | None:
        """The body of a route, ``None`` when the Worker serves nothing there."""
        try:
            status, body = self._transport(self.origin + path, self._headers)
        except OSError as error:
            raise ExportError(
                f"cannot reach {path} on {self.origin}: {error.strerror or error}"
            ) from error
        if status == 200:
            return body
        if status == 404:
            return None
        if status == 403:
            raise Refused(f"the export Worker at {self.origin} refused the credential")
        raise ExportError(f"GET {path} on {self.origin} returned {status}")

    def index(self) -> dict[str, Any]:
        """The exportable speakers and the sessions the Worker offers."""
        body = self._read("/export")
        if body is None:
            raise ExportError(f"{self.origin} does not serve /export")
        return json.loads(body)

    def session(self, sid: str) -> dict[str, Any] | None:
        """What the Worker serves for one session, or ``None`` when it is not exportable."""
        if not SESSION.fullmatch(sid):
            raise ValueError(f"{sid!r} is not a session id")
        body = self._read(f"/export/{sid}")
        return None if body is None else json.loads(body)

    def audio(self, sid: str, track: str) -> bytes | None:
        """The normalised track ``track`` of a session, or ``None`` when it is not served."""
        if not SESSION.fullmatch(sid) or not TRACK.fullmatch(track):
            raise ValueError(f"{sid!r}/{track!r} is not a track of a session")
        return self._read(f"/export/{sid}/{track}.flac")
