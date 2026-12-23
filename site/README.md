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

To run the browser sign-in, contributor, export and recorder checks, install Chromium with `npx playwright install --with-deps --only-shell chromium` and ingest with `python -m pip install --group ../pyproject.toml:ingest ..` (pip 25.1 or later), then run `npm test`. The tests use temporary local databases, a private test bucket and a simulated email binding.

## Record a microphone

`/recorder.js` is an ES module that records the contributor's own microphone on their device and works out where the track falls on the session clock. `recorderPanel(language)` in `pages.js` is its place on the session screen, in English or Spanish. No page uses them yet: #95 connects them to the room (#92) and the upload (#94).

```js
const { Recorder, SessionClock, microphone, showStatus } = await import("/recorder.js");

const recorder = new Recorder(new SessionClock(zero));
showStatus(document.querySelector(".recorder"), recorder);
const stream = await navigator.mediaDevices.getUserMedia({ audio: microphone });
await recorder.start(stream);      // from a tap or click
recorder.watch(peerConnection);    // again for each new RTCPeerConnection
const { audio, duration, offset, sampleRate } = await recorder.stop();
// Send recorder.recording as often as it takes. Then, once storage has the whole track:
recorder.acknowledge();
```

- **`zero` is the start of the session clock**, in server milliseconds (`Date.now()` in the Worker). The server must give both participants the same value, from before either starts recording. Offsets count from it.
- **Only the stream passed to `start` is recorded.** Give the same stream to the call, so the page opens the microphone once. The call compresses its own copy.
- **`microphone` turns the browser's voice processing off**, echo cancellation included. A contributor without headphones would record their partner from the loudspeaker.
- **`audio` is a mono 16-bit PCM WAV `Blob`** at the rate the device captured, about 5.8 MB a minute at 48 kHz. `offset` and `duration` are in seconds, as in [ingest's upload metadata](../docs/ingest.md#the-upload-metadata).
- **The audio stays in the page until `acknowledge()`**, and the browser warns before the page is closed. Closing or reloading the page loses it.
- **The page needs `connect-src 'self'`** in its Content-Security-Policy, to read `GET /clock`.

The network plays no part in capturing, so a lost connection leaves no gap. If the device itself stops the microphone, as a phone call does, the panel says so and silence takes the place of what was missed, which keeps the rest in time.

### Alignment

Every 30 seconds the recorder asks `/clock` for the server's time, and it stamps the audio as it is captured. From the two it measures how fast the device's audio clock really runs, and writes that rate in the WAV header, for example 48003 Hz. The samples are not changed. Without this, two ordinary devices can drift apart by more than 50 ms in 15 minutes. A moment in a track is at `offset + frame / sample rate` on the session clock.

What it cannot see is the delay inside a device between the microphone and the browser, which differs between devices. The device run in #95 measures that.

`test/recorder.test.js` is a fixture with two inputs. One test simulates 15 minutes on two devices with different clocks. The other records two browsers in a real call for 24 seconds, through an outage and an interruption. Both read the files back with ingest and report the difference between the tracks at two cues. To record a full session in real time:

```sh
RECORDING_SECONDS=900 node --test --test-name-pattern="own microphone" test/recorder.test.js
```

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
