import { fileURLToPath } from "node:url";
import { experimental_readRawConfig } from "wrangler";

export const environments = ["staging", "production"];

export const workers = {
  contributor: "wrangler.contributors.jsonc",
  exporter: "wrangler.export.jsonc",
};

// The binding types the check has rules for. `kind` and `id` name the resource outside the
// Worker that staging and production must not share.
export const bindingTypes = {
  vars: {
    entries: (config) => Object.entries(config.vars ?? {}).map(([name, value]) => ({ name, value })),
  },
  d1_databases: { kind: "D1 database", id: "database_id" },
  r2_buckets: { kind: "R2 bucket", id: "bucket_name" },
  ratelimits: { kind: "rate limiter namespace", id: "namespace_id" },
  send_email: {},
  durable_objects: { entries: (config) => config.durable_objects?.bindings ?? [] },
};

const inheritedFields = [
  "$schema", "assets", "compatibility_date", "compatibility_flags", "dev", "env", "main",
  "migrations", "name", "routes", "triggers",
];
const knownFields = new Set([...Object.keys(bindingTypes), ...inheritedFields]);

const isShare = (share) =>
  typeof share === "string" &&
  share.trim() !== "" &&
  Number.isFinite(Number(share)) &&
  Number(share) >= 0 &&
  Number(share) <= 1;

const placeholderId = /^00000000-0000-4000-8000-00000000/;
const placeholderHost = (host) => host?.endsWith(".invalid") === true;

const customDomain = (config) => config.routes?.find((route) => route.custom_domain)?.pattern;
const database = (config, binding) => config?.d1_databases?.find((entry) => entry.binding === binding);
const bucket = (config, binding) => config?.r2_buckets?.find((entry) => entry.binding === binding);
const bindings = (config, field) => bindingTypes[field].entries?.(config) ?? config[field] ?? [];
const nameOf = (entry) => entry.name ?? entry.binding;
const shares = ["SECOND_PASS_RATE", "TEST_SHARE", "DEV_SHARE"];

export function loadDeployConfigs() {
  return Object.fromEntries(
    Object.values(workers).map((file) => {
      const config = fileURLToPath(new URL(file, import.meta.url));
      const { rawConfig } = experimental_readRawConfig({ config });
      return [file, { local: rawConfig, ...rawConfig.env }];
    }),
  );
}

export function checkDeployConfigs(configs) {
  const problems = [];
  const users = new Map();
  const shared = (resource, file, env, binding) =>
    users.set(resource, [...(users.get(resource) ?? []), { env, where: `${file} ${env} ${binding}` }]);

  for (const [file, configured] of Object.entries(configs)) {
    const blocks = { local: {}, ...configured };
    for (const [where, config] of Object.entries(blocks))
      for (const field of Object.keys(config ?? {}))
        if (!knownFields.has(field))
          problems.push(`${file} ${where}: the check has no rule for ${field}`);

    for (const env of environments) {
      const config = configured[env];
      if (!config) {
        problems.push(`${file} has no ${env} environment`);
        continue;
      }
      for (const [field, { kind, id }] of Object.entries(bindingTypes)) {
        const bound = bindings(config, field);
        const present = new Set(bound.map(nameOf));
        for (const entry of bindings(blocks.local, field))
          if (!present.has(nameOf(entry)))
            problems.push(`${file} ${env} is missing ${nameOf(entry)} in ${field}`);
        if (!id) continue;
        for (const entry of bound)
          if (entry[id]) shared(`${kind} ${entry[id]}`, file, env, nameOf(entry));
          else problems.push(`${file} ${env}: ${nameOf(entry)} has no ${id}`);
      }
      // The Workers compare variables as strings; an empty one slips past the origin rule below.
      for (const { name, value } of bindings(config, "vars"))
        if (typeof value !== "string")
          problems.push(`${file} ${env}: ${name} in vars is ${JSON.stringify(value)}, not a string`);
        else if (!value) problems.push(`${file} ${env}: ${name} in vars is empty`);
      // The review site and sign-up refuse anything but a number from 0 to 1.
      if (file === workers.contributor) {
        for (const name of shares) {
          const share = config.vars?.[name];
          if (share !== undefined && !isShare(share))
            problems.push(
              `${file} ${env}: ${name} is ${JSON.stringify(share)} but must be text from "0" to "1"`,
            );
        }
        // One draw at sign-up is split between test and dev.
        const { TEST_SHARE: test, DEV_SHARE: dev } = config.vars ?? {};
        if (isShare(test) && isShare(dev) && Number(test) + Number(dev) > 1)
          problems.push(
            `${file} ${env}: TEST_SHARE ${test} and DEV_SHARE ${dev} add up to more than 1`,
          );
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
    const site = configs[workers.contributor]?.[env];
    const released = configs[workers.exporter]?.[env];
    const identity = database(site, "IDENTITY");
    const dataset = database(site, "DATASET")?.database_id;
    const exported = database(released, "DATASET")?.database_id;
    const audio = bucket(site, "AUDIO")?.bucket_name;
    const exportedAudio = bucket(released, "AUDIO")?.bucket_name;
    if (dataset && identity?.database_id === dataset)
      problems.push(`${workers.contributor} ${env}: IDENTITY and DATASET are the same D1 database (${dataset})`);
    if (site && released && dataset !== exported)
      problems.push(
        `${env}: the contributor and export Workers bind different D1 databases as DATASET ` +
          `(${dataset ?? "none"}, ${exported ?? "none"})`,
      );
    // The export Worker serves a track from the bucket the contributor Worker records into.
    if (site && released && audio !== exportedAudio)
      problems.push(
        `${env}: the contributor and export Workers bind different R2 buckets as AUDIO ` +
          `(${audio ?? "none"}, ${exportedAudio ?? "none"})`,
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
