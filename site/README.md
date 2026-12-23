# Site

This directory contains three Cloudflare Workers. See the [site stack decision](../docs/decisions/0001-stack.md).

| Worker | Wrangler config | Purpose |
| --- | --- | --- |
| Cue-card preview | `wrangler.jsonc` (default) | Serves the generated static files in `dist/`. |
| Contributor accounts | `wrangler.contributors.jsonc` | Handles email and Prolific sign-in, adult enrollment, consent and withdrawal. |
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

To run the browser sign-in, contributor and export checks, install Chromium with `npx playwright install --with-deps --only-shell chromium`, then run `npm test`. The tests use temporary local databases, a private test bucket and a simulated email binding. The Prolific checks call a stand-in for Prolific's API and use invented IDs.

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

## Operator configuration

- Pass `--config wrangler.contributors.jsonc` when deploying the contributor Worker and `--config wrangler.export.jsonc` when deploying the export Worker or setting its secret.
- Set the contributor Worker's `SITE_ORIGIN` to its canonical HTTPS origin and `EMAIL_FROM` to a sender on the configured email domain. Replace the local database IDs in the contributor and export configs, apply each database's own migrations, and bind the private R2 bucket. [Cloudflare Email Sending Workers API](https://developers.cloudflare.com/email-service/api/send-emails/workers-api/)
- Sign-up is off by default. Set `CONTRIBUTOR_SIGNUP=true` to enable enrollment and consent. Turning it off also pauses recording authorization. Existing contributors can still sign in to withdraw.
- To let Prolific participants in, set `PROLIFIC_API_TOKEN` as a secret on the contributor Worker. It is the researcher token from [the Prolific integration](../docs/prolific.md), which has full permission over the Prolific account. The Worker uses it for one kind of request only: reading the submission named in an entry link. It goes into no response, cookie or log. For a local run, keep it in `site/.dev.vars`, which is not committed.
- Set `OPERATOR_TOKEN` as a secret on the contributor Worker, as a long random value. It authorizes `POST /operator/withdraw` and nothing else.
- `ENTRY_LIMITER` allows 30 entry checks a minute from one address. Each check spends one request of the Prolific account's API allowance.
- Supply the operator's plain-text terms in `TERMS_TEXT` and an immutable identifier in `TERMS_VERSION`. Change both together whenever the wording changes. Until both are set, the page shows a placeholder and cannot accept consent. Acceptance records are keyed by private account ID and version and timestamped by D1.
- Set `EXPORT_TOKEN` as a secret on the **export Worker**. Give the release job that endpoint credential. Its only data binding is `DATASET`. `GET /export` with `Authorization: Bearer <token>` returns schema-version-1 `speakers` and eligible `sessions` references (`id`, `speaker_a`, `speaker_b`) in one database snapshot. Release assembly must use a fresh export for each release. New speakers initially receive the `train` split. Sessions require both speakers to be eligible and in the same split.

## Recorder and storage contract

Call `await authorizeRecording(request, env)` from `contributor.js` on the server when issuing recording access. It returns the signed-in speaker's code or `null`. Register both speaker codes in the dataset `sessions` table. Every durable original, normalized track and temporary copy belongs under `tracks/<speaker-code>/` in the private bucket, for example `tracks/S0001/SE0001/original.wav`.

A withdrawal commits the permanent code exclusion and request time before touching R2. The request handler deletes a page of objects, and the five-minute scheduled handler drains pending requests and retries failures. A concurrent uploader or normalizer must check the exclusion when finalizing a write and delete a late object if the code has withdrawn. This also applies when completing an already-issued upload.

Withdrawal clears the live email or Prolific id, every login session of the account and outstanding links. The private account ID, versioned consent history and code reservation remain for audit. The dataset keeps the exclusion after audio deletion completes. Anyone enrolling again must verify their email, or enter through a new Prolific study link, and create a new profile.

The Prolific id lives only in the identity database: in `accounts.prolific_pid`, and in `logins.prolific_pid` for the life of a session. The request that opens a study link carries it in its own URL, which Prolific's link format cannot avoid. No page, cookie, redirect, log line or dataset path repeats it, and the dataset database has no column for it. `wrangler.contributors.jsonc` turns no request logging on. Before turning any on, check that it does not record request URLs.

On the Paid plan, D1 Time Travel can retain earlier private records for 30 days. Removing the live email or Prolific id cannot shorten that window. Before a restore, pause recording and exports and preserve the current withdrawal ledger and code reservations. Reapply withdrawals as pending, reconcile reservations and invalidate restored sign-in links and sessions before reopening. R2 deletion is independent of D1 recovery. [Cloudflare D1 Time Travel](https://developers.cloudflare.com/d1/reference/time-travel/)
