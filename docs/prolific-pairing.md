# Pairing two Prolific participants for one session

**Status:** proposal. Issue #20 asks for a proposal before the lobby, completion codes and payout are built. Of
section 2, the entry check and the redirect to a clean URL run on the contributor Worker
([Prolific participants](../site/README.md#prolific-participants)). The microphone check and the lobby are not built.
The only API calls are the ones the client in [`prolific.md`](prolific.md) offers.

## The problem

A Parley session is two people in a live call for about 15 minutes (#6), usually one Spanish-first and one
English-first speaker. Prolific sends people one at a time, whenever each one chooses to start the study, and nothing
in Prolific makes two of them arrive together. The design has to answer two questions: how two compatible people are
matched, and what a person is owed when no partner turns up.

## What Prolific gives us

From Prolific's API documentation, checked on 2026-12-22:

- A participant reaches the site with `PROLIFIC_PID`, `STUDY_ID` and `SESSION_ID` in the URL. `SESSION_ID` is the
  submission id used to approve or reject.
- A study has one reward, one number of places and one set of filters (first language, country and so on).
- A submission goes from RESERVED to ACTIVE, then to AWAITING REVIEW and on to APPROVED or REJECTED. It becomes
  TIMED-OUT after the study's `maximum_allowed_time`.
- Each completion code carries actions. Two matter here: `MANUALLY_REVIEW` and `AUTOMATICALLY_APPROVE`. Paying a
  different amount for a code exists only on some workspaces, so this design does not rely on it.
- A transition cannot be undone. An automatically approved submission stays approved.
- Prolific approves any submission still awaiting review 21 days after completion, and penalises participants who are
  rejected.
- An active study can be paused and resumed. Pausing stops new recruitment; people already taking part can finish.

## Proposal: two mirrored studies and a lobby

### 1. Two studies, one per first language

"Parley conversation (Spanish first language)" and "Parley conversation (English first language)" are two drafts that
differ only in their first-language filter. Each has the same number of places, N, so at most N sessions can come out
of them. A same-language session type needs one study with an even number of places.

Two studies, because Prolific's pool is uneven and the scarcer language decides how many sessions happen. With
separate studies Parley recruits each side at its own rate. A single study cannot do that (see the alternatives).

`estimated_completion_time` covers the whole visit (wait, session, upload), so that the reward per hour is honest.
`maximum_allowed_time` leaves room for a second wait.

### 2. Entering the site

1. The server checks the three URL parameters against `GET /api/v1/submissions/{SESSION_ID}/`: the submission is
   ACTIVE, its participant is `PROLIFIC_PID` and its study is `STUDY_ID` (`verify_entry` in the client). For a study
   created with `is_external_study_url_secure`, it also checks Prolific's signature on the URL. A mismatch ends the
   visit with an explanation and nothing else. The site does not check that signature yet. It relies on the read
   from Prolific's API, and the client does not create signed-URL studies.
2. The server stores the link between `PROLIFIC_PID` and the contributor in the identity store (#5), then redirects
   to a clean URL. From there the site uses its own contributor and session ids. The Prolific id goes into no cookie,
   log line or page.
3. Eligibility and consent (#5), then the microphone check (#6). Only then does the person join the lobby.

### 3. The lobby

Each study has a queue. When both queues have someone, the two who have waited longest become a session (#6) and the
call starts.

### 4. Waiting without a partner

After a wait of W minutes (proposal: 10, which is also how long Prolific holds a place by default) the person chooses
to wait once more or to finish. Finishing without a partner shows the `NO_PARTNER` code, which Prolific approves
automatically. The study's reward therefore has to be fair for "waited 10 minutes, did not record" as well as for a
full session.

Someone who closes the tab instead leaves a submission that times out unpaid. Parley knows from the lobby how long
the person waited and can send them the `NO_PARTNER` code if they waited in good faith.

### 5. A partner who leaves

If one of the two drops out of the call and does not come back within three minutes, the other can finish with the
`PARTNER_LEFT` code. That code leaves the submission for review, so Parley can approve it with the full reward and add
a bonus for the time recorded, going by the ingest result. The person who left gets nothing, unless they return within
`maximum_allowed_time` and complete a session.

Requeueing is offered only before any recording is uploaded. "Wait for another partner" puts the person back in the
lobby under the same wait cap.

### 6. Completion codes on each study

| Parley outcome | `code_type` | Action | Given to | Paid |
|---|---|---|---|---|
| `COMPLETED` | `COMPLETED` | `MANUALLY_REVIEW` | finished a session | after the ingest checks (#7), within 21 days |
| `PARTNER_LEFT` | `OTHER` | `MANUALLY_REVIEW` | partner left | after review, plus any bonus |
| `NO_PARTNER` | `OTHER` | `AUTOMATICALLY_APPROVE` | waited out the cap with no partner | at once, the full reward |
| `NO_CONSENT` | `NO_CONSENT` | `REQUEST_RETURN` (to decide) | declined consent before recording | nothing |

The site resolves `PARTNER_LEFT` with `study.completion_code("OTHER", action="MANUALLY_REVIEW")` and
`NO_PARTNER` with `study.completion_code("OTHER", action="AUTOMATICALLY_APPROVE")`. Each lookup must match exactly
one code on the study.

The client generates a different value for every code of every study, because anyone who learns an automatically
approved code can type it. The consent row is a question for the operator, not a recommendation: the terms and the
consent wording are theirs (`CLAUDE.md`, rule 5).

### 7. Keeping the queues balanced

Every `NO_PARTNER` payout is a full reward for no recording, so the two queues should stay close in length. A small
job, built on this client, watches both lobby queues. When one has two more people waiting than the other, it pauses
that study with `pause_study`; when the gap closes, `resume_study` opens it again. People already in keep going. A
static alternative is `submissions_config.max_concurrent_submissions`, which caps how many people can be reserved or
active in a study at once.

### 8. Review and payout

A daily job lists the submissions awaiting review for each study, resolves each `SESSION_ID` to a session through the
identity store and reads the ingest verdict (#7). A clean session is approved. A flagged one goes to a reviewer
(#10). A rejection is for a participant at fault only, with a message of at least 100 characters and a category.
Anything older than 18 days is escalated, because Prolific pays it at 21 regardless. Each decision is written to the
payout records (#13) as a payment made outside Parley, so the two ledgers agree.

## Where the Prolific id may live

Only in the identity store (#5), beside the contributor record. It never enters session metadata (#2), dataset files,
logs, test cassettes or git. The client has no method for Prolific's demographic exports on purpose.

## Alternatives considered

- **One study with an "or" filter.** Simpler to run, but the mix of arrivals is whatever the pool gives, so the
  abundant language waits and is paid for waiting. It may be enough for a first trial; measure the no-partner rate
  before deciding.
- **Fixed appointment times.** Participants take studies when they want to. An appointment holds nobody, and the
  punctual would wait for the absent.
- **A bonus for waiting, after a voluntary return.** It relies on the person returning the submission themselves, and
  Prolific does not say whether a bonus can be paid after a return. The automatically approved code costs the same
  and asks nothing of the participant.
- **A different amount for waiting.** Prolific's fixed screen-out reward and dynamic payment do this, but only on some
  workspaces. Worth asking Prolific for; not relied on here.

## Questions for the operator

1. Two mirrored studies, or one study to start?
2. The reward, and the wait cap W (proposal: 10 minutes, with one repeat allowed).
3. Is the full reward acceptable for a 10-minute wait with no partner, or should Parley ask Prolific for the fixed
   screen-out feature first?
4. What happens to a participant who declines consent?

## What building it needs

Site entry is built. The lobby belongs to the session work (#6). Review and payout belong to ingest (#7) and the
payout records (#13). The last three do not exist yet, which is why the rest is a proposal and not code. The API
calls they need are in `integrations/prolific/`.
