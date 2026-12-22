"""Errors raised by the Prolific client."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any


class ProlificError(Exception):
    """Base class for every error raised by the Prolific client."""


class MissingTokenError(ProlificError):
    """No API token was given and the environment variable is unset."""


class TransportError(ProlificError):
    """The request could not be completed, even after the retries allowed for it."""


class ApiError(ProlificError):
    """Prolific answered with an error status."""

    def __init__(
        self,
        status: int,
        *,
        title: str = "",
        detail: Any = None,
        error_code: int | None = None,
        raw: Any = None,
    ) -> None:
        super().__init__(status, title, detail, error_code)
        self.status = status
        self.title = title
        self.detail = detail
        self.error_code = error_code
        self.raw = raw

    def __str__(self) -> str:
        parts = [f"Prolific API returned HTTP {self.status}"]
        if self.title:
            parts.append(self.title)
        detail = format_detail(self.detail)
        if detail:
            parts.append(detail)
        if len(parts) == 1:
            parts.append(repr(self.raw)[:200])
        return ": ".join(parts)


class ValidationError(ApiError):
    """Prolific rejected the request (HTTP 400)."""


class AuthenticationError(ApiError):
    """The token is missing, invalid or not allowed to use the endpoint (HTTP 401, 403)."""


class NotFoundError(ApiError):
    """No resource has that id (HTTP 404)."""


class RateLimitError(ApiError):
    """The account's request rate limit was hit (HTTP 429)."""


class BonusPaymentError(ProlificError):
    """A bonus was set up but paying it did not succeed."""

    def __init__(self, bulk_bonus_id: str, cause: BaseException) -> None:
        super().__init__(
            f"Paying bulk bonus {bulk_bonus_id} did not succeed ({cause}). Prolific's pay "
            f"endpoint is not idempotent: check bulk bonus {bulk_bonus_id} in the Prolific "
            "dashboard before doing anything else, and do not set the same bonuses up again."
        )
        self.bulk_bonus_id = bulk_bonus_id


_STATUS_CLASSES: dict[int, type[ApiError]] = {
    400: ValidationError,
    401: AuthenticationError,
    403: AuthenticationError,
    404: NotFoundError,
    429: RateLimitError,
}


def format_detail(detail: Any) -> str:
    if detail is None:
        return ""
    if isinstance(detail, Mapping):
        return "; ".join(f"{key}: {format_detail(value)}" for key, value in detail.items())
    if isinstance(detail, (list, tuple)):
        return "; ".join(format_detail(item) for item in detail)
    return str(detail)


def api_error(status: int, body: bytes) -> ApiError:
    """Build the error for a non-2xx response from Prolific's two documented error shapes."""
    try:
        payload = json.loads(body) if body else None
    except ValueError:
        payload = None
    fields: Mapping[str, Any] = {}
    if isinstance(payload, Mapping):
        fields = payload["error"] if isinstance(payload.get("error"), Mapping) else payload
    reported_status = fields.get("status")
    return _STATUS_CLASSES.get(status, ApiError)(
        int(reported_status) if isinstance(reported_status, int) else status,
        title=str(fields["title"]) if "title" in fields else "",
        detail=fields.get("detail"),
        error_code=fields["error_code"] if isinstance(fields.get("error_code"), int) else None,
        raw=payload if payload is not None else body.decode("utf-8", "replace"),
    )
