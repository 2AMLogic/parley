# Site

This directory contains three Cloudflare Workers. See the [site stack decision](../docs/decisions/0001-stack.md).

| Worker | Wrangler config | Purpose |
| --- | --- | --- |
| Cue-card preview | `wrangler.jsonc` (default) | Serves the generated static files in `dist/`. |
| Contributor accounts | `wrangler.contributors.jsonc` | Handles sign-in, adult enrollment, consent, withdrawal and paired recording rooms. |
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

To run the site's checks, install the Python package (`python -m pip install ..`) and Chromium with `npx playwright install --with-deps chromium`, then run `npm test`. The tests use temporary local databases, a private test bucket and a simulated email binding. The room test needs the full Chromium, which follows each browser context's own microphone permission; the headless shell cannot.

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

Each contributor opens `/room/<session>` signed in. Entry calls `authorizeRecording`, so a signed-out, ineligible or withdrawn contributor, or one without current consent, cannot enter, and a speaker who is not assigned to the room cannot either. The page and `GET /room/<session>/card` hold that speaker's role and half of the card and nothing of the other role. The browser reads its ICE servers from the same JSON.

The call is WebRTC between the two browsers ([stack decision](../docs/decisions/0001-stack.md)). `GET /room/<session>/signal` is a WebSocket to the `Room` Durable Object, which relays the signalling between the two browsers; it refuses a request without the site's own `Origin`. `ROOM_ICE_SERVERS` is a JSON list of `RTCIceServer` values, empty by default: local tests need none. Set it as a secret when it holds credentials. With a TURN server in the list, the call uses the relay only, so neither contributor's browser learns the other's address and a strict NAT or firewall does not block the call. The list reaches the browsers as it is, so its credentials must stay valid for the session; issuing short-lived TURN credentials on the server is left for #95.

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
