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

- The top level of each Worker config is the local configuration. The deployed settings are the `staging` and `production` environments under `env`. Pass `--config` and `--env staging` or `--env production` with every remote Wrangler command, including `secret put`. Without `--env`, Wrangler uses the local bindings.
- Set the contributor Worker's `SITE_ORIGIN` to its canonical HTTPS origin and `EMAIL_FROM` to a sender on the configured email domain. [Cloudflare Email Sending Workers API](https://developers.cloudflare.com/email-service/api/send-emails/workers-api/)
- Sign-up is off by default. Set `CONTRIBUTOR_SIGNUP=true` to enable enrollment and consent. Turning it off also pauses recording authorization. Existing contributors can still sign in to withdraw.
- Supply the operator's plain-text terms in `TERMS_TEXT` and an immutable identifier in `TERMS_VERSION`. Change both together whenever the wording changes. Until both are set, the page shows a placeholder and cannot accept consent. Acceptance records are keyed by private account ID and version and timestamped by D1.
- Set `EXPORT_TOKEN` as a secret on the **export Worker**. Give the release job that endpoint credential. Its only data binding is `DATASET`. `GET /export` with `Authorization: Bearer <token>` returns schema-version-1 `speakers` and eligible `sessions` references (`id`, `speaker_a`, `speaker_b`) in one database snapshot. Release assembly must use a fresh export for each release. New speakers initially receive the `train` split. Sessions require both speakers to be eligible and in the same split.

## Deploy

Staging and production each have their own identity database, dataset database, private bucket and hostnames. Wrangler deploys each Worker under `parley-contributors-<environment>` or `parley-dataset-export-<environment>`. Nothing deploys from CI or on merge. Run the commands in this section from `site/` with the project's Cloudflare credential.

### Before the first deploy

1. Create the databases and buckets the configs name: `parley-identity-staging`, `parley-dataset-staging`, `parley-private-tracks-staging`, and the three with `-production`. Use `npx wrangler d1 create <name>` and `npx wrangler r2 bucket create <name>`.
2. Replace the placeholder database IDs in both configs with the IDs that `d1 create` returns.
3. Replace every hostname that ends in `.invalid`: the custom domains in `routes`, `SITE_ORIGIN` and `EMAIL_FROM`. Each custom domain must belong to a zone in the Cloudflare account, and `SITE_ORIGIN` must be exactly `https://` followed by the contributor Worker's custom domain, with no trailing slash, port or path.
4. Set the secrets for each environment. Repeat the three commands with `--env production`.

   ```sh
   npx wrangler secret put EXPORT_TOKEN --env staging --config wrangler.export.jsonc
   npx wrangler secret put TERMS_VERSION --env staging --config wrangler.contributors.jsonc
   npx wrangler secret put TERMS_TEXT --env staging --config wrangler.contributors.jsonc
   ```

`npm run check:deploy` reads both configs and needs no credential. It fails if a config lacks an environment, if an environment lacks a binding or variable its Worker uses, or if staging and production share a D1 database or an R2 bucket under any binding name. Every D1 binding needs a `database_id` and every R2 binding a `bucket_name`, because Wrangler looks up a database by name when its ID is missing. The check also fails when the two Workers do not bind the same dataset database in an environment, when identity and dataset are the same database, when a custom domain is missing or is not a lowercase hostname, or when `SITE_ORIGIN` is not exactly the HTTPS origin of the contributor Worker's custom domain. CI runs it on every change.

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
- `TERMS_VERSION` and `TERMS_TEXT` are secrets. Their wording stays out of this repository.

### Check after each deploy

```sh
npm run verify -- staging
```

The `deploy` command runs the same four checks. Only the bucket check needs the credential.

| Check | Request | Passes when |
| --- | --- | --- |
| Site loads | `GET /` | 200 with the heading "Contributor sign-in" |
| Sign-up is off | `GET /terms`, signed out | 404 |
| Bucket is private | `wrangler r2 bucket dev-url get` and `wrangler r2 bucket domain list` | The r2.dev address is disabled and no custom domain is connected |
| Export refuses | `GET /export`, no token | 403 |

A 403 also comes back when `EXPORT_TOKEN` was never set. After the first deploy, confirm the secret exists with `npx wrangler secret list --env staging --config wrangler.export.jsonc`.

### Rollback

Roll back the Workers and the databases as separate steps.

1. **Workers.** `npx wrangler rollback --env staging --config wrangler.contributors.jsonc --message "<reason>"` returns the contributor Worker to the version that served before the current one. Run it for `wrangler.export.jsonc` as well. To go back further, pass a version ID from `npx wrangler versions list --env staging --config wrangler.contributors.jsonc`. A rollback changes code and bindings, not data.
2. **Databases.** `npx wrangler d1 time-travel restore DATASET --env staging --config wrangler.contributors.jsonc --timestamp <RFC 3339 time>` restores the dataset database. Use `IDENTITY` for the identity database. The time must lie inside the retention window: 7 days on Workers Free and 30 days on Workers Paid. Before a restore, follow the recovery steps in the last paragraph of the next section. R2 is not restored.
3. Run `npm run verify -- staging` after either step.

## Recorder and storage contract

Call `await authorizeRecording(request, env)` from `contributor.js` on the server when issuing recording access. It returns the signed-in speaker's code or `null`. Register both speaker codes in the dataset `sessions` table. Every durable original, normalized track and temporary copy belongs under `tracks/<speaker-code>/` in the private bucket, for example `tracks/S0001/SE0001/original.wav`.

A withdrawal commits the permanent code exclusion and request time before touching R2. The request handler deletes a page of objects, and the five-minute scheduled handler drains pending requests and retries failures. A concurrent uploader or normalizer must check the exclusion when finalizing a write and delete a late object if the code has withdrawn. This also applies when completing an already-issued upload.

Withdrawal clears the live email, login sessions and outstanding links. The private account ID, versioned consent history and code reservation remain for audit. The dataset keeps the exclusion after audio deletion completes. Anyone enrolling again must verify their email and create a new profile.

On the Paid plan, D1 Time Travel can retain earlier private records for 30 days. Removing the live email cannot shorten that window. Before a restore, pause recording and exports and preserve the current withdrawal ledger and code reservations. Reapply withdrawals as pending, reconcile reservations and invalidate restored sign-in links and sessions before reopening. R2 deletion is independent of D1 recovery. [Cloudflare D1 Time Travel](https://developers.cloudflare.com/d1/reference/time-travel/)
