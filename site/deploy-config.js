import { fileURLToPath } from "node:url";
import { experimental_readRawConfig, unstable_readConfig } from "wrangler";

export const environments = ["staging", "production"];

export const workers = {
  contributor: "wrangler.contributors.jsonc",
  exporter: "wrangler.export.jsonc",
};

const needs = {
  [workers.contributor]: {
    d1_databases: ["IDENTITY", "DATASET"],
    r2_buckets: ["AUDIO"],
    ratelimits: ["LINK_LIMITER"],
    send_email: ["EMAIL"],
    vars: ["CONTRIBUTOR_SIGNUP", "SITE_ORIGIN", "EMAIL_FROM", "SECOND_PASS_RATE"],
  },
  [workers.exporter]: { d1_databases: ["DATASET"] },
};

const resources = {
  d1_databases: { kind: "D1 database", id: "database_id" },
  r2_buckets: { kind: "R2 bucket", id: "bucket_name" },
};

const isSecondPassRate = (rate) =>
  typeof rate === "string" &&
  rate.trim() !== "" &&
  Number.isFinite(Number(rate)) &&
  Number(rate) >= 0 &&
  Number(rate) <= 1;
const placeholderId = /^00000000-0000-4000-8000-00000000/;
const placeholderHost = (host) => host?.endsWith(".invalid") === true;

const customDomain = (config) => config.routes?.find((route) => route.custom_domain)?.pattern;
const database = (config, binding) => config?.d1_databases?.find((entry) => entry.binding === binding);

export function loadDeployConfigs() {
  return Object.fromEntries(
    Object.keys(needs).map((file) => {
      const config = fileURLToPath(new URL(file, import.meta.url));
      const { rawConfig } = experimental_readRawConfig({ config });
      return [
        file,
        Object.fromEntries(
          environments.map((env) => [
            env,
            rawConfig.env?.[env] && unstable_readConfig({ config, env }),
          ]),
        ),
      ];
    }),
  );
}

export function checkDeployConfigs(configs) {
  const problems = [];
  const users = new Map();
  const shared = (resource, file, env, binding) =>
    users.set(resource, [...(users.get(resource) ?? []), { env, where: `${file} ${env} ${binding}` }]);

  for (const [file, required] of Object.entries(needs)) {
    for (const env of environments) {
      const config = configs[file]?.[env];
      if (!config) {
        problems.push(`${file} has no ${env} environment`);
        continue;
      }
      for (const [field, names] of Object.entries(required)) {
        const entries = config[field] ?? [];
        for (const name of names) {
          const found =
            field === "vars"
              ? entries[name]
              : entries.some((item) => (item.name ?? item.binding) === name);
          if (!found) problems.push(`${file} ${env} is missing ${name} in ${field}`);
        }
      }
      // Text, because a numeric 0 above reads as missing. The review site refuses anything else.
      const rate = config.vars?.SECOND_PASS_RATE;
      if (file === workers.contributor && rate !== undefined && !isSecondPassRate(rate))
        problems.push(
          `${file} ${env}: SECOND_PASS_RATE is ${JSON.stringify(rate)} but must be text from "0" to "1"`,
        );
      // Every binding counts here, not only the ones in `needs`: any of them gives the Worker access.
      for (const [field, { kind, id }] of Object.entries(resources))
        for (const entry of config[field] ?? []) {
          if (entry[id]) shared(`${kind} ${entry[id]}`, file, env, entry.binding);
          else problems.push(`${file} ${env}: ${entry.binding} has no ${id}`);
        }
      const domain = customDomain(config);
      if (!domain) problems.push(`${file} ${env} has no custom domain route`);
      else if (URL.parse("https://" + domain)?.hostname !== domain)
        problems.push(`${file} ${env}: the custom domain ${domain} is not a lowercase hostname`);
      else if (file === workers.contributor) {
        // contributor.js compares this string with the request origin, so a trailing slash is an outage.
        const origin = config.vars?.SITE_ORIGIN;
        if (origin && origin !== "https://" + domain)
          problems.push(
            `${file} ${env}: SITE_ORIGIN is ${origin} but must be exactly https://${domain}`,
          );
      }
    }
  }

  for (const [resource, where] of users) {
    const envs = new Set(where.map((use) => use.env));
    if (envs.size > 1)
      problems.push(
        `${[...envs].join(" and ")} both use ${resource}: ${where.map((use) => use.where).join(", ")}`,
      );
  }

  for (const env of environments) {
    const identity = database(configs[workers.contributor]?.[env], "IDENTITY");
    const dataset = database(configs[workers.contributor]?.[env], "DATASET");
    const released = database(configs[workers.exporter]?.[env], "DATASET");
    if (identity && dataset && identity.database_id === dataset.database_id)
      problems.push(
        `${workers.contributor} ${env}: IDENTITY and DATASET are the same D1 database (${dataset.database_id})`,
      );
    if (dataset && released && dataset.database_id !== released.database_id)
      problems.push(
        `${env}: the contributor and export Workers bind different D1 databases as DATASET ` +
          `(${dataset.database_id}, ${released.database_id})`,
      );
  }
  return problems;
}

export function deployTargets(configs, env) {
  const site = configs[workers.contributor][env];
  return {
    site: site.vars.SITE_ORIGIN,
    exporter: "https://" + customDomain(configs[workers.exporter][env]),
    bucket: site.r2_buckets.find((entry) => entry.binding === "AUDIO").bucket_name,
  };
}

export function findPlaceholders(configs, env) {
  const found = [];
  for (const [file, configured] of Object.entries(configs)) {
    const config = configured[env];
    if (!config) continue;
    for (const { binding, database_id } of config.d1_databases ?? [])
      if (placeholderId.test(database_id))
        found.push(`${file} ${env}: the ${binding} database ID is a placeholder`);
    if (placeholderHost(customDomain(config)))
      found.push(`${file} ${env}: the custom domain is a placeholder`);
    if (file !== workers.contributor) continue;
    const hosts = {
      SITE_ORIGIN: URL.parse(config.vars?.SITE_ORIGIN ?? "")?.hostname,
      EMAIL_FROM: config.vars?.EMAIL_FROM?.split("@").pop(),
    };
    for (const [name, host] of Object.entries(hosts))
      if (placeholderHost(host)) found.push(`${file} ${env}: the ${name} host is a placeholder`);
  }
  return found;
}
