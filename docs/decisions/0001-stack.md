# 0001: Site stack, hosting and audio storage

**Status:** approved by the operator on 2026-12-21, in a comment on issue #1.
**Prices:** Cloudflare's published prices, checked on 2026-12-21. All amounts are US dollars.

The contribution site runs on Cloudflare Workers, keeps audio in Cloudflare R2, and keeps state in Cloudflare D1
with contributor identity in a separate database. People sign in with an email magic link. Speech-model jobs run
on GPU machines outside Cloudflare.

## Context

The contribution site needs four things before any site code lands. The site issues (#4–#7) build on them;
#5, #13 and #15 were waiting for this decision.

- Where the site and its API run.
- Object storage for audio. Audio never goes in git (`CLAUDE.md` rule 4). It needs encryption on the server,
  deletion per object so that a contributor can withdraw, and lifecycle rules.
- A database for sessions, speaker codes, tasks and review state. Contributor identity (name, email, payment
  details) is stored apart from speaker codes, so a dataset release can never be joined back to a person.
- Sign-in for contributors and reviewers.

## Decision

| Piece | Decision | Why |
|---|---|---|
| Site and API | Cloudflare Workers and Pages | The project already has deploy tooling for them, and the cost is low at this scale. |
| Audio storage | Cloudflare R2, encrypted on the server, one object per track | No egress fees for the open dataset; a withdrawal can delete each track. |
| Sessions, tasks, review state | Cloudflare D1 | Simple and cheap. |
| Contributor identity | A separate D1 database (or a separate store), never the one that holds speaker codes | A release can never be joined back to a person. |
| Sign-in | Email magic links | No passwords to store; no third-party accounts. |
| Transcription and training jobs | GPU on Lambda or AWS | Workers cannot run speech models. |

## Consequences

- **New site code goes to Workers.** Cloudflare now tells new static and full-stack projects to start with
  Workers and its static assets. Pages stays available for what is already there, and both bill the same way.
- **A track never passes through a Worker in one piece.** A request body is limited to 100 MB on the Free and
  Pro zone plans, and a Worker has 128 MB of memory. A track goes to R2 in parts, or straight from the
  browser through a presigned URL (valid for up to seven days).
- **Speech models run outside Workers.** The 128 MB limit rules them out. A hosted model is not an option
  either: `CLAUDE.md` rule 3 forbids third-party model output in the data.
- **Every copy of a track is deleted together.** The original and the normalised copy (#7) are separate
  objects that share a key prefix. R2 encrypts every object at rest (AES-256) with nothing to set up, and a
  deleted object stops being charged. Lifecycle rules can delete by prefix, and a default rule already
  expires abandoned multipart uploads after seven days.
- **The audio bucket stays private.** Reviewers get audio through the Worker or presigned URLs. A public
  `r2.dev` address is rate-limited and not meant for production.
- **Two databases, one account.** The second D1 database costs nothing. The release job (#15) authenticates
  to a dedicated export Worker with a credential valid only for that endpoint. The Worker's only database
  binding is to the dataset database, and it serves a fixed, read-only export. Neither the job nor the
  Worker receives a Cloudflare D1 API token because `D1 Read` covers both databases in the account.
  D1 keeps 30 days of point-in-time history on the Paid plan, which #5 should weigh for a withdrawn
  contributor's record.
- **The Workers Paid plan is required.** On the Free plan, email sending reaches only verified addresses.
- **Email sending starts slow.** New accounts get a small daily quota that grows with reputation. Ask for
  an increase before a collection drive.
- **R2 storage gets dearer in 2027.** Standard storage rises from $0.015 to $0.0185 per GB-month: at once
  for accounts that subscribe from 1 January 2027, and on 15 March 2027 for accounts that subscribed
  before. The costs below use $0.0185.

## Alternatives

| Piece | Alternative | Why it is not the choice |
|---|---|---|
| Site and API | A virtual machine or container platform that the project runs itself | It can run any runtime, but there are machines to patch and watch, and a fixed cost while idle. |
| Audio storage | AWS S3, Google Cloud Storage or Azure Blob Storage | They charge for data downloaded beyond a monthly allowance. The dataset is open, so anyone may download all of it. |
| Audio storage | R2 Infrequent Access | Cheaper per GB ($0.01), but no free tier, $0.01 per GB read and a 30-day minimum. At this size the saving is a few dollars, and ingest and review pay the reading fee. |
| Database | A managed Postgres service | A second vendor and bill. D1 is included in the Workers plan, and its 10 GB limit per database is far away. |
| Contributor identity | The same database, with identity left out at export | One wrong query could include identity fields. With a separate identity database, the export Worker's dataset binding cannot reach those fields. |
| Contributor identity | An identity service such as Auth0 or Clerk | Contributor emails would sit with another company. |
| Sign-in | Email and password | Passwords to store, hash and reset. A magic link needs none of that. |
| Sign-in | Social login (Google, GitHub) | It needs a third-party account, which not every contributor has or wants. |
| Speech-model jobs | Workers AI | Its models are third-party models, which `CLAUDE.md` rule 3 forbids for data. |

## Not decided here

- **Web framework.** The issue asked for one; the approved table names the platform only. #6 should choose
  a framework that builds to Workers and can record audio and hold a WebRTC call in the browser.
  **Decided on 2026-12-23 with the paired room (#92): no framework.** The contributor Worker stays plain ES
  modules on Workers, as #5 built it. The room adds a Durable Object for signalling and one browser script.
- **Live-call transport.** The approved table has no entry for the call between two contributors (#6).
  Cloudflare Realtime is the matching service on this stack: $0.05 per GB sent to browsers, with the first
  1,000 GB free each month. At 1,000 recorded hours and 64 kbit/s per listener that is about 58 GB, so it
  would cost nothing. **Decided on 2026-12-23 with the paired room (#92): WebRTC between the two browsers,
  signalled through a Durable Object in the contributor Worker.** It needs no account-level app or credential,
  so the same code runs in local development and in CI. The Worker supplies the ICE servers: with none, as in
  tests, the browsers connect directly; with a TURN server configured, the call uses the relay only, so neither
  contributor's browser learns the other's address and a strict NAT or firewall does not block it. Cloudflare
  Realtime was the alternative: it relays every call by construction, but it needs a Realtime app and credentials
  for every call, which keeps it out of local development and CI. Signalling sits behind one WebSocket route, so
  the transport can change without touching the room pages.
- **Which GPU provider.** The decision names Lambda or AWS. #8 and #9 size the jobs.
- **Who sends the sign-in email.** The cost below assumes Cloudflare Email Service. Another sender changes
  the email line only.
- **Domain registration, and any cost of publishing released audio outside R2.**

## Monthly cost at 100 and 1,000 recorded hours

Assumptions:

- One recorded hour is one hour of conversation: two one-hour tracks, one per speaker (#2).
- All of it is stored for the whole month, and all of it was recorded in that month, in 15-minute sessions
  (#6) with one sign-in link per participant. That is the busiest month at each size.
- Each track is stored twice: the original upload and a normalised copy (#7).
- **Upper bound:** both copies uncompressed, 16 bits and mono. The original is at 48 kHz (345.6 MB per
  track-hour) and the normalised copy at 16 kHz (115.2 MB). That is 0.92 GB per recorded hour.
- **Expected:** the original as the browser encodes it, at 64 kbit/s (28.8 MB per track-hour), and the
  normalised copy as 16 kHz FLAC at about half the uncompressed size. That is 0.17 GB per recorded hour.
  The FLAC ratio is an estimate until there are real recordings to measure.

| Item | 100 hours | 1,000 hours | Basis |
|---|---|---|---|
| Workers Paid plan | $5.00 | $5.00 | Monthly minimum. Includes 10 million requests and 30 million CPU-ms; static assets are free. |
| R2 storage, upper bound | $1.54 | $16.87 | 92 GB and 922 GB, less the 10 GB free, rounded up, at $0.0185 per GB-month. |
| R2 storage, expected | $0.15 | $3.02 | 17 GB and 173 GB, counted the same way. |
| R2 operations | $0.00 | $0.00 | Inside the free 1 million Class A and 10 million Class B operations a month. Egress is free. |
| D1, both databases | $0.00 | $0.00 | Inside the included 50 million rows written, 25 billion rows read and 5 GB a month. |
| Sign-in emails | $0.00 | $1.75 | 800 and 8,000 links. 3,000 are included, then $0.35 per 1,000. |
| **Total, upper bound** | **$6.54** | **$23.62** | |
| **Total, expected** | **$5.15** | **$9.77** | |

Not included: GPU time for #8 and #9, domain registration, publishing released audio outside R2, and the
live call (see above).

This confirms the rough figure in the recommendation: under $50 a month at 1,000 recorded hours, before GPU
time.

## Sources

Cloudflare documentation, checked on 2026-12-21:

- [R2 pricing](https://developers.cloudflare.com/r2/pricing/)
- [R2 limits](https://developers.cloudflare.com/r2/platform/limits/)
- [R2 data security](https://developers.cloudflare.com/r2/reference/data-security/)
- [R2 object lifecycles](https://developers.cloudflare.com/r2/buckets/object-lifecycles/)
- [R2 presigned URLs](https://developers.cloudflare.com/r2/api/s3/presigned-urls/)
- [Workers pricing](https://developers.cloudflare.com/workers/platform/pricing/)
- [Workers limits](https://developers.cloudflare.com/workers/platform/limits/)
- [Pages](https://developers.cloudflare.com/pages/)
- [Pages Functions pricing](https://developers.cloudflare.com/pages/functions/pricing/)
- [D1 pricing](https://developers.cloudflare.com/d1/platform/pricing/)
- [D1 limits](https://developers.cloudflare.com/d1/platform/limits/)
- [Email Service pricing](https://developers.cloudflare.com/email-service/platform/pricing/)
- [Email Service limits](https://developers.cloudflare.com/email-service/platform/limits/)
- [Realtime pricing](https://developers.cloudflare.com/realtime/sfu/platform/pricing/)

Release access sources from Cloudflare (checked on 2026-12-22)

- [Account API token permissions](https://developers.cloudflare.com/fundamentals/api/reference/permissions/#account-permissions)
- [Build an API to access D1 using a proxy Worker](https://developers.cloudflare.com/d1/tutorials/build-an-api-to-access-d1/)
