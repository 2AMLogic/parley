import { fileURLToPath } from "node:url";
import { experimental_readRawConfig, unstable_readConfig } from "wrangler";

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

// The other binding types a named environment does not inherit. The check has no rule for them,
// so a config that declares one fails the check.
export const refusedTypes = [
  "ai", "agent_memory", "ai_search", "ai_search_namespaces", "analytics", "analytics_engine_datasets",
  "artifacts", "browser", "cloudchamber", "connect", "containers", "define", "dispatch_namespaces",
  "federated_credentials", "flagship", "hyperdrive", "images", "k2", "kv_namespaces", "media",
  "mtls_certificates", "oidc_tokens", "otlp", "pipelines", "queues", "realtimekit", "secrets",
  "secrets_store_secrets", "services", "stream", "streaming_tail_consumers", "tail_consumers",
  "unsafe", "unsafe_hello_world", "vectorize", "version_metadata", "vpc_networks", "vpc_services",
  "worker_loaders", "workflows",
];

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
const bindings = (config, field) => bindingTypes[field].entries?.(config) ?? config[field] ?? [];
const nameOf = (entry) => entry.name ?? entry.binding;
// A resolved config lists every binding type, so a type counts as declared only when it holds something.
const declared = (value) =>
  Object.values(value ?? {}).some((part) => (part && typeof part === "object" ? Object.keys(part).length : part));

export function loadDeployConfigs() {
  return Object.fromEntries(
    Object.values(workers).map((file) => {
      const config = fileURLToPath(new URL(file, import.meta.url));
      const { rawConfig } = experimental_readRawConfig({ config });
      return [
        file,
        {
          local: unstable_readConfig({ config }),
          ...Object.fromEntries(
            environments.map((env) => [
              env,
              rawConfig.env?.[env] && unstable_readConfig({ config, env }),
            ]),
          ),
        },
      ];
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
      for (const field of refusedTypes)
        if (declared(config?.[field]))
          problems.push(`${file} ${where}: the check has no rule for the ${field} binding type`);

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
      // The review site refuses anything but a number from 0 to 1.
      const rate = config.vars?.SECOND_PASS_RATE;
      if (file === workers.contributor && rate !== undefined && !isSecondPassRate(rate))
        problems.push(
          `${file} ${env}: SECOND_PASS_RATE is ${JSON.stringify(rate)} but must be text from "0" to "1"`,
        );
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
    if (dataset && identity?.database_id === dataset)
      problems.push(`${workers.contributor} ${env}: IDENTITY and DATASET are the same D1 database (${dataset})`);
    if (site && released && dataset !== exported)
      problems.push(
        `${env}: the contributor and export Workers bind different D1 databases as DATASET ` +
          `(${dataset ?? "none"}, ${exported ?? "none"})`,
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
