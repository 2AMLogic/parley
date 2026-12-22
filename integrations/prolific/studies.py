"""Builders for study settings and the site-entry contract with Prolific."""

from __future__ import annotations

import secrets
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote_plus, urlencode, urlsplit

from integrations.prolific.models import Submission

ENTRY_PLACEHOLDERS = ("PROLIFIC_PID", "STUDY_ID", "SESSION_ID")
COMPLETION_URL = "https://app.prolific.com/submissions/complete"
MANUALLY_REVIEW: Mapping[str, Any] = {"action": "MANUALLY_REVIEW"}
AUTOMATICALLY_APPROVE: Mapping[str, Any] = {"action": "AUTOMATICALLY_APPROVE"}
_COMPOSITE_OPERATORS = ("and", "or")


def entry_url(site_url: str, params: Sequence[str] = ENTRY_PLACEHOLDERS) -> str:
    """Add the Prolific placeholders to the site's entry URL."""
    parts = urlsplit(site_url)
    if parts.scheme != "https" or not parts.hostname:
        raise ValueError(f"site_url must be an absolute https URL, got {site_url!r}")
    placeholders = "&".join(f"{name}={_entry_placeholder(name)}" for name in params)
    query = "&".join(part for part in (parts.query, placeholders) if part)
    url = parts._replace(query=query).geturl()
    if invalid := required_entry_placeholders(url, params):
        raise ValueError(f"Duplicate or invalid Prolific query parameters for {', '.join(invalid)}")
    return url


def required_entry_placeholders(
    url: str, params: Sequence[str] = ENTRY_PLACEHOLDERS
) -> tuple[str, ...]:
    """Return parameters that lack exactly one matching Prolific placeholder in the query."""
    values: dict[str, list[str]] = {}
    for parameter in urlsplit(url).query.split("&"):
        key, _, value = parameter.partition("=")
        # Decode keys to catch encoded duplicates, but keep Prolific's template syntax literal.
        values.setdefault(unquote_plus(key), []).append(value)
    return tuple(name for name in params if values.get(name) != [_entry_placeholder(name)])


def _entry_placeholder(name: str) -> str:
    return f"{{{{%{name}%}}}}"


def completion_redirect_url(code: str) -> str:
    """The URL the site sends a participant to, with the code their session ended with."""
    if not code:
        raise ValueError("A completion code is required")
    return f"{COMPLETION_URL}?{urlencode({'cc': code})}"


def select_filter(filter_id: str, selected_values: Iterable[str]) -> dict[str, Any]:
    values = list(selected_values)
    if not values:
        raise ValueError(f"Select filter {filter_id!r} needs at least one value")
    return {"filter_id": filter_id, "selected_values": values}


def range_filter(filter_id: str, *, lower: Any = None, upper: Any = None) -> dict[str, Any]:
    if lower is None and upper is None:
        raise ValueError(f"Range filter {filter_id!r} needs a lower or an upper bound")
    selected_range: dict[str, Any] = {}
    if lower is not None:
        selected_range["lower"] = lower
    if upper is not None:
        selected_range["upper"] = upper
    return {"filter_id": filter_id, "selected_range": selected_range}


def composite_filter(operator: str, *filters: Mapping[str, Any]) -> dict[str, Any]:
    if operator not in _COMPOSITE_OPERATORS:
        raise ValueError(
            f"Composite filter operator must be one of {_COMPOSITE_OPERATORS}, got {operator!r}"
        )
    if not filters:
        raise ValueError(f"Composite {operator!r} filter needs at least one child filter")
    return {"filter_id": operator, "selected_filters": [dict(item) for item in filters]}


def find_filter(catalog: Sequence[Mapping[str, Any]], filter_id: str) -> Mapping[str, Any]:
    """Return one filter from the catalogue returned by `list_filters`."""
    for entry in catalog:
        if entry.get("filter_id") == filter_id:
            return entry
    known = sorted(str(entry.get("filter_id")) for entry in catalog)
    raise KeyError(f"Prolific offers no filter {filter_id!r} to this account; available: {known}")


def choice_ids_for_labels(
    catalog: Sequence[Mapping[str, Any]], filter_id: str, labels: Iterable[str]
) -> list[str]:
    """Map labels such as "Spanish" to Prolific's choice ids, in the order the labels are given."""
    choices = find_filter(catalog, filter_id).get("choices") or {}
    wanted: dict[str, str] = {}
    for label in labels:
        wanted.setdefault(str(label).strip().casefold(), str(label))
    ids = {key: None for key in wanted}
    for choice_id, label in choices.items():
        key = str(label).strip().casefold()
        if key in ids:
            ids[key] = str(choice_id)
    missing = [wanted[key] for key, choice_id in ids.items() if choice_id is None]
    if missing:
        available = sorted(str(label) for label in choices.values())
        raise KeyError(
            f"Filter {filter_id!r} has no choice labelled {missing}; available: {available}"
        )
    return [choice_id for choice_id in ids.values() if choice_id is not None]


@dataclass(frozen=True)
class CompletionCode:
    """One completion code of a study and the actions Prolific takes when it is entered."""

    code: str | None = None
    code_type: str = "COMPLETED"
    actions: Sequence[Mapping[str, Any] | str] = (MANUALLY_REVIEW,)

    def __post_init__(self) -> None:
        if not self.code:
            object.__setattr__(self, "code", secrets.token_hex(6).upper())
        object.__setattr__(
            self,
            "actions",
            tuple(
                {"action": action} if isinstance(action, str) else dict(action)
                for action in self.actions
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "code_type": self.code_type,
            "actions": [dict(action) for action in self.actions],
        }

    @staticmethod
    def check_unique(codes: Sequence[CompletionCode]) -> None:
        seen: set[str] = set()
        for item in codes:
            if item.code in seen:
                raise ValueError(f"Completion code {item.code!r} is used twice in the same study")
            seen.add(item.code)


def verify_entry(submission: Submission, prolific_pid: str, study_id: str) -> bool:
    """Whether a submission read from Prolific matches the entry parameters the site received."""
    return (
        submission.status == "ACTIVE"
        and submission.participant_id == prolific_pid
        and submission.study_id == study_id
    )
