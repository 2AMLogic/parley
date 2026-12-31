// Local operator entry point for payouts: rates, acceptance and the monthly CSV. It is not a
// route of any Worker, so only someone with the database bindings can run it.
// site/README.md, "Payouts", documents the commands and the units.
import { link, lstat, mkdtemp, realpath, rm, writeFile } from "node:fs/promises";
import { basename, dirname, join, resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { parseArgs } from "node:util";
import { getPlatformProxy } from "wrangler";

export const TASK_TYPES = ["recording", "transcription", "translation", "no_speech", "second_pass"];
const CONTRIBUTOR = /^[SR]\d{4}$/;
const UNKNOWN_IDENTITY = { paid_through: "unknown", email: "", prolific_pid: "" };
const COLUMNS = [
  "month",
  "contributor",
  "paid_through",
  "email",
  "prolific_pid",
  "task_type",
  "unit",
  "rate",
  "accepted",
  "rejected",
  "undecided",
  "unmeasured_tracks",
  "amount",
  "pay_directly",
];

// One row per piece of work, derived from what the recorder and the review workspace saved, so
// that a retry adds nothing. The item is a track id for a recording and a segment id otherwise.
// The quantity is measured seconds for a recording (null until measured) and one segment otherwise.
// It is a query here rather than a view, so that the payout migration only adds tables.
const PAYOUT_WORK = `WITH payout_work AS (
  SELECT w.task_type, w.session, w.item, w.contributor, w.quantity,
         date(w.completed_at, 'unixepoch') AS day, COALESCE(d.status, 'undecided') AS status
  FROM (
    SELECT 'recording' AS task_type, t.session, t.id AS item, t.speaker AS contributor,
           m.seconds AS quantity, t.completed_at
    FROM tracks t LEFT JOIN track_measurements m ON m.session=t.session AND m.track=t.id
    WHERE t.completed_at IS NOT NULL
    UNION ALL
    SELECT type, session, segment, reviewer, 1, completed_at FROM review_work
  ) w
  LEFT JOIN work_decisions d ON d.task_type=w.task_type AND d.session=w.session AND d.item=w.item
)`;

function requireInput(ok, message) {
  if (!ok) throw new Error(message);
}

const checkMonth = (month) =>
  requireInput(/^\d{4}-(0[1-9]|1[0-2])$/.test(month ?? ""), "Name the month as YYYY-MM");
const checkType = (type) => requireInput(TASK_TYPES.includes(type), `Task types are ${TASK_TYPES.join(", ")}`);

// Add the rate for one task type from a date. A stored rate is changed only with `replace`,
// because that changes the totals of work already exported.
export async function setRate(env, { type, amount, from, replace = false }) {
  checkType(type);
  requireInput(/^\d{1,6}(\.\d{1,6})?$/.test(amount ?? ""), "An amount is a number such as 0.25, up to six decimals");
  const date = new Date(from + "T00:00:00Z");
  requireInput(
    /^\d{4}-\d\d-\d\d$/.test(from ?? "") && !Number.isNaN(date.getTime()) && date.toISOString().startsWith(from),
    "Name the first day the rate applies as YYYY-MM-DD",
  );
  const [whole, fraction = ""] = amount.split(".");
  const micros = Number(whole) * 1_000_000 + Number(fraction.padEnd(6, "0"));
  const saved = await env.DATASET.prepare(
    `INSERT INTO pay_rates(task_type, effective_from, micros) VALUES (?1, ?2, ?3)
    ON CONFLICT(task_type, effective_from) DO UPDATE SET micros=?3 WHERE ?4 OR micros=?3`,
  )
    .bind(type, from, micros, Number(replace))
    .run();
  requireInput(saved.meta.changes, `A different ${type} rate already starts on ${from}. Pass --replace to change it`);
}

// Accept or reject a contributor's work of one month, narrowed by task type, session and item.
// Work that already has a decision keeps it unless `change` is given.
export async function decide(env, { status, month, contributor, type, session, item, change = false }) {
  requireInput(["accepted", "rejected"].includes(status), "Work is accepted or rejected");
  checkMonth(month);
  requireInput(CONTRIBUTOR.test(contributor ?? ""), "Name the contributor by code, such as S0001 or R0001");
  if (type !== undefined) checkType(type);
  const { meta } = await env.DATASET.prepare(
    `${PAYOUT_WORK}
    INSERT INTO work_decisions(task_type, session, item, status)
    SELECT task_type, session, item, ?1 FROM payout_work
    WHERE substr(day, 1, 7)=?2 AND contributor=?3 AND (?4 IS NULL OR task_type=?4)
      AND (?5 IS NULL OR session=?5) AND (?6 IS NULL OR item=?6)
    ON CONFLICT(task_type, session, item) DO UPDATE SET status=?1, decided_at=unixepoch()
      WHERE ?7 AND status<>?1`,
  )
    .bind(status, month, contributor, type ?? null, session ?? null, item ?? null, Number(change))
    .run();
  return meta.changes;
}

function monthWorkQuery(env, month) {
  checkMonth(month);
  return env.DATASET.prepare(
    `${PAYOUT_WORK}
    SELECT * FROM payout_work WHERE substr(day, 1, 7)=?
    ORDER BY contributor, task_type, session, item`,
  ).bind(month);
}

export async function monthWork(env, month) {
  const { results } = await monthWorkQuery(env, month).all();
  return results;
}

async function identify(env, code) {
  const [table, column, extra] = code.startsWith("S")
    ? ["accounts", "speaker_number", "prolific_pid"]
    : ["reviewers", "reviewer_number", "NULL AS prolific_pid"];
  const found = await env.IDENTITY.prepare(`SELECT email, ${extra} FROM ${table} WHERE ${column}=?`)
    .bind(Number(code.slice(1)))
    .first();
  if (found?.prolific_pid) return { paid_through: "prolific", email: "", prolific_pid: found.prolific_pid };
  return found?.email ? { paid_through: "direct", email: found.email, prolific_pid: "" } : UNKNOWN_IDENTITY;
}

const rounded = (value, divisor) => (value + divisor / 2n) / divisor;
const decimal = (value, places) => {
  const digits = String(value).padStart(places + 1, "0");
  return `${digits.slice(0, -places)}.${digits.slice(-places)}`;
};

// A cell that a spreadsheet would read as a formula is kept as text.
function cell(value) {
  let text = String(value ?? "");
  if (/^[=+\-@\t\r]/.test(text)) text = "'" + text;
  return /[",\r\n]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text;
}

// The month's CSV: one line per contributor, task type and rate, then one total per contributor.
// Only accepted work adds money. Recording time is summed in milliseconds, and each line is
// rounded half up to the cent.
async function collectPayout(env, month) {
  // Read the work and rates in one D1 transaction so a concurrent decision or rate edit
  // cannot combine accounting data from different committed states.
  const [{ results: work }, { results: rates }] = await env.DATASET.batch([
    monthWorkQuery(env, month),
    env.DATASET.prepare("SELECT * FROM pay_rates ORDER BY effective_from"),
  ]);
  const lines = new Map();
  for (const row of work) {
    const rate = rates.findLast((r) => r.task_type === row.task_type && r.effective_from <= row.day);
    const key = [row.contributor, row.task_type, rate?.micros ?? ""].join("|");
    if (!lines.has(key)) {
      lines.set(key, {
        contributor: row.contributor,
        type: row.task_type,
        micros: rate?.micros,
        accepted: 0,
        rejected: 0,
        undecided: 0,
        unmeasured: 0,
      });
    }
    const line = lines.get(key);
    if (row.quantity === null) {
      line.unmeasured++;
      continue;
    }
    requireInput(
      row.status !== "accepted" || rate,
      `No ${row.task_type} rate applies on ${row.day}, and there is accepted work. Set one with the rate command`,
    );
    line[row.status] += row.task_type === "recording" ? Math.round(row.quantity * 1000) : row.quantity;
  }

  const rows = [];
  const identities = new Map();
  const byContributor = Map.groupBy(lines.values(), (line) => line.contributor);
  for (const [contributor, contributorLines] of byContributor) {
    identities.set(contributor, await identify(env, contributor));
    let total = 0n;
    let unmeasured = 0;
    for (const line of contributorLines) {
      const recording = line.type === "recording";
      // Milliseconds at a rate per minute, or segments at a rate per segment, in cents.
      const cents = line.accepted
        ? rounded(BigInt(line.accepted) * BigInt(line.micros), recording ? 600_000_000n : 10_000n)
        : 0n;
      total += cents;
      unmeasured += line.unmeasured;
      const quantity = (n) => (recording ? decimal(n, 3) : n);
      rows.push({
        month,
        contributor,
        task_type: line.type,
        unit: recording ? "seconds, rate per minute" : "segments, rate per segment",
        rate: line.micros === undefined ? "" : decimal(line.micros, 6),
        accepted: quantity(line.accepted),
        rejected: quantity(line.rejected),
        undecided: quantity(line.undecided),
        unmeasured_tracks: line.unmeasured,
        amount: decimal(cents, 2),
      });
    }
    rows.push({ month, contributor, task_type: "total", unmeasured_tracks: unmeasured, amount: decimal(total, 2) });
  }
  return {
    rows,
    identities,
    unmeasured: work.filter((row) => row.quantity === null),
    undecided: work.filter((row) => row.status === "undecided" && row.quantity !== null).length,
  };
}

async function payoutCsv(env, rows, identities) {
  // A withdrawal can commit while identities are being collected. Apply the exclusions to
  // every row at serialization, when the paid-through and direct payment columns are set.
  const withdrawn = new Set(
    (await env.DATASET.prepare("SELECT code FROM withdrawals").all()).results.map((row) => row.code),
  );
  const cells = rows.map((row) => {
    const who = withdrawn.has(row.contributor) ? UNKNOWN_IDENTITY : identities.get(row.contributor);
    const values = { ...row, ...who, pay_directly: who.paid_through === "direct" ? row.amount : "0.00" };
    return COLUMNS.map((column) => cell(values[column]));
  });
  return [COLUMNS, ...cells].map((row) => row.join(",") + "\r\n").join("");
}

export async function payout(env, month) {
  const { rows, identities, unmeasured, undecided } = await collectPayout(env, month);
  return { csv: await payoutCsv(env, rows, identities), unmeasured, undecided };
}

// What marks a directory that is published, so that the CSV stays out of it and everything below.
const PUBLISHED = [
  [".git", "any git checkout"],
  // Check the reservation first. When assembly removes it, the manifest is already in place.
  [".parley-assembling", "any dataset release"],
  ["manifest.json", "any dataset release"],
];

async function requireUnpublished(directory) {
  for (let dir = directory; ; dir = dirname(dir)) {
    for (const [marker, place] of PUBLISHED) {
      const markerPath = join(dir, marker);
      try {
        await lstat(markerPath);
      } catch (error) {
        if (error.code === "ENOENT") continue;
        throw error;
      }
      throw new Error(`The export names contributors: write it outside ${place} (${markerPath})`);
    }
    if (dir === dirname(dir)) break;
  }
}

// The CSV names contributors, so it is never written inside a git checkout or a dataset release,
// over another file, or readable by other users of the machine.
export async function writeExport(env, month, path) {
  const { rows, identities, unmeasured, undecided } = await collectPayout(env, month);
  const target = join(await realpath(dirname(resolve(path))), basename(path));
  await requireUnpublished(dirname(target));
  const stage = await mkdtemp(join(dirname(target), ".payout-"));
  try {
    // Assembly refuses a destination holding this stage, and a candidate cannot be renamed
    // over it. Check again in case either claimed the destination before the stage was created.
    await requireUnpublished(dirname(target));
    const staged = join(stage, "payout.csv");
    let csv = await payoutCsv(env, rows, identities);
    for (;;) {
      await writeFile(staged, csv, { flag: "wx", mode: 0o600, flush: true });
      // A withdrawal can commit while the file is written. Serialize again, and rewrite the
      // file until it matches. Withdrawals only accumulate, so this ends.
      const current = await payoutCsv(env, rows, identities);
      if (current === csv) break;
      csv = current;
      await rm(staged);
    }
    // Linking a complete file on the same filesystem publishes it atomically and fails
    // with EEXIST if another file already occupies the destination.
    await link(staged, target);
  } finally {
    await rm(stage, { recursive: true, force: true });
  }
  return { target, unmeasured, undecided };
}

const USAGE = `Usage: node payout.js <command> [--config wrangler-config]
  rate <task-type> <amount> <YYYY-MM-DD> [--replace]
  tasks <YYYY-MM>
  accept|reject <YYYY-MM> <contributor> [task-type [session [item]]] [--change]
  export <YYYY-MM> <file.csv>`;

async function run(env, [command, ...args], options) {
  if (command === "rate" && args.length === 3) {
    const [type, amount, from] = args;
    await setRate(env, { type, amount, from, replace: options.replace });
    return `Rate saved: ${type} at ${amount} from ${from}`;
  }
  if (command === "tasks" && args.length === 1) {
    const rows = await monthWork(env, args[0]);
    return [
      "contributor task_type session item day quantity status",
      ...rows.map((r) =>
        [r.contributor, r.task_type, r.session, r.item, r.day, r.quantity ?? "unmeasured", r.status].join(" "),
      ),
    ].join("\n");
  }
  if ((command === "accept" || command === "reject") && args.length >= 2 && args.length <= 5) {
    const [month, contributor, type, session, item] = args;
    const status = command + "ed";
    const count = await decide(env, {
      status,
      month,
      contributor,
      type,
      session,
      item,
      change: options.change,
    });
    return `${count} ${count === 1 ? "task" : "tasks"} ${status}`;
  }
  if (command === "export" && args.length === 2) {
    const { target, unmeasured, undecided } = await writeExport(env, args[0], args[1]);
    return [
      `Export written: ${target}`,
      `Undecided tasks, not paid: ${undecided}`,
      `Tracks with no measured duration, not paid: ${unmeasured.length}`,
      ...unmeasured.map((r) => `  ${r.session} ${r.item} ${r.contributor}`),
    ].join("\n");
  }
  throw Error(USAGE);
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  const { values, positionals } = parseArgs({
    allowPositionals: true,
    options: {
      config: { type: "string", default: "wrangler.contributors.jsonc" },
      replace: { type: "boolean", default: false },
      change: { type: "boolean", default: false },
    },
  });
  const platform = await getPlatformProxy({ configPath: values.config });
  try {
    console.log(await run(platform.env, positionals, values));
  } finally {
    await platform.dispose();
  }
}
