# Contributor accounts

The contributor Worker handles sign-in, adult enrollment, consent and withdrawal. A second Worker serves the release job through a dataset-only D1 binding.

## Run locally

From `site/`, use Node 24 and Wrangler's local bindings.

```sh
npm ci
npx wrangler d1 migrations apply IDENTITY --local
npx wrangler d1 migrations apply DATASET --local
npx wrangler dev --local --var CONTRIBUTOR_SIGNUP:true
```

Visit `http://localhost:8787` and enter a synthetic email. Wrangler prints the path to the simulated email text. Open its link in the browser that requested it, within 15 minutes. The private session expires after seven days.

To run the browser sign-in, contributor and export checks, install Chromium with `npx playwright install --with-deps --only-shell chromium`, then run `npm test`. The tests use temporary local databases, a private test bucket and a simulated email binding.

## Operator configuration

- Set the contributor Worker's `SITE_ORIGIN` to its canonical HTTPS origin and `EMAIL_FROM` to a sender on the configured email domain. Replace the local database IDs in both Wrangler configs, apply each database's own migrations, and bind the private R2 bucket. [Cloudflare Email Sending Workers API](https://developers.cloudflare.com/email-service/api/send-emails/workers-api/)
- Sign-up is off by default. Set `CONTRIBUTOR_SIGNUP=true` to enable enrollment and consent. Turning it off also pauses recording authorization. Existing contributors can still sign in to withdraw.
- Supply the operator's plain-text terms in `TERMS_TEXT` and an immutable identifier in `TERMS_VERSION`. Change both together whenever the wording changes. Until both are set, the page shows a placeholder and cannot accept consent. Acceptance records are keyed by private account ID and version and timestamped by D1.
- Set `EXPORT_TOKEN` as a secret on the **export Worker**. Give the release job that endpoint credential. Its only data binding is `DATASET`. `GET /export` with `Authorization: Bearer <token>` returns schema-version-1 `speakers` and eligible `sessions` references (`id`, `speaker_a`, `speaker_b`) in one database snapshot. Release assembly must use a fresh export for each release. New speakers initially receive the `train` split. Sessions require both speakers to be eligible and in the same split.

## Recorder and storage contract

Call `await authorizeRecording(request, env)` from `contributor.js` on the server when issuing recording access. It returns the signed-in speaker's code or `null`. Register both speaker codes in the dataset `sessions` table. Every durable original, normalized track and temporary copy belongs under `tracks/<speaker-code>/` in the private bucket, for example `tracks/S0001/SE0001/original.wav`.

A withdrawal commits the permanent code exclusion and request time before touching R2. The request handler deletes a page of objects, and the five-minute scheduled handler drains pending requests and retries failures. A concurrent uploader or normalizer must check the exclusion when finalizing a write and delete a late object if the code has withdrawn. This also applies when completing an already-issued upload.

Withdrawal clears the live email, login sessions and outstanding links. The private account ID, versioned consent history and code reservation remain for audit. The dataset keeps the exclusion after audio deletion completes. Anyone enrolling again must verify their email and create a new profile.

On the Paid plan, D1 Time Travel can retain earlier private records for 30 days. Removing the live email cannot shorten that window. Before a restore, pause recording and exports and preserve the current withdrawal ledger and code reservations. Reapply withdrawals as pending, reconcile reservations and invalidate restored sign-in links and sessions before reopening. R2 deletion is independent of D1 recovery. [Cloudflare D1 Time Travel](https://developers.cloudflare.com/d1/reference/time-travel/)
