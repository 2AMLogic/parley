# Site

This directory contains three Cloudflare Workers. See the [site stack decision](../docs/decisions/0001-stack.md).

| Worker | Wrangler config | Purpose |
| --- | --- | --- |
| Cue-card preview | `wrangler.jsonc` (default) | Serves the generated static files in `dist/`. |
| Contributor and reviewer accounts | `wrangler.contributors.jsonc` | Handles email and Prolific sign-in, adult enrollment, consent, withdrawal, paired recording rooms and private segment review. |
| Dataset export | `wrangler.export.jsonc` | Serves the release job what a release needs, through a dataset-only D1 binding and the audio bucket. |

## Cue-card preview

From the repository root, build the preview and start it on `http://localhost:8787`.

```sh
python -m scenarios preview
cd site && npx wrangler dev
```

Run `npx wrangler deploy` from `site/` to publish the preview. The cards and build tools are in [scenarios](../scenarios/). See the [cue-card guide](../docs/cue-cards.md).

## Run contributor accounts locally

From `site/` in a separate terminal, use Node 24 and Wrangler's local bindings.

```sh
npm ci
npx wrangler d1 migrations apply IDENTITY --local --config wrangler.contributors.jsonc
npx wrangler d1 migrations apply DATASET --local --config wrangler.contributors.jsonc
npx wrangler dev --local --config wrangler.contributors.jsonc --var CONTRIBUTOR_SIGNUP:true --var REPORT_TO:operator@example.invalid
```

Visit `http://localhost:8788` and enter a synthetic email. Wrangler prints the path to the simulated email text, which also receives problem reports. Open its link in the browser that requested it, within 15 minutes. The private session expires after seven days.

To run the site's checks, install ingest (`python -m pip install --group ../pyproject.toml:ingest ..`, with pip 25.1 or later), the `flac` command and Chromium (`npx playwright install --with-deps chromium`), then run `npm test`. The tests generate audio in a temporary directory and use local databases, a private test bucket and a simulated email binding. The room test uses full Chromium to set microphone permissions independently for each participant. The Prolific checks call a stand-in for Prolific's API and use invented IDs.

## Prolific participants

A Prolific participant has no account to sign in to and is never asked for an email, name or password. Build the study's `external_study_url` with `entry_url("https://<site origin>/enter")` from [the Prolific client](../docs/prolific.md), so that Prolific fills in `PROLIFIC_PID`, `STUDY_ID` and `SESSION_ID`.

`GET /enter` reads that submission from Prolific's API. The participant gets a private session only when the submission is `ACTIVE` and its participant and study match the other two parameters. The Worker then redirects to `/`, and the steps from there are the ones for every contributor: speaker profile (language, region and age band), the current terms, then recording. A link that fails ends with an explanation and no link to the email sign-in.

Each submission opens one session, in the first browser that opened it. The same link opened again continues in that browser and is refused in any other, so a replayed link opens no second session and no second speaker code. Once the submission is no longer `ACTIVE` on Prolific, the link stops working and the participant needs a new study link to come back.

To withdraw, a participant opens a study link while its submission is `ACTIVE` and uses the Withdraw button on the account page. For a participant who writes through Prolific's messaging instead, the operator starts the same withdrawal with the participant id shown on the message:

```sh
curl --fail -X POST "https://<site origin>/operator/withdraw" \
  -H "Authorization: Bearer $OPERATOR_TOKEN" \
  --data-urlencode "prolific_pid=<participant id>"
```

It answers `{"status":"complete"}`, or `{"status":"pending"}` with status 202 while audio deletion is retried. `{"error":"unknown_participant"}` means no Prolific participant with that id has an account, because they never created a profile or have already withdrawn.

## Pair contributors in a room

A room is one paired session. The operator names the two speakers and a card; each contributor then joins from this site, checks their microphone and hears their partner over a live call. From `site/`, with the package installed and the dataset migrations applied:

```sh
node pair.js S0001 S0002 pharmacy-pickup
```

The command registers the session and both speaker codes in the dataset `sessions` table, with the first speaker as role A and the second as role B, and keeps the card beside the session in the `rooms` table: its id, its version, the invented details of one fill, and each role's half of that fill. The session ID is chosen inside the insert, so two pairings cannot take the same one. The card is named by its id or by the path of a card file. `--seed N` fixes the fill and `--today YYYY-MM-DD` the day its dates count from.

For a deployed site, pass a private Wrangler config as the last argument. Give its `DATASET` binding `"remote": true` and authenticate Wrangler as the operator; the command writes to that database through Wrangler's platform proxy. Wrangler warns that the `Room` Durable Object will not work in local development; the command does not use it.

Pairing refuses what could never be released, or should not be recorded:

- An unknown speaker, or one who has withdrawn.
- Two speakers in different dataset splits. The export drops such a session, so it could never be released.
- A speaker whose first language is not the language of their role. The primary language subtag is compared, so `es-MX` matches a role that speaks `es`.
- An `example` or `draft` card. Contributors record with `production` cards only ([who writes the text](../docs/cue-cards.md#who-writes-the-text)). `--allow-unchecked` admits an unchecked card. It is off by default and is for staging and tests only: the first staging session (#95) runs with a placeholder card.

Each contributor opens `/room/<session>` signed in, from the link on their account page. Entry calls `authorizeRecording`, so a signed-out, ineligible or withdrawn contributor, or one without current consent, cannot enter, and a speaker who is not assigned to the room cannot either. The page and `GET /room/<session>/card` hold that speaker's role and half of the card and nothing of the other role. The browser reads its ICE servers from the same JSON. Opening the room starts its session clock: the page carries the zero, a server instant that is stored with the room when a participant first opens it, so it is the same for both and earlier than either recording.

The call is WebRTC between the two browsers ([stack decision](../docs/decisions/0001-stack.md)). `GET /room/<session>/signal` is a WebSocket to the `Room` Durable Object, which relays the signalling between the two browsers; it refuses a request without the site's own `Origin`. `ROOM_ICE_SERVERS` is a JSON list of `RTCIceServer` values, empty by default: local tests need none. Malformed JSON or an invalid server list prevents joining the call. Set the list as a secret when it holds credentials. With a TURN server in the list, the call uses the relay only, so neither contributor's browser learns the other's address and a strict NAT or firewall does not block the call. The list reaches the browsers as it is, with the same credentials at every join and rejoin, so they must stay valid for the whole session. The site issues no short-lived TURN credentials: set the secret with long-lived credentials and replace it between sessions.

## Record a microphone

`/recorder.js` is an ES module that records the contributor's own microphone on their device, works out where the track falls on the session clock and sends the track to storage. `recorderPanel(language)` in `pages.js` is its place on the session screen, in English or Spanish. The room page uses both: `room-client.js` is served as `/room.js` and imports the recorder, so there is one copy of it. The page's steps are the whole flow.

1. **Check my microphone** opens the microphone with the recorder's `microphone` constraints. That one stream serves the check, the call and the recording.
1. **Join the call** follows two questions about the recording: what device it is made on and how noisy the room is. Both must be answered before the call can be joined. The click then starts the recorder, the only place a browser may start audio, and joins the room. From then on the panel shows the recording and the connection, and it stays in view while the cue card scrolls.
1. **Finish and send your recording** stops the recorder and sends the track with `send()`. The panel shows how much of it storage has, and the page says when the recording is stored. Until then the browser warns before the page is closed.

```js
const { Recorder, SessionClock, microphone, showStatus, send } = await import("/recorder.js");

const recorder = new Recorder(new SessionClock(zero));
showStatus(document.querySelector(".recorder"), recorder);
const stream = await navigator.mediaDevices.getUserMedia({ audio: microphone });
await recorder.start(stream);      // from a tap or click
recorder.watch(peerConnection);    // again for each new RTCPeerConnection
const { audio, duration, offset, sampleRate } = await recorder.stop();
const receipt = await send(recorder, { session, language, attempt, device_class, room_noise }, { progress });
// send() called recorder.acknowledge() once storage had the whole track.
```

- **`zero` is the start of the session clock**, in server milliseconds (`Date.now()` in the Worker). Both participants must get the same value, from before either starts recording. Offsets count from it. The room page carries it in `data-zero` on `#room`: the room stores it when a participant first opens the page.
- **Only the stream passed to `start` is recorded.** Give the same stream to the call, so the page opens the microphone once. The call compresses its own copy.
- **`microphone` turns the browser's voice processing off**, echo cancellation included. A contributor without headphones would record their partner from the loudspeaker.
- **`audio` is a mono 16-bit PCM WAV `Blob`** at the rate the device captured, about 5.8 MB a minute at 48 kHz. `offset` and `duration` are in seconds, as in [ingest's upload metadata](../docs/ingest.md#the-upload-metadata).
- **The audio stays in the page until `acknowledge()`**, and the browser warns before the page is closed. Closing or reloading the page loses it. After `acknowledge()` the recorder holds no audio and `stop()` resolves to `null`, so drop your own reference to `audio` too.
- **The page needs `connect-src 'self'`** in its Content-Security-Policy, to read `GET /clock`.
- **The room page asks two questions before the call**, in the language of the speaker's role: the kind of device the track is recorded on and how noisy the room is. The answers are what the release's [session record](../docs/dataset-format.md#session-record) needs under `recording`, so ask for them before recording starts, where a refusal by storage cannot strand a recording.

The network plays no part in capturing, so a lost connection leaves no gap. If the device itself stops the microphone, as a phone call does, the panel says so and silence takes the place of what was missed, which keeps the rest in time.

### Send a track from the page

`send(recorder, { session, language, attempt, device_class, room_noise }, { progress })` is the browser side of the [track uploads](#track-uploads). The page picks `attempt` once per recording. `device_class` and `room_noise` are the speaker's answers to the two questions, and `send()` sends both with the start and with the completion. While either is missing it rejects at once and sends nothing, so the recording is not stopped for an upload that storage would refuse. `progress(state, share)` is called with `"sending"` and the share of the audio that storage holds, and with `"retrying"` after an interruption.

Every try asks for the track's state first, so an upload resumes where storage stopped, and a part whose acknowledgement was lost is not sent again. After any interruption `send()` tries again by itself, with a wait that doubles to 30 seconds: a lost network, a request cut off, storage busy, or an upload that has to be asked for its state again. It stops only at a refusal that trying again cannot change, such as a speaker who may no longer record. It then rejects, the recording stays in the page, and the room offers to try the upload again and to report the problem. When storage has the whole track, `send()` calls `acknowledge()` and resolves to the receipt.

### A room out of reach

The room page never ends a recording because the room is out of reach. When the signalling socket closes, the browser goes offline, or the room's connection details cannot be fetched, the page keeps the microphone open and joins again by itself: at once when the network returns, and otherwise after the same doubling wait. The call is then made again from the start, and both pages show that they are reconnecting. The page asks for a reload only when the recording could not start at all, and then it gives the microphone back.

### Problem reports

A participant can report a problem privately from the room page, in the language of their role. The form goes to `POST /report` with the session reference, the text and a line about what the page showed at the time. The site checks that the signed-in speaker belongs to that session. It does not use `authorizeRecording`, which refuses everyone while sign-up is paused, so a participant can still report after a session. The report goes by email to `REPORT_TO`, the operator's address, and is kept nowhere on the site: it may hold personal details, and the dataset database is one the export Worker can read. The email names the session, the speaker code and role, the time, the browser and the report, and never the contributor's address. `REPORT_LIMITER` allows each speaker five reports a minute. The room page shows the form only when `REPORT_TO` is set.

### Alignment

Every 30 seconds the recorder asks `/clock` for the server's time, and it stamps the audio as it is captured. From the two it measures how fast the device's audio clock really runs, and writes that rate in the WAV header, for example 48003 Hz. The samples are not changed. Without this, two ordinary devices can drift apart by more than 50 ms in 15 minutes. A moment in a track is at `offset + frame / sample rate` on the session clock.

What it cannot see is the delay inside a device between the microphone and the browser, which differs between devices. The device run in #95 measures that.

`test/recorder.test.js` is a fixture with two inputs. One test simulates 15 minutes on two devices with different clocks. The other records two browsers in a real call for 24 seconds, through an outage and an interruption. Both read the files back with ingest and report the difference between the tracks at two cues. To record a full session in real time:

```sh
RECORDING_SECONDS=900 node --test --test-name-pattern="own microphone" test/recorder.test.js
```

## Reviewer access and session import

Apply the identity and dataset migrations before enabling review. From `site/`, an operator can grant or deactivate a reviewer by executing SQL in **IDENTITY**. Use `--local` for practice or `--remote` with the deployed configuration. The address below is a placeholder. Use the sign-in address with its domain in lower case. For live addresses, keep the SQL in a private file outside the checkout and pass it with `--file` to avoid leaving it in shell history.

```sh
npx wrangler d1 execute IDENTITY --local --config wrangler.contributors.jsonc --command "INSERT INTO reviewers(email) VALUES ('reviewer@example.invalid') ON CONFLICT(email) DO UPDATE SET active=1"
npx wrangler d1 execute IDENTITY --local --config wrangler.contributors.jsonc --command "UPDATE reviewers SET active=0 WHERE email='reviewer@example.invalid'"
```

Granting access assigns a stable reviewer number. Reactivating an address reuses its code. An active reviewer uses the contributor site's usual sign-in link even when sign-up is paused. The home page opens the review queue. Reviewers who also have a speaker profile can reach withdrawal through **Contributor account**.

Run the import after ingest, using the private store on the operator's machine. The default config writes to the same local D1 and R2 state as Wrangler dev.

```sh
node import.js /path/to/private-store/ingest/SE0001.json
```

For production, pass a second argument naming a private Wrangler config with the deployed `DATASET` D1 database and `AUDIO` R2 bucket. Set **`"remote": true` on both bindings** in that config and authenticate Wrangler as the operator. The importer uses Wrangler's platform proxy. Only those two bindings are needed. A config using local bindings imports into local storage.

Both speakers must already exist and neither may have withdrawn. The importer checks the recorder's session pair in either order, or registers it if missing. It copies only the two normalised tracks under `tracks/<speaker>/<session>/<track>/normalised.flac`. A session appears in the queue after both tracks and all segments are in place. Rerun the same command after interruption. A changed recording or segment layout for the same session ID is refused so saved work stays attached to its original audio.

### Review history and initial drafts

The stable task key is the pair `(session, segment)`. Each save appends a row in `review_versions` with a reviewer code, client save key and database time. The latest row supplies the current text. Each text is a JSON object with the dataset format's `text`, `provenance` and `review` fields. Translation uses the other language of the pair. A changed source marks a carried translation stale and checking it again is required to finish. A completion has a `completed_at` time. A `no_speech` completion has no texts to export.

Tasks start blank. A Parley draft producer can seed version 1 with a transcript, a translation, or both, using `INSERT ... ON CONFLICT DO NOTHING` on `(session, segment, version)`. Supply schema-format texts with the versioned Parley model in provenance and `{"status":"unreviewed"}`. Leave the reviewer and save key null. This slot is shared with the first human save, so a late draft loses the insert and preserves the edits. A reviewer who accepts an unchanged model text keeps its provenance and is recorded as its reviewer. A human edit stays unreviewed pending the second pass. Segments of a speaker in the `test` split are never shown a draft: until a person has saved one, the server returns both texts empty and a save treats a stored draft as absent, so the text's provenance names people only. The protocol is in [the test set](../docs/test-set.md).

Reviewers can find the [English and Spanish guidelines](../docs/transcription-guidelines.md) from the editor. Withdrawal makes both tracks and all review records for the session inaccessible through the review site. The existing withdrawal job deletes the withdrawing speaker's stored tracks.

### Second pass, counts and time

Some finished segments return for a second pass by a reviewer who saved none of their first-pass versions. `SECOND_PASS_RATE` sets the share. Every segment keeps one fixed number, and a finished segment is selected when its number is below the rate. Segments of a speaker in the `test` split are always selected. **All sessions** shows how many segments in each session wait for a second pass that the signed-in reviewer may take. Once a second-pass reviewer saves a segment, its first-pass reviewers can no longer save it, and a retry of a save they already made still gets its receipt. Marking a second pass done sets both texts `reviewed` by that reviewer.

Each saved version stores its pass and the active seconds claimed for it. The server cuts a claim to the time since the reviewer's previous save on any segment, and to one hour. Dataset migration `0006_second_pass.sql` adds both columns and two views:

- `review_work` has one row per piece of work: session, segment, type (`transcription`, `translation`, `no_speech`, `second_pass`), language, reviewer code and completion time. Each is counted once, at the first finished version of its pass.
- `second_pass_pairs` holds the two versions that the agreement report compares.

Both views read the saved versions, so a withdrawal leaves the counts alone while it takes the session out of the report. The measures, who is credited with what, and what the scores do not say are in [`docs/review-quality.md`](../docs/review-quality.md).

From `site/`, print the task counts, the active time per reviewer and pass, and the agreement between the two passes:

```sh
node report.js /path/to/private/wrangler.jsonc
```

Without an argument it reads the local databases. The command takes the same private config as the importer and reads only the dataset database, so it names reviewers by code and prints no address.

## Payouts

Contributors are paid outside the site. The site keeps the records, and `payout.js` turns one month of them into a CSV. It is a local operator command, not a Worker route: only someone who holds the database bindings can set rates, decide on work or export. From `site/`:

```sh
node payout.js rate <task-type> <amount> <YYYY-MM-DD> [--replace]
node payout.js tasks <YYYY-MM>
node payout.js accept <YYYY-MM> <code> [task-type [session [item]]] [--change]
node payout.js reject <YYYY-MM> <code> [task-type [session [item]]] [--change]
node payout.js export <YYYY-MM> <file.csv>
```

The default config reads the local databases. For deployed data, add `--config <private config>` with both the `IDENTITY` and `DATASET` bindings marked `"remote": true`, after applying the dataset migrations there.

**Tasks** are derived from what the recorder and the review workspace already saved (the query `payout_work` in `payout.js`), so a retried upload, save or import adds nothing, and exporting again changes nothing.

| Task type | One task is | Quantity and rate unit | Contributor |
| --- | --- | --- | --- |
| `recording` | A completed track | Measured seconds, at a rate **per minute** | Speaker (`S` code) |
| `transcription` | A segment's first finished transcript | One segment, at a rate per segment | Reviewer (`R` code) |
| `translation` | A segment's first finished translation | One segment, at a rate per segment | Reviewer |
| `no_speech` | A segment first marked done as no usable speech | One segment, at its own rate per segment | Reviewer |
| `second_pass` | A segment's first finished second pass, covering both texts | One segment, at its own rate per segment | Reviewer |

[Review quality](../docs/review-quality.md#task-counts) says exactly who is credited for review work.

**Measured duration.** A recording is paid for the length ingest measured in the original (`tracks[].original.duration` in `ingest/<session>.json`), never for the duration the recorder claimed. [`import.js`](#reviewer-access-and-session-import) stores it. For a session imported before this was kept, run the import again with the same result. A track without a measurement is not payable: `tasks` shows it as `unmeasured`, and the export counts it in `unmeasured_tracks` and lists it when it finishes. The import also stores the measurement when it refuses a session because a speaker has withdrawn. A session withdrawn before ingest ran has no result, so its tracks stay unmeasured, including the partner's. The operator has to settle those outside this export.

**Acceptance.** Nothing accepts work by itself, and neither a second pass nor an ingest flag counts as acceptance. Work is `undecided`, and not paid, until the operator accepts or rejects it. A command applies to the matching work of that month that exists when it runs. It leaves earlier decisions alone unless `--change` is given.

**Months and rates.** A task belongs to the month, in UTC, in which the track was completed or the pass was marked done. Deciding or exporting later does not move it. A rate is in the operator's currency, with up to six decimals, and applies to work dated on or after its first day until a later rate of the same type starts. A new date therefore leaves earlier totals alone. `--replace` rewrites a stored rate and changes what an export of that period gives. An export stops if accepted work has no rate. No rates are committed: the operator sets them in the private database.

**The CSV** has one line per contributor, task type and rate, then a `total` line per contributor. Recording quantities are in seconds. Each line's `amount` is rounded half up to two decimals, and the total is the sum of the lines. The export reads work, decisions and rates in one database snapshot, and checks current withdrawals before serializing the CSV. An export to a file checks them again after the file is written, and rewrites it before publishing if a contributor in it has withdrawn meanwhile.

| `paid_through` | Meaning | `pay_directly` |
| --- | --- | --- |
| `direct` | An email account, paid by the operator | The amount |
| `prolific` | A Prolific participant, paid through Prolific | `0.00` |
| `unknown` | Identity was removed, as after a withdrawal. Accepted work stays under the code, with `amount` shown | `0.00` |

The file names contributors. The command refuses to write it inside a git checkout, inside a dataset release (any directory that holds a `manifest.json`, and everything below it) or over an existing file, and only its owner can read it. During `release assemble`, the export also refuses either reserved destination and its descendants. `screening apply` and `release build` move their completed candidates into place. The CSV is written in a private staging directory beside the destination, then published atomically once complete. Choose a destination on a filesystem that supports hard links. Failed writes are cleaned up so the export can be retried. Delete it after paying. Never add it to git, the dataset or a release. Task records and rates are in the dataset database, by code only, and no export route, ingest upload or release reads them.

### Undo the payout migration

`migrations/dataset/0009_payout.sql` only adds three tables, so reverting the code leaves them unused and harmless. To remove them too, [`rollback/0009_payout.down.sql`](rollback/0009_payout.down.sql) drops them and clears Wrangler's record of the migration, so that it can be applied again. **This deletes the stored rates, decisions and measured durations.** Back up the database first. Running ingest's import again restores the durations, but rates and decisions have to be entered again.

Deploy the reverted code first, because the payout code and the session import use these tables. A revert also removes the script from the checkout, so copy it out before reverting. Then run the copy from `site/`:

```sh
npx wrangler d1 execute DATASET --remote --env <staging|production> --config wrangler.contributors.jsonc --file <copy of 0009_payout.down.sql>
```

The script is kept outside `migrations/`, where Wrangler would apply it as a forward migration.

## Assemble the originals of a release

Screening starts from a private **originals** directory ([`docs/screening.md`](../docs/screening.md)), and `python -m release assemble` writes it from what the export Worker serves. From the repository root, with the package and its screening group installed:

```sh
python -m pip install --group screening .
EXPORT_TOKEN=<the export Worker's credential> python -m release assemble https://export.parleyproject.org \
  --name parley --version 0.1.0 --date 2026-12-23 --out data/release/originals --fills data/release/fills
```

The credential is read from `EXPORT_TOKEN`, or from the file named with `--token-file`. It is sent to that one address, over HTTPS (over plain HTTP only to this machine), and a redirect is not followed. `--out` and `--fills` must be new or empty, and neither inside the other: originals are never changed once screened, and a fill is input to screening, not a release file.

Assembly keeps both directories in place, including their access controls. It reserves each with a private `.parley-assembling` subdirectory and installs `manifest.json` after the matching originals and saved fills are ready. If the process is killed before it can clean up, use a fresh pair of directories for the retry.

The command reads three routes of the export Worker. Each is served only to a `GET` that carries `Authorization: Bearer <token>` and answers 403 otherwise, and each request sees one database snapshot, so run it afresh for each release.

| Route | Serves |
| --- | --- |
| `GET /export` | The exportable `speakers`, as speaker records, and the eligible `sessions` (`id`, `speaker_a`, `speaker_b`): both speakers exportable and in one split. |
| `GET /export/SE0001` | What a release needs of one session: its split and speakers; the room's card, card fill and clock zero; the stored tracks (id, speaker, language, offset, device class, room noise); and the latest version of every segment with its texts. What the site lacks is `null`. |
| `GET /export/SE0001/T0001.flac` | The normalised track the segments were reviewed against. The key is built from the database, so no request can name an object of its own, and eligibility is read on every request: a withdrawn speaker's audio is not served even before the deletion job has removed it. |

A session that is not eligible, because a speaker withdrew or is not exportable or the two are in different splits, is served by none of the three.

The originals hold only what a release may publish, because the release check fails on a session of the originals that is missing from the candidate or differs from it:

- A segment is kept only when it is complete, not marked as having no usable speech, its translation is not stale, and both its texts are `reviewed`. Every other segment is left out, and its speech is silenced on its own track and where it may have reached the other track: moved by the difference between the two offsets and widened by half a second, the longest lag ingest searches for a partner's voice. A kept segment that such a window touches is left out too, and its own window is added, until nothing changes. Nothing is cut, so every time and offset stays what it was. The report says how many segments each rule removed.
- A session is left out, and the report says why, when it has no room, no clock zero, no stored track with an offset and recording conditions for each speaker, no normalised audio in storage, or no segment left to keep. The command exits 1 when no session is left, and writes nothing.
- Speaker records are written only for the speakers of a session that is included. Each session's card fill goes to `--fills` as `<session id>.json`, which is what `python -m screening screen --fills` reads.

The command leaves the result to `python -m schema.check` and to screening. It publishes nothing.

## Operator configuration

- The top level of each Worker config is the local configuration. The deployed settings are the `staging` and `production` environments under `env`. Pass `--config` and `--env staging` or `--env production` with every remote Wrangler command, including `secret put`. Without `--env`, Wrangler uses the local bindings.
- Set the contributor Worker's `SITE_ORIGIN` to its canonical HTTPS origin and `EMAIL_FROM` to a sender on the configured email domain. [Cloudflare Email Sending Workers API](https://developers.cloudflare.com/email-service/api/send-emails/workers-api/)
- Sign-up is off by default. Set `CONTRIBUTOR_SIGNUP=true` to enable enrollment and consent. Turning it off also pauses recording authorization. Existing contributors can still sign in to withdraw.
- `SECOND_PASS_RATE` is the share of finished segments that return for a second pass, written as text from `"0"` to `"1"` and set in each environment's `vars`. The committed value is `"0.1"`. `npm run check:deploy` refuses anything else, and the review pages answer with an error while the variable is missing. Changing it and deploying again also selects earlier segments whose number is below the new rate.
- `TEST_SHARE` is the share of new speakers reserved for the `test` split, written as text from `"0"` to `"1"` and set in each environment's `vars`. The committed value is `"0.1"`. Set the real value before sign-up opens: a speaker's split is drawn once, at sign-up, and never changes. `npm run check:deploy` refuses anything else, and sign-up answers with an error while the variable is missing. See [the test set](../docs/test-set.md).
- `DEV_SHARE` is the share of new speakers reserved for the `dev` split, written and set like `TEST_SHARE`. The committed value is `"0"`, which reserves none. Set the real value before sign-up opens. `TEST_SHARE` and `DEV_SHARE` must add up to no more than 1; `npm run check:deploy` and sign-up refuse a missing or invalid share, or a larger sum. Only speakers of the same split can be paired (`pair.js`), so a small `dev` share makes pairs harder to find.
- To let Prolific participants in, set `PROLIFIC_API_TOKEN` as a secret on the contributor Worker. It is the researcher token from [the Prolific integration](../docs/prolific.md), which has full permission over the Prolific account. The Worker uses it for one kind of request only: reading the submission named in an entry link. It goes into no response, cookie or log. For a local run, keep it in `site/.dev.vars`, which is not committed.
- Set `OPERATOR_TOKEN` as a secret on the contributor Worker, as a long random value. It authorizes `POST /operator/withdraw` and nothing else.
- `ENTRY_LIMITER` allows 30 entry checks a minute from one address. Each check spends one request of the Prolific account's API allowance.
- Supply the operator's plain-text terms in `TERMS_TEXT` and an immutable identifier in `TERMS_VERSION`. Change both together whenever the wording changes. Until both are set, the page shows a placeholder and cannot accept consent. Acceptance records are keyed by private account ID and version and timestamped by D1.
- Supply the operator's mailbox in `REPORT_TO`, as a secret. A participant's problem report from a room goes there and nowhere else; without it the room page shows no report form.
- Set `EXPORT_TOKEN` as a secret on the **export Worker**. Give the release job that endpoint credential; [assembly](#assemble-the-originals-of-a-release) reads it. The Worker's only database binding is `DATASET`, and it binds the same `AUDIO` bucket as the contributor Worker to serve a track. Sign-up gives a new speaker the `test` split with probability `TEST_SHARE`, the `dev` split with probability `DEV_SHARE` and `train` otherwise, once; the split never changes. Sessions require both speakers to be eligible and in the same split.

## Deploy

Staging and production each have their own identity database, dataset database, private bucket and hostnames. Wrangler deploys each Worker under `parley-contributors-<environment>` or `parley-dataset-export-<environment>`. Nothing deploys from CI or on merge. Run the commands in this section from `site/` with the project's Cloudflare credential.

### Before the first deploy

1. Create the databases and buckets the configs name: `parley-identity-staging`, `parley-dataset-staging`, `parley-private-tracks-staging`, and the three with `-production`. Use `npx wrangler d1 create <name>` and `npx wrangler r2 bucket create <name>`.
2. Replace the placeholder database IDs in both configs with the IDs that `d1 create` returns.
3. Replace every hostname that ends in `.invalid`: the custom domains in `routes`, `SITE_ORIGIN` and `EMAIL_FROM`. Each custom domain must belong to a zone in the Cloudflare account, and `SITE_ORIGIN` must be exactly `https://` followed by the contributor Worker's custom domain, with no trailing slash, port or path.
4. Set the secrets for each environment. Repeat the four commands with `--env production`.

   ```sh
   npx wrangler secret put EXPORT_TOKEN --env staging --config wrangler.export.jsonc
   npx wrangler secret put TERMS_VERSION --env staging --config wrangler.contributors.jsonc
   npx wrangler secret put TERMS_TEXT --env staging --config wrangler.contributors.jsonc
   npx wrangler secret put REPORT_TO --env staging --config wrangler.contributors.jsonc
   ```

   To let [Prolific participants](#prolific-participants) in, also set `PROLIFIC_API_TOKEN` and `OPERATOR_TOKEN` on the contributor Worker in the same way.

`npm run check:deploy` reads both configs and needs no credential. It fails if a config lacks an environment, if an environment lacks a binding or variable that the same config declares at its top level, or if staging and production share a D1 database, an R2 bucket or a rate limiter namespace under any binding name. Wrangler does not carry most binding types from the top level into a named environment, so each binding of those types has to be written into both environments. Every D1 binding needs a `database_id`, every R2 binding a `bucket_name` and every rate limiter a `namespace_id`, because Wrangler looks up a database by name when its ID is missing. Every variable needs a non-empty string. The check has rules for variables, D1, R2, rate limiter, email and Durable Object bindings. Any other field fails the check by name. The exceptions are the settings on the list `inheritedFields` in `deploy-config.js`, which holds what the committed configs use besides bindings, such as `assets` and `migrations`. A config that needs a new setting passes once its name is on that list. The check also fails when the two Workers do not bind the same dataset database, or the same audio bucket, in an environment, when identity and dataset are the same database, when a custom domain is missing or is not a lowercase hostname, or when `SITE_ORIGIN` is not exactly the HTTPS origin of the contributor Worker's custom domain. CI runs it on every change.

### Deploy an environment

```sh
npm run deploy -- staging
```

The command stops and lists any placeholder that is left. It then runs these steps in order:

```sh
npx wrangler d1 migrations apply IDENTITY --remote --env staging --config wrangler.contributors.jsonc
npx wrangler d1 migrations apply DATASET --remote --env staging --config wrangler.contributors.jsonc
npx wrangler deploy --env staging --config wrangler.contributors.jsonc
npx wrangler deploy --env staging --config wrangler.export.jsonc
npm run verify -- staging
```

`--remote` is what makes a migration apply to the deployed database instead of the local one. Each `wrangler deploy` prints a version ID. Keep both IDs with the check results.

A person starts every production deploy from a terminal. Run `npm run deploy -- production` only after the staging checks pass.

Variables and secrets are set in different places, because a deploy deletes variables that are not in the config and never deletes secrets:

- `CONTRIBUTOR_SIGNUP` is a variable in each environment's `vars`. Change it there and deploy again. A value set only in the dashboard is lost at the next deploy.
- `TERMS_VERSION`, `TERMS_TEXT` and `REPORT_TO` are secrets. Their wording and the operator's address stay out of this repository.

### Check after each deploy

```sh
npm run verify -- staging
```

The `deploy` command runs the same five checks. Only the bucket check needs the credential.

| Check | Request | Passes when |
| --- | --- | --- |
| Site loads | `GET /` | 200 with the heading "Contributor sign-in" |
| Sign-up is off | `GET /terms`, signed out | 404 |
| Bucket is private | `wrangler r2 bucket dev-url get` and `wrangler r2 bucket domain list` | The r2.dev address is disabled and no custom domain is connected |
| Export refuses | `GET /export`, no token | 403 |
| Audio route refuses | `GET /export/SE0001/T0001.flac`, no token | 403 |

A 403 also comes back when `EXPORT_TOKEN` was never set. After the first deploy, confirm the secret exists with `npx wrangler secret list --env staging --config wrangler.export.jsonc`.

### Rollback

Roll back the Workers and the databases as separate steps.

1. **Workers.** `npx wrangler rollback --env staging --config wrangler.contributors.jsonc --message "<reason>"` returns the contributor Worker to the version that served before the current one. Run it for `wrangler.export.jsonc` as well. To go back further, pass a version ID from `npx wrangler versions list --env staging --config wrangler.contributors.jsonc`. A rollback changes code and bindings, not data.
2. **Databases.** `npx wrangler d1 time-travel restore DATASET --env staging --config wrangler.contributors.jsonc --timestamp <RFC 3339 time>` restores the dataset database. Use `IDENTITY` for the identity database. The time must lie inside the retention window: 7 days on Workers Free and 30 days on Workers Paid. Before a restore, follow the recovery steps in the last paragraph of the next section. R2 is not restored.
3. Run `npm run verify -- staging` after either step.

## Recorder and storage contract

Call `await authorizeRecording(request, env)` from `contributor.js` on the server when issuing recording access. It returns the signed-in speaker's code or `null`. Register both speaker codes in the dataset `sessions` table. Every durable original, normalized track and temporary copy belongs under `tracks/<speaker-code>/` in the private bucket, for example `tracks/S0001/SE0001/T0001/normalised.flac`.

### Track uploads

The recorder stores each speaker's own microphone track through three routes under `/track/<session>/`. Each is sent same-origin with the session cookie and checked with `authorizeRecording`, and only a speaker the session row names can use it: the first speaker of the row owns track `T0001` and the second `T0002`. A track never passes through the Worker in one piece. It arrives in parts of 8 MiB, and R2 assembles them into one original at `tracks/<speaker-code>/<session>/<track-id>/<upload>/original.<container>`. `<upload>` is a random ID the site gives each upload, so no two uploads share a key. The upload in progress and the completed object both sit under the speaker's prefix.

| Route | Request | Response |
| --- | --- | --- |
| `POST /track/<session>/start` | JSON `{ language, container, attempt, device_class, room_noise }` | The track's state: `track`, `speaker`, `part_bytes`, `received`, `sealed`, `completed` and `receipt` |
| `PUT /track/<session>/part?attempt=…&position=…` | The part's bytes, as `application/octet-stream` | `position`, `size`, `received` and `sealed` |
| `POST /track/<session>/complete` | JSON `{ attempt, duration, offset, device_class, room_noise }` | The receipt |

`language` is what the speaker speaks in the session, `en` or `es`. `container` is one of `wav`, `flac`, `ogg`, `oga`, `opus`, `mp3`, `aiff` and `aif`. The recorder picks `attempt` once per recording attempt: 8 to 64 letters, digits, `-` and `_`.

`device_class` and `room_noise` are what the speaker says about the recording, as the release's [session record](../docs/dataset-format.md#session-record) needs it under `recording`. `device_class` is one of `phone`, `tablet`, `laptop`, `desktop` and `other`. `room_noise` is one of `quiet`, `moderate` and `loud`. `deviceClasses` and `roomNoise` in `pages.js` are the two lists: the server refuses anything else with `400`, and the room page renders its questions from them, in the language of the speaker's role. Either request may carry either value. **Start** stores what it carries with the upload it opens, and a value the track already has is kept. **Complete** stores what the track still lacks, and is refused with `400`, the track staying open, while either value is missing: no track is completed without both. A refusal changes nothing, and storage is not asked to assemble anything. A track stored before migration `0008_recording_conditions.sql` has no value and is left as it is.

- **Start** opens the upload. Call it again after any interruption to get the state and resume: `received` bytes are in storage, so continue from that byte of the retained audio, in parts of `part_bytes` bytes. The same `attempt` resumes the open upload. A different one discards it and opens an empty one, and a part or completion of the discarded upload that arrives late gets `409` and changes nothing in the new one. A completed track is only reported.
- **Part** carries `position`, the byte where the part continues the track. Every part but the last has exactly `part_bytes` bytes. A shorter one ends the track, and the response's `sealed` says so. A part sent again after its acknowledgement was lost stores nothing more and gets the same acknowledgement. A part over `part_bytes` is refused with `413` as soon as the limit is passed, whether or not the request declares its length. A part that leaves a gap, differs in size from the stored part at its position or follows the end is refused with `409` and `received`.
- **Complete** names the recorded `duration` in seconds and the `offset` of the track's first sample on the session clock. Its receipt identifies the stored original: the key, `size`, `etag` and `uploaded` time that storage reports, the duration and offset, and the site's `completed_at`. Call it again with the same `attempt` after a lost response and it returns the same receipt. It also does so when storage assembled the original before the site could record that.

The room page sends a track through these three routes with `send()` in `recorder-client.js` ([Send a track from the page](#send-a-track-from-the-page)).

```json
{
  "session": "SE0001", "track": "T0001", "speaker": "S0001",
  "audio": "tracks/S0001/SE0001/T0001/5f0c1c1e-6a0b-4b0e-9d5b-2f1f6c1f7a52/original.wav",
  "size": 8396801, "etag": "\"8f3c…-2\"", "uploaded": "2026-12-23T05:57:41.814Z",
  "duration": 131.138, "offset": 0.25, "completed_at": 1798006261
}
```

Each track is one row of the dataset `tracks` table, with its parts in `track_parts`, keyed by speaker code. The duration there is only the recorder's claim: [payouts](#payouts) use the length that ingest measures. The two recording conditions are columns of the same row, beside the speaker code, and nothing that identifies the contributor is stored with them.

A withdrawal commits the permanent code exclusion and request time before touching R2. The request handler deletes a page of objects, and the five-minute scheduled handler drains pending requests and retries failures. A concurrent uploader or normalizer must check the exclusion when finalizing a write and delete a late object if the code has withdrawn. This also applies when completing an already-issued upload. The track uploads do both: withdrawal lists and deletes the objects under the speaker's prefix before it ends the speaker's open uploads, and a completion checks the exclusion again after storage has written the original and deletes it if the speaker withdrew meanwhile. The deletion comes first so that an open upload storage refuses to end cannot hold it up. An upload that storage reports as gone (`10024`) counts as ended: a new attempt can replace it and a withdrawal completes. Any other refusal leaves the withdrawal pending, with the `tracks` row that names the upload, until a pass ends it.

### Hand a session to ingest

When both tracks of a session are complete and neither speaker has withdrawn, write the originals and the metadata that [the ingest guide](../docs/ingest.md#the-upload-metadata) defines. From `site/`:

```sh
node handoff.js SE0001 path/to/handoff/SE0001
python -m ingest path/to/handoff/SE0001/upload.json --out path/to/store
```

The directory receives `upload.json` and the two originals, named by track id. The metadata holds the session, the licence and each track's id, speaker, language, audio path and offset, and nothing else: duration, upload state, the recording conditions and contributor identity stay in the site. The command refuses an unknown session, a track that is not stored yet and a session with a withdrawn speaker, and it checks for a withdrawal again after reading both originals.

The three files are prepared in a private directory beside the one you name, `<directory>.partial-…`, and moved into place together. If the handoff fails, that directory is deleted and an earlier handoff at the destination stays as it was. If the command is killed, delete the `.partial-…` directory yourself, because it can hold audio. The destination must be new, empty or an earlier handoff, which a successful run replaces.

The command reads the local databases and bucket that `wrangler dev` uses. For the deployed site, pass a third argument naming a private Wrangler config whose `DATASET` and `AUDIO` bindings are `"remote": true`, and authenticate Wrangler as the operator.

Withdrawal clears the live email or Prolific id, every login session of the account and outstanding links. The private account ID, versioned consent history and code reservation remain for audit. The dataset keeps the exclusion after audio deletion completes. Anyone enrolling again must verify their email, or enter through a new Prolific study link, and create a new profile.

The Prolific id lives only in the identity database: in `accounts.prolific_pid`, and in `logins.prolific_pid` for the life of a session. The request that opens a study link carries it in its own URL, which Prolific's link format cannot avoid. No page, cookie, redirect, log line or dataset path repeats it, and the dataset database has no column for it. `wrangler.contributors.jsonc` turns no request logging on. Before turning any on, check that it does not record request URLs.

On the Paid plan, D1 Time Travel can retain earlier private records for 30 days. Removing the live email or Prolific id cannot shorten that window. Before a restore, pause recording and exports and preserve the current withdrawal ledger and code reservations. Reapply withdrawals as pending, reconcile reservations and invalidate restored sign-in links and sessions before reopening. R2 deletion is independent of D1 recovery. [Cloudflare D1 Time Travel](https://developers.cloudflare.com/d1/reference/time-travel/)
