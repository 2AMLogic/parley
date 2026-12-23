import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import {
  checkDeployConfigs,
  deployTargets,
  findPlaceholders,
  loadDeployConfigs,
} from "../deploy-config.js";
import { checkDeployment } from "../deploy.js";

const contributor = "wrangler.contributors.jsonc";
const exporter = "wrangler.export.jsonc";
const site = "https://site.example.test";
const targets = {
  site,
  exporter: "https://export.example.test",
  bucket: "parley-private-tracks-staging",
};
const disabled = "Public access via the r2.dev URL is disabled.";
const noDomains = "There are no custom domains connected to this bucket.";

function environment(identity, dataset, bucket, origin) {
  return {
    vars: { CONTRIBUTOR_SIGNUP: "false", SITE_ORIGIN: origin, EMAIL_FROM: "signin@example.test" },
    routes: [{ pattern: new URL(origin).hostname, custom_domain: true }],
    d1_databases: [
      { binding: "IDENTITY", database_id: identity },
      { binding: "DATASET", database_id: dataset },
    ],
    r2_buckets: [{ binding: "AUDIO", bucket_name: bucket }],
    ratelimits: [{ name: "LINK_LIMITER" }],
    send_email: [{ name: "EMAIL" }],
  };
}

function valid() {
  const exportWorker = (dataset, domain) => ({
    routes: [{ pattern: domain, custom_domain: true }],
    d1_databases: [{ binding: "DATASET", database_id: dataset }],
  });
  return {
    [contributor]: {
      staging: environment("s1", "s2", "tracks-staging", "https://staging.example.test"),
      production: environment("p1", "p2", "tracks-production", "https://example.test"),
    },
    [exporter]: {
      staging: exportWorker("s2", "export.staging.example.test"),
      production: exportWorker("p2", "export.example.test"),
    },
  };
}

function problems(configs) {
  return checkDeployConfigs(configs).join("\n");
}

function replies(overrides = {}) {
  const known = {
    "/": [200, "<title>Contributor sign-in · Parley</title><h1>Contributor sign-in</h1>"],
    "/terms": [404, ""],
    "/export": [403, ""],
    ...overrides,
  };
  return async (url) => {
    const [status, body] = known[new URL(url).pathname];
    return { status, text: async () => body };
  };
}

const privateBucket = async (args) => ({
  status: 0,
  output: args[2] === "dev-url" ? disabled : noDomains,
});

async function outcomes(options = {}) {
  const results = await checkDeployment(targets, {
    fetch: replies(),
    wrangler: privateBucket,
    ...options,
  });
  return results.map((result) => result.ok);
}

function run(...args) {
  return spawnSync(process.execPath, ["deploy.js", ...args], {
    cwd: fileURLToPath(new URL("..", import.meta.url)),
    encoding: "utf8",
  });
}

test("the committed configs describe two isolated environments for both Workers", () => {
  const configs = loadDeployConfigs();
  assert.deepEqual(checkDeployConfigs(configs), []);
  assert.deepEqual(deployTargets(configs, "staging"), {
    site: "https://staging.parley.invalid",
    exporter: "https://export.staging.parley.invalid",
    bucket: "parley-private-tracks-staging",
  });
  assert.equal(deployTargets(configs, "production").site, "https://parley.invalid");
});

test("every config needs a staging and a production environment", () => {
  const missing = valid();
  delete missing[exporter].production;
  assert.match(problems(missing), new RegExp(`^${exporter} has no production environment$`));
  const none = valid();
  delete none[contributor].staging;
  assert.match(problems(none), new RegExp(`^${contributor} has no staging environment$`));
});

test("an environment needs every binding and variable its Worker uses", () => {
  for (const [file, remove, expected] of [
    [contributor, (env) => env.r2_buckets.splice(0, 1), "is missing AUDIO in r2_buckets"],
    [contributor, (env) => env.d1_databases.splice(0, 1), "is missing IDENTITY in d1_databases"],
    [contributor, (env) => env.send_email.splice(0, 1), "is missing EMAIL in send_email"],
    [contributor, (env) => env.ratelimits.splice(0, 1), "is missing LINK_LIMITER in ratelimits"],
    [contributor, (env) => delete env.vars.SITE_ORIGIN, "is missing SITE_ORIGIN in vars"],
    [contributor, (env) => env.routes.splice(0, 1), "has no custom domain route"],
    [exporter, (env) => env.d1_databases.splice(0, 1), "is missing DATASET in d1_databases"],
  ]) {
    const configs = valid();
    remove(configs[file].staging);
    const found = problems(configs);
    assert.ok(found.includes(`${file} staging ${expected}`), found);
  }
});

test("staging and production never share a database or a bucket", () => {
  for (const [change, expected] of [
    [
      (configs) => (configs[exporter].production.d1_databases[0].database_id = "s2"),
      /staging and production both use D1 database s2/,
    ],
    [
      (configs) => (configs[contributor].production.r2_buckets[0].bucket_name = "tracks-staging"),
      /staging and production both use R2 bucket tracks-staging/,
    ],
    [
      (configs) => (configs[contributor].production.d1_databases[1].database_id = "p1"),
      /wrangler\.contributors\.jsonc production: IDENTITY and DATASET are the same D1 database/,
    ],
  ]) {
    const configs = valid();
    change(configs);
    assert.match(problems(configs), expected);
  }
});

test("each environment binds one dataset database in both Workers", () => {
  const configs = valid();
  configs[exporter].staging.d1_databases[0].database_id = "elsewhere";
  assert.match(
    problems(configs),
    /staging: the contributor and export Workers bind different D1 databases as DATASET \(s2, elsewhere\)/,
  );
});

test("the site origin is the custom domain of its Worker", () => {
  const configs = valid();
  configs[contributor].production.routes[0].pattern = "elsewhere.example.test";
  assert.match(
    problems(configs),
    /SITE_ORIGIN https:\/\/example\.test is not the custom domain elsewhere\.example\.test/,
  );
});

test("placeholder ids and hostnames are reported and real values are not", () => {
  assert.deepEqual(findPlaceholders(valid(), "staging"), []);
  const found = findPlaceholders(loadDeployConfigs(), "staging");
  assert.deepEqual(
    found,
    [
      `${contributor} staging: the IDENTITY database ID is a placeholder`,
      `${contributor} staging: the DATASET database ID is a placeholder`,
      `${contributor} staging: the custom domain is a placeholder`,
      `${contributor} staging: the SITE_ORIGIN host is a placeholder`,
      `${contributor} staging: the EMAIL_FROM host is a placeholder`,
      `${exporter} staging: the DATASET database ID is a placeholder`,
      `${exporter} staging: the custom domain is a placeholder`,
    ],
  );
});

test("the post-deploy checks pass on a healthy environment", async () => {
  assert.deepEqual(await outcomes(), [true, true, true, true]);
});

test("each post-deploy check reports the failure it saw", async () => {
  const cases = [
    [{ fetch: replies({ "/": [404, "Unknown site"] }) }, 0, "GET / returned 404"],
    [{ fetch: replies({ "/": [200, "<h1>Contribute to Parley</h1>"] }) }, 0, "Contribute to Parley"],
    [{ fetch: replies({ "/terms": [200, "terms"] }) }, 1, "GET /terms returned 200"],
    [{ fetch: replies({ "/export": [200, "{}"] }) }, 2, "GET /export returned 200"],
    [
      {
        wrangler: async (args) => ({
          status: 0,
          output: args[2] === "dev-url" ? "Public access is enabled at 'https://pub-x.r2.dev'." : noDomains,
        }),
      },
      3,
      "https://pub-x.r2.dev",
    ],
    [
      {
        wrangler: async (args) => ({
          status: 0,
          output: args[2] === "dev-url" ? disabled : "Domain: tracks.example.test",
        }),
      },
      3,
      "tracks.example.test",
    ],
    [{ wrangler: async () => ({ status: 1, output: "Unable to authorize" }) }, 3, "Unable to authorize"],
  ];
  for (const [options, failed, detail] of cases) {
    const results = await checkDeployment(targets, {
      fetch: replies(),
      wrangler: privateBucket,
      ...options,
    });
    assert.deepEqual(
      results.map((result) => result.ok),
      results.map((_, index) => index !== failed),
      detail,
    );
    assert.ok(results[failed].detail.includes(detail), results[failed].detail);
  }
});

test("the command checks the committed configs without a credential", () => {
  const checked = run("check");
  assert.equal(checked.status, 0, checked.stderr);
  assert.match(checked.stdout, /staging and production are ready/);
  const refused = run("verify", "demo");
  assert.equal(refused.status, 2);
  assert.match(refused.stderr, /Usage: node deploy\.js/);
});

test("the deploy command stops on a placeholder before it reaches Cloudflare", () => {
  const deploy = run("deploy", "staging");
  assert.equal(deploy.status, 1);
  assert.match(deploy.stderr, /placeholder/);
});
