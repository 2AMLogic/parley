# Prolific integration

`integrations/prolific/` is a small Python client for the researcher API that Prolific documents at
<https://docs.prolific.com/api-reference>. It creates and publishes studies, reads and reviews submissions, and pays
bonuses. It uses only the Python standard library (Python 3.10 or later).

The endpoint shapes were taken from Prolific's API reference and its OpenAPI definition on 2026-12-22. Nothing has
been run against a live account yet: no token is available to the build hosts, so every test replays fixtures written
from the documentation (see [Tests](#tests)).

Pairing two participants into one session is a design proposal in [`prolific-pairing.md`](prolific-pairing.md); it has
not been built or approved.

## The token

The client reads `PROLIFIC_API_TOKEN` from the environment, or takes `ProlificClient(token=...)`. The token has full
permission over the Prolific account and no expiry date, so it stays out of git, out of logs and out of the browser.
Only server-side code uses this client. The site's visitors never see it.

The contributor Worker holds the same token as a secret, so that it can check a participant's study entry against the
submission. It makes one read for each entry link opened and nothing else. See
[Prolific participants](../site/README.md#prolific-participants).

## Create and publish a study

```python
from integrations.prolific import (
    ProlificClient,
    choice_ids_for_labels,
    entry_url,
    select_filter,
)

client = ProlificClient()

catalog = client.list_filters()
spanish = choice_ids_for_labels(catalog, "first_language", ["Spanish"])

study = client.create_draft_study(
    name="Parley conversation (Spanish first language)",
    description="<the operator's study description>",
    external_study_url=entry_url("https://parley.example/enter"),
    total_available_places=10,
    estimated_completion_time=30,  # minutes, including the wait for a partner
    reward=300,  # cents of the account currency
    filters=[select_filter("first_language", spanish)],
    peripheral_requirements=["audio", "microphone"],
    device_compatibility=["desktop"],
)
estimated_cost = client.study_cost(study.id, is_projected=True)
```

- `reward` is in cents. `study.minimum_reward_per_hour` is the lowest reward per hour Prolific would accept for this
  study; Prolific refuses a study below it.
- `entry_url` adds the three placeholders Prolific fills in (`PROLIFIC_PID`, `STUDY_ID`, `SESSION_ID`) to the URL
  query. For studies that collect IDs via URL parameters, each key must occur exactly once with its own placeholder.
- Filter ids and choice ids belong to the account's catalogue, so they are looked up with `list_filters` and
  `choice_ids_for_labels`, never hard-coded.
- Without `completion_codes`, the study gets one random `COMPLETED` code that leaves every submission for Parley to
  review. `study.completion_code("COMPLETED")` returns the code to show a participant at the end of a session. A code
  with an `AUTOMATICALLY_APPROVE` action pays without review, so its value must not be guessable: let the client
  generate it.
- `pause_study`, `resume_study` and `stop_study` change an active study. Prolific makes a stopped study active again
  only after its number of places is increased.
- `study_cost(study.id, is_projected=True)` estimates the full study cost before launch.
  `study_cost(study.id)` returns the costs incurred so far.

After reviewing `estimated_cost`, publish with `client.publish_study(study.id)`.

The site sends a finished participant to `completion_redirect_url(code)`.

## Review submissions

```python
from integrations.prolific import SubmissionStatus

for submission in client.list_submissions(study.id, status=SubmissionStatus.AWAITING_REVIEW):
    if passed_ingest(submission.id):  # Parley's ingest lookup (#7)
        client.approve(submission.id)
    else:
        queue_for_review(submission.id)  # Parley's reviewer handoff (#10)
```

- `SESSION_ID` in the entry URL is the submission id. Use it to look up the session and to approve or reject.
- Prolific approves any submission that is still awaiting review 21 days after completion. A review that must
  wait for ingest checks has to finish before that.
- The reviewer resolves flagged submissions before the auto-approval deadline. For a Parley-side failure, approve
  the submission and exclude the track at ingest. Use `client.reject` only when the reviewer confirms a
  participant-attributable reason, and include a category and a message of at least 100 characters.
- `bulk_approve` approves many submissions in one request, which avoids the account's limit of 10 requests per second.

## Pay bonuses

```python
from decimal import Decimal

bonus = client.pay_bonuses(study.id, {submission.participant_id: Decimal("1.50")})
```

Bonuses go to participant ids or submission ids that took part in the study. Amounts are in major units of the study
currency: `1.50` is one and a half, `30` is thirty. Prolific recommends at most 200 per request.

Paying has two steps, and `pay_bonuses` does both: `create_bonus_payments` stages the bonuses, then
`pay_bonus_payments` pays them. **Prolific's pay endpoint is not idempotent: every repeat pays the participants
again.** The client never retries it. If paying fails, it raises `BonusPaymentError` with the staged bonus id; check
that id in the Prolific dashboard before doing anything else, and do not stage the same bonuses twice.

## Try a study without spending credits

Prolific's test-study feature publishes a draft to test participants only. The workspace must have the feature
enabled, which Prolific says is currently done by its support on request.

```python
participant_id = client.create_test_participant("name+prolific@example.com")  # never used with Prolific before
test_study = client.create_test_study(study.id)  # the draft must still be unpublished
print(test_study.study_url)
```

The full end-to-end run is listed under [Before first use](#before-first-use).

## Retries and errors

- Only `GET` requests are retried (rate limit, server errors, network errors), with a wait that honours
  `Retry-After`. A write is never repeated automatically.
- The default transport refuses redirects for every API call and returns the original status to the client.
- Approving and rejecting are safe to repeat: Prolific ignores a transition it has already applied.
- Every error is a `ProlificError`. An error status is an `ApiError` with `.status`, `.title`, `.detail` and
  `.error_code`, or one of its subclasses `ValidationError`, `AuthenticationError`, `NotFoundError` and
  `RateLimitError`.

## Not in the client, on purpose

Prolific can also download demographic data and a credential-usage report for a study. The client has no method for
either, so a Prolific id or demographic export cannot reach Parley's files through it. Messages and webhooks are not
wrapped either; add them when a feature needs them.

## Tests

```bash
uv venv .venv
uv pip install --python .venv/bin/python --group dev -e .
.venv/bin/python -m pytest tests/integrations/prolific
```

The tests make no network calls. A fixture blocks sockets for every test, and the tests send requests through
`RecordedTransport`, which replays the JSON cassettes in `tests/integrations/prolific/cassettes/` and has no network
code at all. A request that no cassette records, or whose body differs from the recorded one, fails the test. That
makes each cassette a check on what the client sends as well as on how it reads the reply.

The cassettes are **not live recordings**. They were written from Prolific's published examples and schemas, and
every id, amount and URL in them is invented. When a token is available, replace them with real recordings in the
same format. Before committing a recording, remove the `Authorization` header and replace every participant id, email
and demographic field with an invented one. Prolific ids are personal data and do not belong in git.

To add a test, add an interaction to a cassette (`name`, `request` with `method`, `path`, `query` and `json`, and
`response` with `status` and `json` or `text`), then call the client through the matching fixture in `conftest.py`.

Run `ruff format` and `ruff check` on the changed files before committing.

## Before first use

These are the three checks issue #20 asks for. All three are still open and belong to the operator.

1. **Terms.** Confirm that Prolific's researcher terms and participant consent rules allow collecting voice
   recordings and publishing them openly under CC-BY 4.0, including commercial use by others, and quote the terms on
   the issue. Prolific's API reference includes a study example marked "participant recording", which suggests
   Prolific has a recording-consent setting for studies; check it in the terms.
2. **Text for participants.** The consent screen and the study description that tell participants their voice will be
   published under CC-BY 4.0. The wording comes from the operator (`CLAUDE.md`, rule 5), and the study's
   `description` field is where it goes.
3. **Fees and minimum pay.** Record Prolific's current fee and minimum hourly reward for the cost model. The API
   applies them at publish time. Check `study.minimum_reward_per_hour` on the draft for the floor. Before publishing,
   use `client.study_cost(study.id, is_projected=True)` to record the estimated rewards, fees and tax. The default
   `client.study_cost(study.id)` reports incurred costs.

The end-to-end test with Prolific's test-study feature is also still due. It needs the token, the workspace feature,
an email address that has never had a Prolific account, and a deployed site:

1. `ProlificClient().me()` answers with the researcher's account.
2. Create a draft study that points at the staging site, create a test participant, and create the test study from the
   draft.
3. Reset the test participant's password on Prolific's site, sign in as that participant in a private window, take the
   study from the test study URL, and finish a session on the staging site.
4. The site shows the completion code. `list_submissions(test_study.study_id)` shows the submission awaiting review.
5. Approve it and read `payment_info` on the submission.
