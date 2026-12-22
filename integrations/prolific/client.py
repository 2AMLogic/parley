"""Client for the researcher API Prolific documents at https://docs.prolific.com/api-reference."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator, Mapping, Sequence
from decimal import Decimal, InvalidOperation
from itertools import islice
from typing import Any
from urllib.parse import urlencode

from integrations.prolific.errors import (
    BonusPaymentError,
    MissingTokenError,
    ProlificError,
    api_error,
)
from integrations.prolific.models import (
    BulkBonus,
    RejectionCategory,
    Study,
    StudyAction,
    Submission,
    SubmissionStatus,
    TestStudy,
)
from integrations.prolific.studies import CompletionCode, required_entry_placeholders
from integrations.prolific.transport import Response, Transport, UrllibTransport

DEFAULT_BASE_URL = "https://api.prolific.com/api/v1"
TOKEN_ENV_VAR = "PROLIFIC_API_TOKEN"
DEFAULT_TIMEOUT_SECONDS = 30.0
USER_AGENT = "parley-prolific-client/0"
MIN_REJECTION_MESSAGE_LENGTH = 100
MAX_BONUSES_PER_REQUEST = 200
_RECIPIENT_ID = re.compile(r"[A-Za-z0-9_-]+")


class ProlificClient:
    def __init__(
        self,
        token: str | None = None,
        *,
        transport: Transport | None = None,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self._token = _resolve_token(token, os.environ if env is None else env)
        self._transport = transport if transport is not None else UrllibTransport(timeout=timeout)
        self._base_url = base_url.rstrip("/")

    def __repr__(self) -> str:
        return f"{type(self).__name__}(base_url={self._base_url!r})"

    def me(self) -> dict[str, Any]:
        return dict(self._call("GET", "/users/me/"))

    def get_study(self, study_id: str) -> Study:
        return Study.from_dict(self._call("GET", f"/studies/{study_id}/"))

    def create_draft_study(
        self,
        *,
        name: str,
        description: str,
        external_study_url: str,
        total_available_places: int,
        estimated_completion_time: int,
        reward: float,
        prolific_id_option: str = "url_parameters",
        completion_codes: Sequence[CompletionCode] | None = None,
        filters: Sequence[Mapping[str, Any]] | None = None,
        peripheral_requirements: Sequence[str] | None = None,
        device_compatibility: Sequence[str] | None = None,
        maximum_allowed_time: float | None = None,
        internal_name: str | None = None,
        project: str | None = None,
    ) -> Study:
        """Create an unpublished study. `reward` is in the account currency's cents."""
        _require_positive(total_available_places, "total_available_places")
        if (
            isinstance(estimated_completion_time, bool)
            or not isinstance(estimated_completion_time, int)
            or estimated_completion_time < 1
        ):
            raise ValueError(
                "estimated_completion_time must be a whole number of minutes, "
                f"got {estimated_completion_time!r}"
            )
        _require_positive(reward, "reward")
        if prolific_id_option == "url_parameters":
            invalid = required_entry_placeholders(external_study_url)
            if invalid:
                raise ValueError(
                    "external_study_url must carry exactly one matching Prolific query "
                    f"placeholder for {', '.join(invalid)}"
                )
        codes = list(completion_codes) if completion_codes is not None else [CompletionCode()]
        CompletionCode.check_unique(codes)
        body: dict[str, Any] = {
            "name": name,
            "description": description,
            "external_study_url": external_study_url,
            "prolific_id_option": prolific_id_option,
            "total_available_places": total_available_places,
            "estimated_completion_time": estimated_completion_time,
            "reward": reward,
            "completion_codes": [code.to_dict() for code in codes],
        }
        optional: dict[str, Any] = {
            "internal_name": internal_name,
            "maximum_allowed_time": _optional_positive(
                maximum_allowed_time, "maximum_allowed_time"
            ),
            "filters": list(filters) if filters is not None else None,
            "peripheral_requirements": list(peripheral_requirements)
            if peripheral_requirements is not None
            else None,
            "device_compatibility": list(device_compatibility)
            if device_compatibility is not None
            else None,
            "project": project,
        }
        body.update({key: value for key, value in optional.items() if value is not None})
        return Study.from_dict(self._call("POST", "/studies/", json_body=body))

    def transition_study(
        self, study_id: str, action: str | StudyAction, *, publish_at: str | None = None
    ) -> Study:
        name = StudyAction.parse(action)
        body: dict[str, Any] = {"action": name}
        if name == StudyAction.SCHEDULE_PUBLISH.value:
            if not publish_at:
                raise ValueError("SCHEDULE_PUBLISH needs publish_at as an ISO 8601 datetime")
            body["publish_at"] = publish_at
        elif publish_at is not None:
            raise ValueError("publish_at is only used by SCHEDULE_PUBLISH")
        return Study.from_dict(
            self._call("POST", f"/studies/{study_id}/transition/", json_body=body)
        )

    def publish_study(self, study_id: str) -> Study:
        return self.transition_study(study_id, StudyAction.PUBLISH)

    def schedule_study(self, study_id: str, *, publish_at: str) -> Study:
        return self.transition_study(study_id, StudyAction.SCHEDULE_PUBLISH, publish_at=publish_at)

    def pause_study(self, study_id: str) -> Study:
        return self.transition_study(study_id, StudyAction.PAUSE)

    def resume_study(self, study_id: str) -> Study:
        return self.transition_study(study_id, StudyAction.START)

    def stop_study(self, study_id: str) -> Study:
        return self.transition_study(study_id, StudyAction.STOP)

    def study_cost(self, study_id: str, *, is_projected: bool = False) -> dict[str, Any]:
        """Return incurred costs by default, or an estimate for the full study."""
        query = {"is_projected": "true"} if is_projected else None
        return dict(self._call("GET", f"/studies/{study_id}/cost/", query=query))

    def create_test_participant(self, email: str) -> str:
        payload = self._call("POST", "/researchers/participants/", json_body={"email": email})
        return str(payload["participant_id"])

    def create_test_study(self, study_id: str) -> TestStudy:
        return TestStudy.from_dict(self._call("POST", f"/studies/{study_id}/test-study"))

    def list_study_submissions(
        self, study_id: str, *, ordering: str | None = None
    ) -> list[Submission]:
        query = {"ordering": ordering} if ordering else None
        payload = self._call("GET", f"/studies/{study_id}/submissions/", query=query)
        return [Submission.from_dict(item) for item in payload["results"]]

    def iter_submissions(
        self,
        study_id: str,
        *,
        status: str | SubmissionStatus | None = None,
        page_size: int = 50,
    ) -> Iterator[Submission]:
        query: dict[str, Any] = {"study": study_id, "page_size": page_size}
        if status is not None:
            query["status"] = SubmissionStatus.parse(status)
        page = 1
        while True:
            results = self._call("GET", "/submissions/", query=query | {"page": page})["results"]
            yield from (Submission.from_dict(item) for item in results)
            if len(results) < page_size:
                return
            page += 1

    def list_submissions(
        self,
        study_id: str,
        *,
        status: str | SubmissionStatus | None = None,
        page_size: int = 50,
        limit: int | None = None,
    ) -> list[Submission]:
        return list(
            islice(self.iter_submissions(study_id, status=status, page_size=page_size), limit)
        )

    def get_submission(self, submission_id: str) -> Submission:
        return Submission.from_dict(self._call("GET", f"/submissions/{submission_id}/"))

    def transition_submission(self, submission_id: str, action: str, **fields: Any) -> Submission:
        """Apply a documented transition; Prolific ignores a repeat of one it already applied."""
        return Submission.from_dict(
            self._call(
                "POST",
                f"/submissions/{submission_id}/transition/",
                json_body={"action": action} | fields,
            )
        )

    def approve(self, submission_id: str) -> Submission:
        return self.transition_submission(submission_id, "APPROVE")

    def reject(
        self, submission_id: str, *, message: str, category: str | RejectionCategory
    ) -> Submission:
        if len(message) < MIN_REJECTION_MESSAGE_LENGTH:
            raise ValueError(
                f"Prolific requires a rejection message of at least {MIN_REJECTION_MESSAGE_LENGTH} "
                f"characters; got {len(message)}"
            )
        return self.transition_submission(
            submission_id,
            "REJECT",
            message=message,
            rejection_category=RejectionCategory.parse(category),
        )

    def bulk_approve(self, submission_ids: Sequence[str]) -> str:
        if not submission_ids:
            raise ValueError("bulk_approve needs at least one submission id")
        reply = self._call(
            "POST", "/submissions/bulk-approve/", json_body={"submission_ids": list(submission_ids)}
        )
        return str(reply)

    def list_filters(self, *, workspace_id: str | None = None) -> list[dict[str, Any]]:
        query = {"workspace_id": workspace_id} if workspace_id else None
        return [dict(item) for item in self._call("GET", "/filters/", query=query)["results"]]

    def create_bonus_payments(self, study_id: str, bonuses: Mapping[str, Any]) -> BulkBonus:
        """Stage bonuses without paying them. Amounts are major units of the study currency."""
        csv_lines = []
        if not bonuses:
            raise ValueError("create_bonus_payments needs at least one bonus")
        if len(bonuses) > MAX_BONUSES_PER_REQUEST:
            raise ValueError(
                f"Prolific recommends at most {MAX_BONUSES_PER_REQUEST} bonuses per request; "
                f"got {len(bonuses)}"
            )
        for recipient, amount in bonuses.items():
            if not _RECIPIENT_ID.fullmatch(recipient or ""):
                raise ValueError(
                    f"Bonus recipient {recipient!r} must be a single participant or submission id"
                )
            csv_lines.append(f"{recipient},{_bonus_amount(amount)}")
        payload = self._call(
            "POST",
            "/submissions/bonus-payments/",
            json_body={"study_id": study_id, "csv_bonuses": "\n".join(csv_lines)},
        )
        return BulkBonus.from_dict(payload)

    def pay_bonus_payments(self, bulk_bonus_id: str) -> str:
        """Pay a staged bonus. Prolific pays again on each repeat, so this call is never retried."""
        return str(self._call("POST", f"/bulk-bonus-payments/{bulk_bonus_id}/pay/"))

    def pay_bonuses(self, study_id: str, bonuses: Mapping[str, Any]) -> BulkBonus:
        bonus = self.create_bonus_payments(study_id, bonuses)
        try:
            self.pay_bonus_payments(bonus.id)
        except ProlificError as err:
            raise BonusPaymentError(bonus.id, err) from err
        return bonus

    def _call(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, Any] | None = None,
        json_body: Mapping[str, Any] | None = None,
    ) -> Any:
        url = self._base_url + path
        if query:
            url += "?" + urlencode(query)
        headers = {
            "Authorization": f"Token {self._token}",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        }
        body = None
        if json_body is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
        response = self._transport.request(method, url, headers, body)
        if not 200 <= response.status < 300:
            raise api_error(response.status, response.body)
        return _decode(response)


def _resolve_token(token: str | None, env: Mapping[str, str]) -> str:
    value = token if token is not None else env.get(TOKEN_ENV_VAR)
    if value is None or not value.strip():
        raise MissingTokenError(f"No Prolific API token: pass token= or set {TOKEN_ENV_VAR}")
    return value.strip()


def _require_positive(value: Any, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise ValueError(f"{name} must be greater than 0, got {value!r}")


def _optional_positive(value: Any, name: str) -> Any:
    if value is not None:
        _require_positive(value, name)
    return value


def _bonus_amount(amount: Any) -> str:
    if isinstance(amount, bool):
        raise ValueError(f"Bonus amount {amount!r} is not a decimal number")
    try:
        value = Decimal(str(amount).strip())
    except InvalidOperation:
        raise ValueError(f"Bonus amount {amount!r} is not a decimal number") from None
    if not value.is_finite() or value <= 0:
        raise ValueError(f"Bonus amount must be greater than 0, got {amount!r}")
    if -value.as_tuple().exponent > 2:
        raise ValueError(
            f"Bonus amount {amount!r} has more than two decimal places; amounts are in major units "
            "of the study currency, so 1.50 means 1.50, not 150 cents"
        )
    return f"{value:.2f}"


def _decode(response: Response) -> Any:
    if not response.body:
        return None
    try:
        return json.loads(response.body)
    except ValueError:
        return response.body.decode("utf-8", "replace")
