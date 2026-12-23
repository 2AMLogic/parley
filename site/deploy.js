import { spawnSync } from "node:child_process";
import { fileURLToPath, pathToFileURL } from "node:url";
import {
  checkDeployConfigs,
  deployTargets,
  environments,
  findPlaceholders,
  loadDeployConfigs,
  workers,
} from "./deploy-config.js";

const disabled = "Public access via the r2.dev URL is disabled.";
const noDomains = "There are no custom domains connected to this bucket.";

export async function checkDeployment(
  { site, exporter, bucket },
  { fetch = globalThis.fetch, wrangler = runWrangler } = {},
) {
  const visit = async (url) => {
    const response = await fetch(url, { redirect: "manual" });
    return { status: response.status, text: await response.text() };
  };
  const home = await visit(site + "/");
  const terms = await visit(site + "/terms");
  const released = await visit(exporter + "/export");
  const track = await visit(exporter + "/export/SE0001/T0001.flac");
  const address = await wrangler(["r2", "bucket", "dev-url", "get", bucket], true);
  const domains = await wrangler(["r2", "bucket", "domain", "list", bucket], true);
  const closed = (run) => run.status === 0 && run.output.includes(disabled);
  const unconnected = (run) => run.status === 0 && run.output.includes(noDomains);
  const privateBucket = closed(address) && unconnected(domains);
  const heading = home.text.match(/<h1>(.*?)<\/h1>/)?.[1];
  return [
    {
      check: "the site loads",
      ok: home.status === 200 && heading === "Contributor sign-in",
      detail: `GET / returned ${home.status}${heading ? ` with heading "${heading}"` : ""}`,
    },
    {
      check: "sign-up is off",
      ok: terms.status === 404,
      detail: `GET /terms returned ${terms.status}`,
    },
    {
      check: "the export endpoint refuses a request without its token",
      ok: released.status === 403,
      detail: `GET /export returned ${released.status}`,
    },
    {
      check: "the audio route refuses a request without its token",
      ok: track.status === 403,
      detail: `GET /export/SE0001/T0001.flac returned ${track.status}`,
    },
    {
      check: "the audio bucket is not publicly readable",
      ok: privateBucket,
      detail: privateBucket
        ? "the r2.dev address is disabled and no custom domain is connected"
        : `${address.output.trim()}\n${domains.output.trim()}`.trim(),
    },
  ];
}

function runWrangler(args, capture) {
  const result = spawnSync("npx", ["wrangler", ...args], {
    cwd: fileURLToPath(new URL(".", import.meta.url)),
    encoding: "utf8",
    shell: process.platform === "win32",
    stdio: capture ? ["ignore", "pipe", "pipe"] : "inherit",
  });
  return {
    status: result.status,
    output: capture ? (result.stdout ?? "") + (result.stderr ?? "") : "",
  };
}

export async function main(
  [command, environment],
  { load = loadDeployConfigs, fetch, wrangler = runWrangler } = {},
) {
  const allowed =
    command === "check" ||
    (["deploy", "verify"].includes(command) && environments.includes(environment));
  if (!allowed) {
    console.error(
      `Usage: node deploy.js check | deploy <${environments.join("|")}> | verify <${environments.join("|")}>`,
    );
    return 2;
  }

  const configs = load();
  const problems = checkDeployConfigs(configs);
  if (command === "deploy") problems.push(...findPlaceholders(configs, environment));
  if (problems.length) {
    const what =
      command === "check" ? "The committed configs are not ready" : `${command} ${environment} stopped`;
    console.error(`${what}:`);
    for (const problem of problems) console.error("  " + problem);
    return 1;
  }
  if (command === "check") {
    console.log("staging and production are ready in both configs");
    return 0;
  }

  if (command === "deploy") {
    const step = async (args) => {
      if ((await wrangler(args)).status !== 0) throw new Error(`wrangler ${args[0]} failed`);
    };
    const target = ["--env", environment];
    for (const binding of ["IDENTITY", "DATASET"])
      await step([
        "d1",
        "migrations",
        "apply",
        binding,
        "--remote",
        ...target,
        "--config",
        workers.contributor,
      ]);
    for (const config of Object.values(workers))
      await step(["deploy", ...target, "--config", config]);
  }

  const results = await checkDeployment(deployTargets(configs, environment), { fetch, wrangler });
  for (const { check, ok, detail } of results)
    console.log(`${ok ? "PASS" : "FAIL"}  ${check}${ok ? ` (${detail})` : ":\n" + detail}`);
  if (results.some((result) => !result.ok)) {
    console.error(`A post-deploy check failed on ${environment}.`);
    return 1;
  }
  console.log(`All ${results.length} post-deploy checks pass on ${environment}.`);
  return 0;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href)
  main(process.argv.slice(2))
    .catch((error) => {
      console.error(error.message);
      return 1;
    })
    .then((code) => {
      process.exitCode = code;
    });
