# Site

This directory contains three Cloudflare Workers. See the [site stack decision](../docs/decisions/0001-stack.md).

| Worker | Wrangler config | Purpose |
| --- | --- | --- |
| Cue-card preview | `wrangler.jsonc` (default) | Serves the generated static files in `dist/`. |
| Contributor and reviewer accounts | `wrangler.contributors.jsonc` | Handles sign-in, enrollment, consent, withdrawal and private segment review. |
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

To run the browser sign-in, reviewer, contributor and export checks, install the `flac` command and Chromium (`npx playwright install --with-deps --only-shell chromium`), then run `npm test`. The tests generate audio in a temporary directory and use local databases, a private test bucket and a simulated email binding.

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

Tasks start blank. A Parley draft producer can seed version 1 with a transcript, a translation, or both, using `INSERT ... ON CONFLICT DO NOTHING` on `(session, segment, version)`. Supply schema-format texts with the versioned Parley model in provenance and `{"status":"unreviewed"}`. Leave the reviewer and save key null. This slot is shared with the first human save, so a late draft loses the insert and preserves the edits. A reviewer who accepts an unchanged model text keeps its provenance and is recorded as its reviewer. A human edit stays unreviewed pending the second pass.

Reviewers can find the [English and Spanish guidelines](../docs/transcription-guidelines.md) from the editor. Withdrawal makes both tracks and all review records for the session inaccessible through the review site. The existing withdrawal job deletes the withdrawing speaker's stored tracks.

## Operator configuration

- Pass `--config wrangler.contributors.jsonc` when deploying the contributor Worker and `--config wrangler.export.jsonc` when deploying the export Worker or setting its secret.
- Set the contributor Worker's `SITE_ORIGIN` to its canonical HTTPS origin and `EMAIL_FROM` to a sender on the configured email domain. Replace the local database IDs in the contributor and export configs, apply each database's own migrations, and bind the private R2 bucket. [Cloudflare Email Sending Workers API](https://developers.cloudflare.com/email-service/api/send-emails/workers-api/)
- Sign-up is off by default. Set `CONTRIBUTOR_SIGNUP=true` to enable enrollment and consent. Turning it off also pauses recording authorization. Existing contributors can still sign in to withdraw.
- Supply the operator's plain-text terms in `TERMS_TEXT` and an immutable identifier in `TERMS_VERSION`. Change both together whenever the wording changes. Until both are set, the page shows a placeholder and cannot accept consent. Acceptance records are keyed by private account ID and version and timestamped by D1.
- Set `EXPORT_TOKEN` as a secret on the **export Worker**. Give the release job that endpoint credential. Its only data binding is `DATASET`. `GET /export` with `Authorization: Bearer <token>` returns schema-version-1 `speakers` and eligible `sessions` references (`id`, `speaker_a`, `speaker_b`) in one database snapshot. Release assembly must use a fresh export for each release. New speakers initially receive the `train` split. Sessions require both speakers to be eligible and in the same split.

## Recorder and storage contract

Call `await authorizeRecording(request, env)` from `contributor.js` on the server when issuing recording access. It returns the signed-in speaker's code or `null`. Register both speaker codes in the dataset `sessions` table. Every durable original, normalized track and temporary copy belongs under `tracks/<speaker-code>/` in the private bucket, for example `tracks/S0001/SE0001/original.wav`.

A withdrawal commits the permanent code exclusion and request time before touching R2. The request handler deletes a page of objects, and the five-minute scheduled handler drains pending requests and retries failures. A concurrent uploader or normalizer must check the exclusion when finalizing a write and delete a late object if the code has withdrawn. This also applies when completing an already-issued upload.

Withdrawal clears the live email, login sessions and outstanding links. The private account ID, versioned consent history and code reservation remain for audit. The dataset keeps the exclusion after audio deletion completes. Anyone enrolling again must verify their email and create a new profile.

On the Paid plan, D1 Time Travel can retain earlier private records for 30 days. Removing the live email cannot shorten that window. Before a restore, pause recording and exports and preserve the current withdrawal ledger and code reservations. Reapply withdrawals as pending, reconcile reservations and invalidate restored sign-in links and sessions before reopening. R2 deletion is independent of D1 recovery. [Cloudflare D1 Time Travel](https://developers.cloudflare.com/d1/reference/time-travel/)
