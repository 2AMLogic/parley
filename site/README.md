# Site

This directory contains three Cloudflare Workers. See the [site stack decision](../docs/decisions/0001-stack.md).

| Worker | Wrangler config | Purpose |
| --- | --- | --- |
| Cue-card preview | `wrangler.jsonc` (default) | Serves the generated static files in `dist/`. |
| Contributor accounts | `wrangler.contributors.jsonc` | Handles sign-in, adult enrollment, consent and withdrawal. |
| Dataset export | `wrangler.export.jsonc` | Serves the release job through a dataset-only D1 binding. |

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
npx wrangler dev --local --config wrangler.contributors.jsonc --var CONTRIBUTOR_SIGNUP:true
```

Visit `http://localhost:8788` and enter a synthetic email. Wrangler prints the path to the simulated email text. Open its link in the browser that requested it, within 15 minutes. The private session expires after seven days.

To run the browser sign-in, contributor and export checks, install Chromium with `npx playwright install --with-deps --only-shell chromium`, then run `npm test`. The tests use temporary local databases, a private test bucket and a simulated email binding.

## Operator configuration

- Pass `--config wrangler.contributors.jsonc` when deploying the contributor Worker and `--config wrangler.export.jsonc` when deploying the export Worker or setting its secret.
- Set the contributor Worker's `SITE_ORIGIN` to its canonical HTTPS origin and `EMAIL_FROM` to a sender on the configured email domain. Replace the local database IDs in the contributor and export configs, apply each database's own migrations, and bind the private R2 bucket. [Cloudflare Email Sending Workers API](https://developers.cloudflare.com/email-service/api/send-emails/workers-api/)
- Sign-up is off by default. Set `CONTRIBUTOR_SIGNUP=true` to enable enrollment and consent. Turning it off also pauses recording authorization. Existing contributors can still sign in to withdraw.
- Supply the operator's plain-text terms in `TERMS_TEXT` and an immutable identifier in `TERMS_VERSION`. Change both together whenever the wording changes. Until both are set, the page shows a placeholder and cannot accept consent. Acceptance records are keyed by private account ID and version and timestamped by D1.
- Set `EXPORT_TOKEN` as a secret on the **export Worker**. Give the release job that endpoint credential. Its only data binding is `DATASET`. `GET /export` with `Authorization: Bearer <token>` returns schema-version-1 `speakers` and eligible `sessions` references (`id`, `speaker_a`, `speaker_b`) in one database snapshot. Release assembly must use a fresh export for each release. New speakers initially receive the `train` split. Sessions require both speakers to be eligible and in the same split.

## Recorder and storage contract

Call `await authorizeRecording(request, env)` from `contributor.js` on the server when issuing recording access. It returns the signed-in speaker's code or `null`. Register both speaker codes in the dataset `sessions` table. Every durable original, normalized track and temporary copy belongs under `tracks/<speaker-code>/` in the private bucket, for example `tracks/S0001/SE0001/original.wav`.

### Track uploads

The recorder stores each speaker's own microphone track through three routes under `/track/<session>/`. Each is sent same-origin with the session cookie and checked with `authorizeRecording`, and only a speaker the session row names can use it: the first speaker of the row owns track `T0001` and the second `T0002`. A track never passes through the Worker in one piece. It arrives in parts of 8 MiB, and R2 assembles them into one original at `tracks/<speaker-code>/<session>/<track-id>/original.<container>`. The upload in progress and the completed object both sit under the speaker's prefix.

| Route | Request | Response |
| --- | --- | --- |
| `POST /track/<session>/start` | JSON `{ language, container, attempt }` | The track's state: `track`, `speaker`, `part_bytes`, `received`, `sealed`, `completed` and `receipt` |
| `PUT /track/<session>/part?attempt=…&position=…` | The part's bytes, as `application/octet-stream` | `position`, `size`, `received` and `sealed` |
| `POST /track/<session>/complete` | JSON `{ attempt, duration, offset }` | The receipt |

`language` is what the speaker speaks in the session, `en` or `es`. `container` is one of `wav`, `flac`, `ogg`, `oga`, `opus`, `mp3`, `aiff` and `aif`. The recorder picks `attempt` once per recording attempt: 8 to 64 letters, digits, `-` and `_`.

- **Start** opens the upload. Call it again after any interruption to get the state and resume: `received` bytes are in storage, so continue from that byte of the retained audio, in parts of `part_bytes` bytes. The same `attempt` resumes the open upload. A different one discards it and opens an empty one. A completed track is only reported.
- **Part** carries `position`, the byte where the part continues the track. Every part but the last has exactly `part_bytes` bytes. A shorter one ends the track, and the response's `sealed` says so. A part sent again after its acknowledgement was lost stores nothing more and gets the same acknowledgement. A part that leaves a gap, differs from a stored part or follows the end is refused with `409` and `received`.
- **Complete** names the recorded `duration` in seconds and the `offset` of the track's first sample on the session clock. Its receipt identifies the stored original: the key, `size`, `etag` and `uploaded` time that storage reports, the duration and offset, and the site's `completed_at`. Call it again after a lost response and it returns the same receipt. It also does so when storage assembled the original before the site could record that.

```json
{
  "session": "SE0001", "track": "T0001", "speaker": "S0001",
  "audio": "tracks/S0001/SE0001/T0001/original.wav",
  "size": 8396801, "etag": "\"8f3c…-2\"", "uploaded": "2026-12-23T05:57:41.814Z",
  "duration": 131.138, "offset": 0.25, "completed_at": 1798006261
}
```

Each track is one row of the dataset `tracks` table, with its parts in `track_parts`, keyed by speaker code. The duration there is what payouts are calculated from (#13).

A withdrawal commits the permanent code exclusion and request time before touching R2. The request handler deletes a page of objects, and the five-minute scheduled handler drains pending requests and retries failures. A concurrent uploader or normalizer must check the exclusion when finalizing a write and delete a late object if the code has withdrawn. This also applies when completing an already-issued upload. The track uploads do both: withdrawal ends the speaker's open uploads before it lists objects, and a completion checks the exclusion again after storage has written the original and deletes it if the speaker withdrew meanwhile.

### Hand a session to ingest

When both tracks of a session are complete and neither speaker has withdrawn, write the originals and the metadata that [the ingest guide](../docs/ingest.md#the-upload-metadata) defines. From `site/`:

```sh
node handoff.js SE0001 path/to/handoff/SE0001
python -m ingest path/to/handoff/SE0001/upload.json --out path/to/store
```

The directory receives `upload.json` and the two originals, named by track id. The metadata holds the session, the licence and each track's id, speaker, language, audio path and offset, and nothing else: duration, upload state and contributor identity stay in the site. The command refuses an unknown session, a track that is not stored yet and a session with a withdrawn speaker. It reads the local databases and bucket that `wrangler dev` uses. For the deployed site, pass a third argument naming a private Wrangler config whose `DATASET` and `AUDIO` bindings are `"remote": true`, and authenticate Wrangler as the operator.

Withdrawal clears the live email, login sessions and outstanding links. The private account ID, versioned consent history and code reservation remain for audit. The dataset keeps the exclusion after audio deletion completes. Anyone enrolling again must verify their email and create a new profile.

On the Paid plan, D1 Time Travel can retain earlier private records for 30 days. Removing the live email cannot shorten that window. Before a restore, pause recording and exports and preserve the current withdrawal ledger and code reservations. Reapply withdrawals as pending, reconcile reservations and invalidate restored sign-in links and sessions before reopening. R2 deletion is independent of D1 recovery. [Cloudflare D1 Time Travel](https://developers.cloudflare.com/d1/reference/time-travel/)
