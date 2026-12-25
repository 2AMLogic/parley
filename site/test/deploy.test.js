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
import { checkDeployment, main } from "../deploy.js";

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

function environment(identity, dataset, bucket, origin, limiter) {
  return {
    vars: {
      CONTRIBUTOR_SIGNUP: "false",
      SITE_ORIGIN: origin,
      EMAIL_FROM: "signin@example.test",
      SECOND_PASS_RATE: "0.1",
      TEST_SHARE: "0.1",
      DEV_SHARE: "0",
    },
    routes: [{ pattern: new URL(origin).hostname, custom_domain: true }],
    d1_databases: [
      { binding: "IDENTITY", database_id: identity },
      { binding: "DATASET", database_id: dataset },
    ],
    r2_buckets: [{ binding: "AUDIO", bucket_name: bucket }],
    durable_objects: { bindings: [{ name: "ROOM", class_name: "Room" }] },
    ratelimits: [
      { name: "LINK_LIMITER", namespace_id: `${limiter}1` },
      { name: "ENTRY_LIMITER", namespace_id: `${limiter}2` },
    ],
    send_email: [{ name: "EMAIL" }],
  };
}

function valid() {
  const exportWorker = (dataset, domain, bucket) => ({
    routes: [{ pattern: domain, custom_domain: true }],
    d1_databases: [{ binding: "DATASET", database_id: dataset }],
    r2_buckets: [{ binding: "AUDIO", bucket_name: bucket }],
  });
  return {
    [contributor]: {
      local: environment("l1", "l2", "tracks-local", "http://localhost:8788", "l"),
      staging: environment("s1", "s2", "tracks-staging", "https://staging.example.test", "s"),
      production: environment("p1", "p2", "tracks-production", "https://example.test", "p"),
    },
    [exporter]: {
      local: exportWorker("l2", "localhost", "tracks-local"),
      staging: exportWorker("s2", "export.staging.example.test", "tracks-staging"),
      production: exportWorker("p2", "export.example.test", "tracks-production"),
    },
  };
}

function placeholders() {
  const configs = valid();
  for (const [file, configured] of Object.entries(configs))
    for (const config of Object.values(configured)) {
      config.routes[0].pattern = config.routes[0].pattern.replace("example.test", "parley.invalid");
      for (const entry of config.d1_databases)
        entry.database_id = `00000000-0000-4000-8000-0000000000${entry.database_id}`;
      if (file !== contributor) continue;
      config.vars.SITE_ORIGIN = `https://${config.routes[0].pattern}`;
      config.vars.EMAIL_FROM = "signin@parley.invalid";
    }
  return configs;
}

function problems(configs) {
  return checkDeployConfigs(configs).join("\n");
}

function replies(overrides = {}) {
  const known = {
    "/": [200, "<title>Contributor sign-in · Parley</title><h1>Contributor sign-in</h1>"],
    "/terms": [404, ""],
    "/export": [403, ""],
    "/export/SE0001/T0001.flac": [403, ""],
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

function check() {
  return spawnSync(process.execPath, ["deploy.js", "check"], {
    cwd: fileURLToPath(new URL("..", import.meta.url)),
    encoding: "utf8",
  });
}

async function command(t, args, { configs = valid(), wrangler = privateBucket } = {}) {
  const lines = [];
  const print = (line) => lines.push(line);
  t.mock.method(console, "log", print);
  t.mock.method(console, "error", print);
  const calls = [];
  const running = main(args, {
    load: () => configs,
    fetch: replies(),
    wrangler: async (words) => {
      calls.push(words.join(" "));
      return wrangler(words);
    },
  });
  const status = await running.catch((error) => error.message);
  return { status, calls, output: lines.join("\n") };
}

test("the committed configs describe two isolated environments for both Workers", () => {
  const configs = loadDeployConfigs();
  assert.deepEqual(checkDeployConfigs(configs), []);
  const staging = deployTargets(configs, "staging");
  const production = deployTargets(configs, "production");
  for (const url of [staging.site, staging.exporter, production.site, production.exporter])
    assert.equal(new URL(url).origin, url);
  assert.ok(staging.bucket && production.bucket);
});

test("the post-deploy checks visit the addresses and bucket of the chosen environment", () => {
  assert.deepEqual(deployTargets(valid(), "staging"), {
    site: "https://staging.example.test",
    exporter: "https://export.staging.example.test",
    bucket: "tracks-staging",
  });
  assert.equal(deployTargets(valid(), "production").site, "https://example.test");
});

test("every config needs a staging and a production environment", () => {
  const missing = valid();
  delete missing[exporter].production;
  assert.match(problems(missing), new RegExp(`^${exporter} has no production environment$`));
  const none = valid();
  delete none[contributor].staging;
  assert.match(problems(none), new RegExp(`^${contributor} has no staging environment$`));
});

test("an environment needs every binding and variable the top level declares", () => {
  for (const [file, remove, expected] of [
    [contributor, (env) => env.r2_buckets.splice(0, 1), "is missing AUDIO in r2_buckets"],
    [contributor, (env) => env.d1_databases.splice(0, 1), "is missing IDENTITY in d1_databases"],
    [contributor, (env) => env.send_email.splice(0, 1), "is missing EMAIL in send_email"],
    [contributor, (env) => env.ratelimits.splice(0, 1), "is missing LINK_LIMITER in ratelimits"],
    [contributor, (env) => env.ratelimits.pop(), "is missing ENTRY_LIMITER in ratelimits"],
    [contributor, (env) => delete env.durable_objects, "is missing ROOM in durable_objects"],
    [contributor, (env) => delete env.vars.SITE_ORIGIN, "is missing SITE_ORIGIN in vars"],
    [contributor, (env) => delete env.vars.SECOND_PASS_RATE, "is missing SECOND_PASS_RATE in vars"],
    [contributor, (env) => delete env.vars.TEST_SHARE, "is missing TEST_SHARE in vars"],
    [contributor, (env) => delete env.vars.DEV_SHARE, "is missing DEV_SHARE in vars"],
    [contributor, (env) => env.routes.splice(0, 1), "has no custom domain route"],
    [exporter, (env) => env.d1_databases.splice(0, 1), "is missing DATASET in d1_databases"],
    [exporter, (env) => env.r2_buckets.splice(0, 1), "is missing AUDIO in r2_buckets"],
  ]) {
    const configs = valid();
    remove(configs[file].staging);
    const found = problems(configs);
    assert.ok(found.includes(`${file} staging ${expected}`), found);
  }
});

test("the second-pass rate and the split shares are text from 0 to 1", () => {
  for (const name of ["SECOND_PASS_RATE", "TEST_SHARE", "DEV_SHARE"]) {
    for (const share of ["0", "1", "0.1", "0.25"]) {
      const configs = valid();
      // The other split share is 0, so that the sum of the two stays in range.
      Object.assign(configs[contributor].production.vars, { TEST_SHARE: "0", [name]: share });
      assert.equal(problems(configs), "", `${name} ${share}`);
    }
    for (const share of ["1.5", "-0.1", "", " ", "abc", "10%", 0, 0.5, null])
      for (const environment of ["staging", "production"]) {
        const configs = valid();
        configs[contributor][environment].vars[name] = share;
        assert.ok(problems(configs).includes(
          `${contributor} ${environment}: ${name} is ${JSON.stringify(share)} but must be text from "0" to "1"`,
        ));
      }
  }
});

test("the test and dev shares add up to no more than 1", () => {
  for (const environment of ["staging", "production"]) {
    for (const [TEST_SHARE, DEV_SHARE] of [["0.7", "0.3"], ["1", "0"], ["0", "1"]]) {
      const configs = valid();
      Object.assign(configs[contributor][environment].vars, { TEST_SHARE, DEV_SHARE });
      assert.equal(problems(configs), "", `${TEST_SHARE} ${DEV_SHARE}`);
    }
    for (const [TEST_SHARE, DEV_SHARE] of [["0.75", "0.5"], ["1", "0.1"], ["0.1", "1"]]) {
      const configs = valid();
      Object.assign(configs[contributor][environment].vars, { TEST_SHARE, DEV_SHARE });
      assert.equal(
        problems(configs),
        `${contributor} ${environment}: TEST_SHARE ${TEST_SHARE} and DEV_SHARE ${DEV_SHARE} add up to more than 1`,
      );
    }
  }
});

test("a variable that is present but not a string is reported as that", () => {
  for (const [value, expected] of [
    [false, "CONTRIBUTOR_SIGNUP in vars is false, not a string"],
    [0, "CONTRIBUTOR_SIGNUP in vars is 0, not a string"],
    [null, "CONTRIBUTOR_SIGNUP in vars is null, not a string"],
    ["", "CONTRIBUTOR_SIGNUP in vars is empty"],
  ]) {
    const configs = valid();
    configs[contributor].staging.vars.CONTRIBUTOR_SIGNUP = value;
    assert.equal(problems(configs), `${contributor} staging: ${expected}`);
  }
});

test("a field the check has no rule for fails it by name", () => {
  for (const [field, value] of [
    ["kv_namespaces", [{ binding: "CACHE", id: "kv" }]],
    ["kv_namespaces", []],
    ["k2", [{ binding: "EVENTS", stream: "events" }]],
    ["version_metadata", { binding: "VERSION" }],
    ["observability", { enabled: true }],
    ["d1_database", [{ binding: "IDENTITY", database_id: "i1" }]],
  ])
    for (const file of [contributor, exporter])
      for (const where of ["local", "staging", "production"]) {
        const configs = valid();
        configs[file][where][field] = value;
        assert.equal(problems(configs), `${file} ${where}: the check has no rule for ${field}`);
      }
});

test("staging and production never share a database, a bucket or a rate limiter namespace", () => {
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
      (configs) => (configs[contributor].production.ratelimits[0].namespace_id = "s1"),
      /staging and production both use rate limiter namespace s1: .*staging LINK_LIMITER, .*production LINK_LIMITER$/,
    ],
    // Limiters with different names share their counters when their namespace is the same.
    [
      (configs) => (configs[contributor].production.ratelimits[1].namespace_id = "s1"),
      /staging and production both use rate limiter namespace s1: .*staging LINK_LIMITER, .*production ENTRY_LIMITER$/,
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

test("an identity database without an ID is not reported as the dataset database", () => {
  const missing = `${contributor} staging: IDENTITY has no database_id`;
  const elsewhere =
    "staging: the contributor and export Workers bind different D1 databases as DATASET (none, s2)";
  for (const [change, expected] of [
    [(databases) => databases.pop(), [`${contributor} staging is missing DATASET in d1_databases`, missing]],
    [
      (databases) => delete databases[1].database_id,
      [missing, `${contributor} staging: DATASET has no database_id`],
    ],
  ]) {
    const configs = valid();
    const { d1_databases } = configs[contributor].staging;
    delete d1_databases[0].database_id;
    change(d1_databases);
    assert.deepEqual(checkDeployConfigs(configs), [...expected, elsewhere]);
  }
});

test("a binding the top level does not declare still cannot reach the other environment", () => {
  for (const [field, extra, resource] of [
    ["d1_databases", { binding: "ALSO_DATASET", database_id: "s2" }, "D1 database s2"],
    ["r2_buckets", { binding: "ALSO_AUDIO", bucket_name: "tracks-staging" }, "R2 bucket tracks-staging"],
  ])
    for (const file of [contributor, exporter]) {
      const configs = valid();
      const { production } = configs[file];
      production[field] = [...(production[field] ?? []), extra];
      const found = problems(configs);
      assert.ok(found.startsWith(`staging and production both use ${resource}: `), found);
      assert.ok(found.includes(`${file} production ${extra.binding}`), found);
    }
});

test("every D1, R2 and rate limiter binding names its resource by the identifier that is compared", () => {
  for (const [field, extra, expected] of [
    // Wrangler connects a binding without an ID to the existing database of that name.
    ["d1_databases", { binding: "ALSO_DATASET", database_name: "dataset-staging" }, "ALSO_DATASET has no database_id"],
    ["r2_buckets", { binding: "ALSO_AUDIO" }, "ALSO_AUDIO has no bucket_name"],
    ["ratelimits", { name: "ALSO_LIMITER" }, "ALSO_LIMITER has no namespace_id"],
  ])
    for (const file of [contributor, exporter]) {
      const configs = valid();
      const { production } = configs[file];
      production[field] = [...(production[field] ?? []), extra];
      assert.equal(problems(configs), `${file} production: ${expected}`);
    }
});

test("each environment binds one dataset database in both Workers", () => {
  const configs = valid();
  configs[exporter].staging.d1_databases[0].database_id = "elsewhere";
  assert.match(
    problems(configs),
    /staging: the contributor and export Workers bind different D1 databases as DATASET \(s2, elsewhere\)/,
  );
  // A binding removed from every block of a config leaves the two Workers bound to different databases.
  const unbound = valid();
  for (const block of Object.values(unbound[exporter])) delete block.d1_databases;
  assert.match(
    problems(unbound),
    /production: the contributor and export Workers bind different D1 databases as DATASET \(p2, none\)/,
  );
});

test("each environment binds one audio bucket in both Workers", () => {
  const configs = valid();
  configs[exporter].staging.r2_buckets[0].bucket_name = "elsewhere";
  assert.match(
    problems(configs),
    /staging: the contributor and export Workers bind different R2 buckets as AUDIO \(tracks-staging, elsewhere\)/,
  );
  // The audio route of the export Worker reads the bucket the contributor Worker wrote into.
  const unbound = valid();
  for (const block of Object.values(unbound[exporter])) delete block.r2_buckets;
  assert.match(
    problems(unbound),
    /production: the contributor and export Workers bind different R2 buckets as AUDIO \(tracks-production, none\)/,
  );
});

test("the site origin is exactly the HTTPS origin of its Worker's custom domain", () => {
  const withOrigin = (origin) => {
    const configs = valid();
    configs[contributor].production.vars.SITE_ORIGIN = origin;
    return problems(configs);
  };
  assert.equal(withOrigin("https://example.test"), "");
  for (const origin of [
    "https://example.test/",
    "https://example.test/start",
    "https://example.test:443",
    "https://example.test:8443",
    "https://Example.test",
    "http://example.test",
    "https://elsewhere.example.test",
    "example.test",
  ])
    assert.equal(
      withOrigin(origin),
      `${contributor} production: SITE_ORIGIN is ${origin} but must be exactly https://example.test`,
    );
});

test("a custom domain is a lowercase hostname", () => {
  for (const file of [contributor, exporter])
    for (const domain of ["Example.test", "example.test/start", "example.test:8443", "https://example.test"]) {
      const configs = valid();
      configs[file].production.routes[0].pattern = domain;
      assert.equal(
        problems(configs),
        `${file} production: the custom domain ${domain} is not a lowercase hostname`,
      );
    }
});

test("placeholder ids and hostnames are reported and real values are not", () => {
  assert.deepEqual(findPlaceholders(valid(), "staging"), []);
  const found = findPlaceholders(placeholders(), "staging");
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
  assert.deepEqual(await outcomes(), [true, true, true, true, true]);
});

test("each post-deploy check reports the failure it saw", async () => {
  const cases = [
    [{ fetch: replies({ "/": [404, "Unknown site"] }) }, 0, "GET / returned 404"],
    [{ fetch: replies({ "/": [200, "<h1>Contribute to Parley</h1>"] }) }, 0, "Contribute to Parley"],
    [{ fetch: replies({ "/terms": [200, "terms"] }) }, 1, "GET /terms returned 200"],
    [{ fetch: replies({ "/export": [200, "{}"] }) }, 2, "GET /export returned 200"],
    [{ fetch: replies({ "/export/SE0001/T0001.flac": [200, "audio"] }) }, 3, "GET /export/SE0001/T0001.flac returned 200"],
    [
      {
        wrangler: async (args) => ({
          status: 0,
          output: args[2] === "dev-url" ? "Public access is enabled at 'https://pub-x.r2.dev'." : noDomains,
        }),
      },
      4,
      "https://pub-x.r2.dev",
    ],
    [
      {
        wrangler: async (args) => ({
          status: 0,
          output: args[2] === "dev-url" ? disabled : "Domain: tracks.example.test",
        }),
      },
      4,
      "tracks.example.test",
    ],
    [{ wrangler: async () => ({ status: 1, output: "Unable to authorize" }) }, 4, "Unable to authorize"],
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
  const checked = check();
  assert.equal(checked.status, 0, checked.stderr);
  assert.match(checked.stdout, /staging and production are ready/);
});

test("the command refuses an environment it does not know", async (t) => {
  for (const args of [["verify", "demo"], ["deploy"], []]) {
    const refused = await command(t, args);
    assert.equal(refused.status, 2);
    assert.deepEqual(refused.calls, []);
    assert.match(refused.output, /Usage: node deploy\.js/);
  }
});

test("the deploy command stops before it reaches Cloudflare", async (t) => {
  const slash = valid();
  slash[contributor].staging.vars.SITE_ORIGIN += "/";
  for (const [configs, reason] of [
    [placeholders(), /the IDENTITY database ID is a placeholder/],
    [slash, /SITE_ORIGIN is https:\/\/staging\.example\.test\/ but must be exactly/],
  ]) {
    const stopped = await command(t, ["deploy", "staging"], { configs });
    assert.equal(stopped.status, 1);
    assert.deepEqual(stopped.calls, []);
    assert.match(stopped.output, reason);
  }
});

test("the deploy command migrates, deploys both Workers and then checks the environment", async (t) => {
  const steps = [
    `d1 migrations apply IDENTITY --remote --env staging --config ${contributor}`,
    `d1 migrations apply DATASET --remote --env staging --config ${contributor}`,
    `deploy --env staging --config ${contributor}`,
    `deploy --env staging --config ${exporter}`,
  ];
  const deployed = await command(t, ["deploy", "staging"]);
  assert.equal(deployed.status, 0, deployed.output);
  assert.deepEqual(deployed.calls, [
    ...steps,
    "r2 bucket dev-url get tracks-staging",
    "r2 bucket domain list tracks-staging",
  ]);
  const failed = await command(t, ["deploy", "staging"], { wrangler: async () => ({ status: 1 }) });
  assert.equal(failed.status, "wrangler d1 failed");
  assert.deepEqual(failed.calls, steps.slice(0, 1));
});
