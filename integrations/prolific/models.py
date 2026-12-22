"""Typed views of the objects the Prolific API returns."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


def normalise_status(value: object) -> str:
    """Spell a status the way Prolific accepts it in queries: upper case, underscores."""
    return str(value).strip().upper().replace(" ", "_") if value is not None else ""


class _ProlificEnum(str, Enum):
    @classmethod
    def parse(cls, value: str | _ProlificEnum) -> str:
        text = normalise_status(getattr(value, "value", value))
        if text not in {member.value for member in cls}:
            expected = sorted(member.value for member in cls)
            raise ValueError(f"Unknown {cls.__name__} {value!r}; expected one of {expected}")
        return text


class SubmissionStatus(_ProlificEnum):
    RESERVED = "RESERVED"
    ACTIVE = "ACTIVE"
    TIMED_OUT = "TIMED-OUT"
    AWAITING_REVIEW = "AWAITING_REVIEW"
    APPROVED = "APPROVED"
    RETURNED = "RETURNED"
    REJECTED = "REJECTED"
    SCREENED_OUT = "SCREENED_OUT"
    PARTIALLY_APPROVED = "PARTIALLY_APPROVED"
    UNKNOWN = "UNKNOWN"


class RejectionCategory(_ProlificEnum):
    TOO_QUICKLY = "TOO_QUICKLY"
    TOO_SLOWLY = "TOO_SLOWLY"
    FAILED_INSTRUCTIONS = "FAILED_INSTRUCTIONS"
    INCOMP_LONGITUDINAL = "INCOMP_LONGITUDINAL"
    FAILED_CHECK = "FAILED_CHECK"
    LOW_EFFORT = "LOW_EFFORT"
    MALINGERING = "MALINGERING"
    NO_CODE = "NO_CODE"
    BAD_CODE = "BAD_CODE"
    NO_DATA = "NO_DATA"
    UNSUPP_DEVICE = "UNSUPP_DEVICE"
    OTHER = "OTHER"


class StudyAction(_ProlificEnum):
    PUBLISH = "PUBLISH"
    SCHEDULE_PUBLISH = "SCHEDULE_PUBLISH"
    CANCEL_PUBLISH = "CANCEL_PUBLISH"
    PAUSE = "PAUSE"
    START = "START"
    STOP = "STOP"


@dataclass(frozen=True)
class Study:
    id: str
    name: str
    description: str
    external_study_url: str
    prolific_id_option: str
    total_available_places: float
    estimated_completion_time: int
    reward: float
    status: str
    internal_name: str | None = None
    maximum_allowed_time: float | None = None
    completion_codes: tuple[Mapping[str, Any], ...] = ()
    filters: tuple[Mapping[str, Any], ...] = ()
    device_compatibility: tuple[str, ...] = ()
    peripheral_requirements: tuple[str, ...] = ()
    project: str | None = None
    study_labels: tuple[str, ...] = ()
    minimum_reward_per_hour: float | None = None
    is_ready_to_publish: bool | None = None
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Study:
        return cls(
            id=data["id"],
            name=data["name"],
            description=data.get("description", ""),
            external_study_url=data["external_study_url"],
            prolific_id_option=data["prolific_id_option"],
            total_available_places=data["total_available_places"],
            estimated_completion_time=data["estimated_completion_time"],
            reward=data["reward"],
            status=normalise_status(data.get("status")),
            internal_name=data.get("internal_name"),
            maximum_allowed_time=data.get("maximum_allowed_time"),
            completion_codes=tuple(data.get("completion_codes") or ()),
            filters=tuple(data.get("filters") or ()),
            device_compatibility=tuple(data.get("device_compatibility") or ()),
            peripheral_requirements=tuple(data.get("peripheral_requirements") or ()),
            project=data.get("project"),
            study_labels=tuple(data.get("study_labels") or ()),
            minimum_reward_per_hour=data.get("minimum_reward_per_hour"),
            is_ready_to_publish=data.get("is_ready_to_publish"),
            raw=data,
        )

    def completion_code(self, code_type: str = "COMPLETED", *, action: str | None = None) -> str:
        """Return the unique code of this type with the given action, if specified."""
        matches = [
            str(entry["code"])
            for entry in self.completion_codes
            if entry.get("code_type") == code_type
            and entry.get("code")
            and (
                action is None
                or any(item.get("action") == action for item in (entry.get("actions") or ()))
            )
        ]
        if len(matches) == 1:
            return matches[0]
        criteria = f"type {code_type!r}"
        if action is not None:
            criteria += f" and action {action!r}"
        if not matches:
            raise KeyError(f"Study {self.id} has no completion code with {criteria}")
        raise ValueError(f"Study {self.id} has multiple completion codes with {criteria}")


@dataclass(frozen=True)
class Submission:
    id: str
    participant_id: str
    status: str
    started_at: str
    study_id: str | None = None
    completed_at: str | None = None
    entered_code: str | None = None
    payment_status: str | None = None
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Submission:
        payment = data.get("payment_info") or {}
        return cls(
            id=data["id"],
            participant_id=data.get("participant") or data.get("participant_id") or "",
            status=normalise_status(data.get("status")),
            started_at=data.get("started_at", ""),
            study_id=data.get("study_id"),
            completed_at=data.get("completed_at"),
            entered_code=data.get("entered_code", data.get("study_code")),
            payment_status=payment.get("status"),
            raw=data,
        )


@dataclass(frozen=True)
class BulkBonus:
    id: str
    total_amount: float
    study: str | None = None
    amount: float | None = None
    fees: float | None = None
    vat: float | None = None

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> BulkBonus:
        return cls(
            id=data["id"],
            total_amount=data["total_amount"],
            study=data.get("study"),
            amount=data.get("amount"),
            fees=data.get("fees"),
            vat=data.get("vat"),
        )


@dataclass(frozen=True)
class TestStudy:
    study_id: str
    study_url: str

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> TestStudy:
        return cls(study_id=data["study_id"], study_url=data["study_url"])
