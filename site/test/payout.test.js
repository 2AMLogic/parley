import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import fs, { mkdir, mkdtemp, readdir, readFile, realpath, rm, stat, writeFile } from "node:fs/promises";
import { syncBuiltinESMExports } from "node:module";
import { tmpdir } from "node:os";
import { dirname, join, sep } from "node:path";
import { afterEach, beforeEach, test } from "node:test";
import contributor from "../contributor.js";
import exporter from "../export.js";
import { handoff } from "../handoff.js";
import { importSession } from "../import.js";
import { decide, monthWork, payout, setRate, writeExport } from "../payout.js";
import { withdraw } from "../withdrawal.js";
import { enroll, openEnv, origin, recorder, registerSession, request, storeTrack } from "./support.js";

const MONTH = new Date().toISOString().slice(0, 7);
const AT = (day) => Date.parse(day + "T12:00:00Z") / 1000;
let platform, env, mailbox, store;

beforeEach(async () => {
  ({ platform, env, mailbox } = await openEnv());
  store = await mkdtemp(join(tmpdir(), "parley-payout-"));
});

afterEach(async () => {
  await platform?.dispose();
  if (store) await rm(store, { recursive: true, force: true });
});

const run = (sql, ...values) => env.DATASET.prepare(sql).bind(...values).run();

// An ingest result and its audio for a session, with `seconds` measured in each original.
async function ingested(session, speakers, seconds) {
  const tracks = [];
  for (const [i, speaker] of speakers.entries()) {
    const id = "T000" + (i + 1);
    const audio = `audio/${session}/${id}/normalised.flac`;
    await mkdir(join(store, "audio", session, id), { recursive: true });
    await writeFile(join(store, audio), "synthetic audio");
    tracks.push({
      id, speaker, language: i ? "es" : "en", audio, codec: "flac", sample_rate: 16000, channels: 1,
      duration: 1, original: { duration: seconds[i] },
    });
  }
  await mkdir(join(store, "ingest"), { recursive: true });
  const path = join(store, "ingest", session + ".json");
  await writeFile(path, JSON.stringify({ ingest_version: 1, session, tracks, segments: [] }));
  return path;
}

async function speakers(...codes) {
  for (const code of codes) {
    await run("INSERT INTO speakers(code,first_language,region,age_band) VALUES (?,'en','T','25-34')", code);
    await env.IDENTITY.prepare("INSERT INTO accounts(speaker_number,id,email) VALUES (?,?,?)")
      .bind(Number(code.slice(1)), code, `${code.toLowerCase()}@example.invalid`)
      .run();
  }
}

// A completed track as the recorder leaves it, claiming 9999 seconds.
const track = (session, id, speaker, day = "2026-11-10") =>
  run(
    `INSERT INTO tracks(session,id,speaker,attempt,language,container,upload_id,object_key,duration,offset,
      completed_at,receipt) VALUES (?,?,?,'a','en','wav',?,?,9999,0,?,'{}')`,
    session, id, speaker, randomUUID(), randomUUID(), AT(day),
  );

const measure = (session, id, seconds) => run("INSERT INTO track_measurements VALUES (?,?,?)", session, id, seconds);

// A CSV without quoted cells, as objects keyed by column.
function parse(csv) {
  const [head, ...rows] = csv.trimEnd().split("\r\n").map((line) => line.split(/,(?=(?:[^"]*"[^"]*")*[^"]*$)/));
  return rows.map((cells) => Object.fromEntries(head.map((name, i) => [name, cells[i].replaceAll('"', "")])));
}
const find = (rows, code, type, rate) =>
  rows.find((r) => r.contributor === code && r.task_type === type && (rate === undefined || r.rate === rate));

test("recordings are paid for the measured length, once, however often they are retried", async () => {
  const people = [];
  for (const name of ["one", "two"]) people.push(await enroll(env, mailbox, `${name}@example.invalid`));
  await registerSession(env, "SE0001", "S0001", "S0002");
  for (const [i, person] of people.entries()) {
    const client = recorder(env, person.cookie);
    const recording = {
      session: "SE0001", attempt: "attempt-" + i, language: "en", container: "wav",
      bytes: new Uint8Array(64), duration: 3600, offset: 0,
    };
    await storeTrack(client, recording);
    await storeTrack(client, recording);
  }
  await handoff(env, "SE0001", join(store, "handoff"));
  await setRate(env, { type: "recording", amount: "0.60", from: "2026-01-01" });
  await decide(env, { status: "accepted", month: MONTH, contributor: "S0001" });

  // With no ingest result nothing is payable, not even the claimed hour, and it shows.
  let result = await payout(env, MONTH);
  assert.equal(find(parse(result.csv), "S0001", "total").amount, "0.00");
  assert.equal(find(parse(result.csv), "S0001", "recording").unmeasured_tracks, "1");
  assert.deepEqual(result.unmeasured.map((r) => r.item), ["T0001", "T0002"]);

  const path = await ingested("SE0001", ["S0001", "S0002"], [90, 30.5]);
  await importSession(env, path);
  // A session imported before measurements were kept gets them from the same result again.
  await run("DELETE FROM track_measurements");
  await importSession(env, path);
  await importSession(env, path);
  await decide(env, { status: "accepted", month: MONTH, contributor: "S0002" });
  result = await payout(env, MONTH);
  const rows = parse(result.csv);
  assert.equal(find(rows, "S0001", "recording").accepted, "90.000");
  assert.equal(find(rows, "S0001", "total").amount, "0.90");
  assert.equal(find(rows, "S0002", "total").amount, "0.31");
  assert.equal(find(rows, "S0001", "total").email, "one@example.invalid");
  assert.equal((await monthWork(env, MONTH)).length, 2);
  assert.equal((await payout(env, MONTH)).csv, result.csv);
});

test("a mismatched import cannot set the recording measurement before a correct retry", async () => {
  await speakers("S0001", "S0002", "S0003");
  await registerSession(env, "SE0001", "S0001", "S0002");
  await track("SE0001", "T0001", "S0001");
  await track("SE0001", "T0002", "S0002");
  const month = "2026-11";
  await setRate(env, { type: "recording", amount: "1", from: "2026-01-01" });
  await decide(env, { status: "accepted", month, contributor: "S0001" });

  const wrong = await ingested("SE0001", ["S0001", "S0003"], [120, 120]);
  await assert.rejects(importSession(env, wrong), /mismatched session speakers/);
  assert.deepEqual((await monthWork(env, month)).map((row) => row.quantity), [null, null]);

  const correct = await ingested("SE0001", ["S0001", "S0002"], [60, 120]);
  await importSession(env, correct);
  const rows = parse((await payout(env, month)).csv);
  assert.equal(find(rows, "S0001", "recording").accepted, "60.000");
  assert.equal(find(rows, "S0001", "total").pay_directly, "1.00");
});

test("a withdrawn partner does not stop measurement, and accepted work stays under the code", async () => {
  await speakers("S0001", "S0002");
  await registerSession(env, "SE0001", "S0001", "S0002");
  await track("SE0001", "T0001", "S0001");
  await track("SE0001", "T0002", "S0002");
  await setRate(env, { type: "recording", amount: "1", from: "2026-01-01" });
  await decide(env, { status: "accepted", month: "2026-11", contributor: "S0001" });
  await withdraw(env, "S0001");
  await assert.rejects(importSession(env, await ingested("SE0001", ["S0001", "S0002"], [60, 120])), /Unknown|withdrawn/);
  const rows = parse((await payout(env, "2026-11")).csv);
  const gone = find(rows, "S0001", "total");
  assert.deepEqual(
    [gone.amount, gone.email, gone.prolific_pid, gone.paid_through, gone.pay_directly],
    ["1.00", "", "", "unknown", "0.00"],
  );
  assert.equal(find(rows, "S0002", "recording").undecided, "120.000");
});

test("withdrawals during identity collection redact recording and total rows", async () => {
  await speakers("S0001", "S0002", "S0003");
  await env.IDENTITY.prepare("UPDATE accounts SET email=NULL, prolific_pid=? WHERE speaker_number=2")
    .bind("a".repeat(24))
    .run();
  await registerSession(env, "SE0001", "S0001", "S0002");
  await registerSession(env, "SE0002", "S0001", "S0003");
  const month = "2026-11";
  await setRate(env, { type: "recording", amount: "1", from: "2026-01-01" });
  for (const [session, id, contributor, seconds] of [
    ["SE0001", "T0001", "S0001", 60],
    ["SE0001", "T0002", "S0002", 120],
    ["SE0002", "T0001", "S0003", 180],
  ]) {
    await track(session, id, contributor);
    await measure(session, id, seconds);
    await decide(env, { status: "accepted", month, contributor });
  }

  const identity = {
    prepare(sql) {
      return {
        bind(number) {
          return {
            async first() {
              const account = await env.IDENTITY.prepare(sql).bind(number).first();
              // Both identities have been fetched when the withdrawals complete.
              if (number === 2) {
                assert.equal((await withdraw(env, "S0001")).status, 200);
                assert.equal((await withdraw(env, "S0002")).status, 200);
              }
              return account;
            },
          };
        },
      };
    },
  };
  const { target } = await writeExport({ ...env, IDENTITY: identity }, month, join(store, "payout.csv"));
  const rows = parse(await readFile(target, "utf8"));
  for (const [code, amount] of [["S0001", "1.00"], ["S0002", "2.00"]]) {
    for (const type of ["recording", "total"]) {
      const row = find(rows, code, type);
      assert.deepEqual(
        [row.email, row.prolific_pid, row.paid_through, row.pay_directly, row.amount],
        ["", "", "unknown", "0.00", amount],
      );
    }
  }
  const other = find(rows, "S0003", "total");
  assert.deepEqual([other.email, other.paid_through, other.pay_directly], ["s0003@example.invalid", "direct", "3.00"]);
});

test("monthly totals cover review work, decisions, months, rate changes and Prolific", async () => {
  await speakers("S0001", "S0002");
  await env.IDENTITY.prepare("UPDATE accounts SET email=NULL, prolific_pid=? WHERE speaker_number=2")
    .bind("a".repeat(24))
    .run();
  await env.IDENTITY.prepare("INSERT INTO reviewers(email) VALUES ('=r@example.invalid')").run();
  await registerSession(env, "SE0001", "S0001", "S0002");
  await track("SE0001", "T0001", "S0001");
  await track("SE0001", "T0002", "S0002");
  await measure("SE0001", "T0001", 60);
  await measure("SE0001", "T0002", 60);
  await run("INSERT INTO review_imports VALUES ('SE0001','f',1)");
  await run("INSERT INTO review_tracks VALUES ('SE0001','T0001','S0001','en')");
  const text = JSON.stringify({ text: "x", provenance: ["human:R0001"] });
  // Segments 1 and 2 finished before the rate change, 3 after it, 4 in the next month.
  for (const [n, day, silent, pass] of [
    [1, "2026-11-01", 0, 1], [2, "2026-11-14", 0, 1], [3, "2026-11-15", 0, 1], [4, "2026-12-01", 0, 1],
    [5, "2026-11-20", 1, 1], [6, "2026-11-30", 0, 2],
  ]) {
    const segment = "SG000" + n;
    await run("INSERT INTO review_tasks VALUES ('SE0001',?,'T0001',0,1)", segment);
    await run(
      `INSERT INTO review_versions(session,segment,version,reviewer,save_key,transcript,translation,no_speech,pass,completed_at)
      VALUES ('SE0001',?,1,'R0001',?,?,?,?,?,?)`,
      segment, segment, silent ? null : text, silent ? null : text, silent, pass, AT(day),
    );
  }
  for (const [type, amount] of [["recording", "1"], ["transcription", "0.10"], ["translation", "0.20"],
    ["no_speech", "0.01"], ["second_pass", "0.05"]])
    await setRate(env, { type, amount, from: "2026-11-01" });
  await setRate(env, { type: "transcription", amount: "0.50", from: "2026-11-15" });
  await assert.rejects(setRate(env, { type: "transcription", amount: "9", from: "2026-11-15" }), /--replace/);
  await setRate(env, { type: "transcription", amount: "0.50", from: "2026-11-15" });

  const month = "2026-11";
  assert.equal(await decide(env, { status: "rejected", month, contributor: "R0001", type: "translation", session: "SE0001", item: "SG0002" }), 1);
  assert.equal(await decide(env, { status: "accepted", month, contributor: "R0001", type: "transcription" }), 3);
  await decide(env, { status: "accepted", month, contributor: "R0001", type: "translation", session: "SE0001", item: "SG0001" });
  await decide(env, { status: "accepted", month, contributor: "R0001", type: "no_speech" });
  await decide(env, { status: "accepted", month, contributor: "R0001", type: "second_pass" });
  // A bulk decision leaves the rejection alone.
  await decide(env, { status: "accepted", month, contributor: "R0001", type: "translation", session: "SE0001" });
  for (const contributor of ["S0001", "S0002"]) await decide(env, { status: "accepted", month, contributor });

  const rows = parse((await payout(env, month)).csv);
  assert.equal(find(rows, "R0001", "transcription", "0.100000").accepted, "2");
  assert.equal(find(rows, "R0001", "transcription", "0.500000").amount, "0.50");
  const translation = find(rows, "R0001", "translation");
  assert.deepEqual([translation.accepted, translation.rejected, translation.undecided, translation.amount], ["2", "1", "0", "0.40"]);
  assert.equal(find(rows, "R0001", "total").amount, "1.16");
  assert.equal(find(rows, "R0001", "total").email, "'=r@example.invalid");
  const direct = find(rows, "S0001", "total");
  assert.deepEqual([direct.paid_through, direct.amount, direct.pay_directly], ["direct", "1.00", "1.00"]);
  const prolific = find(rows, "S0002", "total");
  assert.deepEqual(
    [prolific.paid_through, prolific.prolific_pid, prolific.amount, prolific.pay_directly],
    ["prolific", "a".repeat(24), "1.00", "0.00"],
  );
  // Changing a decision is explicit.
  assert.equal(await decide(env, { status: "rejected", month, contributor: "S0001" }), 0);
  assert.equal(await decide(env, { status: "rejected", month, contributor: "S0001", change: true }), 1);
  assert.equal(find(parse((await payout(env, month)).csv), "S0001", "total").amount, "0.00");
});

test("accepted work without a rate stops the export", async () => {
  await speakers("S0001", "S0002");
  await registerSession(env, "SE0001", "S0001", "S0002");
  await track("SE0001", "T0001", "S0001");
  await measure("SE0001", "T0001", 60);
  await decide(env, { status: "accepted", month: "2026-11", contributor: "S0001" });
  await assert.rejects(payout(env, "2026-11"), /No recording rate/);
});

test("payout and file export read work decisions and rates from one snapshot", async () => {
  await speakers("S0001", "S0002");
  await registerSession(env, "SE0001", "S0001", "S0002");
  await track("SE0001", "T0001", "S0001");
  await measure("SE0001", "T0001", 60);
  const month = "2026-11";
  const decision = { month, contributor: "S0001", change: true };
  const rate = { type: "recording", from: "2026-01-01", replace: true };

  async function changeAccounting() {
    await decide(env, { ...decision, status: "rejected" });
    assert.equal(find(parse((await payout(env, month)).csv), "S0001", "total").pay_directly, "0.00");
    await setRate(env, { ...rate, amount: "2" });
  }

  const rateStatements = new WeakMap();
  const dataset = {
    prepare(sql) {
      const statement = env.DATASET.prepare(sql);
      if (!sql.includes("FROM pay_rates")) return statement;
      const query = {
        async all() {
          // With separate reads the edits can commit before the rate read.
          await changeAccounting();
          return statement.all();
        },
      };
      rateStatements.set(query, statement);
      return query;
    },
    async batch(statements) {
      const result = await env.DATASET.batch(statements.map((query) => rateStatements.get(query) ?? query));
      // With a batch the same edits can commit only before or after both reads.
      await changeAccounting();
      return result;
    },
  };

  for (const toFile of [false, true]) {
    await decide(env, { ...decision, status: "accepted" });
    await setRate(env, { ...rate, amount: "1" });
    const { csv: before } = await payout(env, month);
    assert.equal(find(parse(before), "S0001", "total").pay_directly, "1.00");

    const racing = { ...env, DATASET: dataset };
    const csv = toFile
      ? await readFile((await writeExport(racing, month, join(store, "snapshot.csv"))).target, "utf8")
      : (await payout(racing, month)).csv;
    assert.equal(csv, before);
    const { csv: after } = await payout(env, month);
    assert.equal(find(parse(after), "S0001", "total").pay_directly, "0.00");
    assert.equal(find(parse(after), "S0001", "recording").rate, "2.000000");
  }
});

test("a partial write leaves no published CSV or private staging files and can be retried", async (t) => {
  await speakers("S0001", "S0002");
  await registerSession(env, "SE0001", "S0001", "S0002");
  const month = "2026-11";
  await setRate(env, { type: "recording", amount: "1", from: "2026-01-01" });
  for (const [id, contributor] of [["T0001", "S0001"], ["T0002", "S0002"]]) {
    await track("SE0001", id, contributor);
    await measure("SE0001", id, 60);
    await decide(env, { status: "accepted", month, contributor });
  }
  const { csv } = await payout(env, month);
  const parent = await realpath(store);
  const target = join(parent, "payout.csv");
  // A file-size limit could leave a valid CSV prefix containing only one contributor's total.
  const partial = csv.split("\r\n").slice(0, 3).join("\r\n") + "\r\n";
  assert.equal(find(parse(partial), "S0001", "total").pay_directly, "1.00");
  assert.equal(find(parse(partial), "S0002", "total"), undefined);
  const originalWrite = writeFile;
  const failedWrite = t.mock.method(fs, "writeFile", async (path, data, options) => {
    if (typeof path !== "string" || !path.startsWith(parent + sep)) return originalWrite(path, data, options);
    assert.equal(data, csv);
    await originalWrite(path, partial, options);
    await assert.rejects(stat(target), { code: "ENOENT" });
    assert.equal((await stat(dirname(path))).mode & 0o777, 0o700);
    assert.equal((await stat(path)).mode & 0o777, 0o600);
    throw Object.assign(new Error("Simulated file-size limit"), { code: "EFBIG" });
  });
  syncBuiltinESMExports();
  try {
    await assert.rejects(writeExport(env, month, target), { code: "EFBIG" });
  } finally {
    failedWrite.mock.restore();
    syncBuiltinESMExports();
  }
  await assert.rejects(stat(target), { code: "ENOENT" });
  assert.deepEqual(await readdir(parent), []);

  // Concurrent retries can publish exactly one complete CSV at the requested path.
  const retries = await Promise.allSettled([writeExport(env, month, target), writeExport(env, month, target)]);
  assert.equal(retries.filter((result) => result.status === "fulfilled").length, 1);
  assert.equal(retries.find((result) => result.status === "fulfilled").value.target, target);
  assert.equal(retries.find((result) => result.status === "rejected").reason.code, "EEXIST");
  assert.equal(await readFile(target, "utf8"), csv);
  assert.equal((await stat(target)).mode & 0o777, 0o600);
  await assert.rejects(writeExport(env, month, target), { code: "EEXIST" });
  assert.equal(await readFile(target, "utf8"), csv);
  assert.deepEqual(await readdir(parent), ["payout.csv"]);
});

test("a withdrawal during the staged write is applied before the CSV is published", async (t) => {
  await speakers("S0001", "S0002");
  await registerSession(env, "SE0001", "S0001", "S0002");
  const month = "2026-11";
  await setRate(env, { type: "recording", amount: "1", from: "2026-01-01" });
  for (const [id, contributor] of [["T0001", "S0001"], ["T0002", "S0002"]]) {
    await track("SE0001", id, contributor);
    await measure("SE0001", id, 60);
    await decide(env, { status: "accepted", month, contributor });
  }
  const parent = await realpath(store);
  const target = join(parent, "payout.csv");
  const originalWrite = writeFile;
  const written = [];
  const slowWrite = t.mock.method(fs, "writeFile", async (path, data, options) => {
    await originalWrite(path, data, options);
    if (typeof path !== "string" || !path.startsWith(parent + sep)) return;
    await assert.rejects(stat(target), { code: "ENOENT" });
    written.push(data);
    if (written.length === 1) assert.equal((await withdraw(env, "S0001")).status, 200);
  });
  syncBuiltinESMExports();
  try {
    await writeExport(env, month, target);
  } finally {
    slowWrite.mock.restore();
    syncBuiltinESMExports();
  }
  assert.equal(written.length, 2);
  const csv = await readFile(target, "utf8");
  assert.equal(csv, written[1]);
  const rows = parse(csv);
  for (const type of ["recording", "total"]) {
    const row = find(rows, "S0001", type);
    assert.deepEqual(
      [row.email, row.prolific_pid, row.paid_through, row.pay_directly, row.amount],
      ["", "", "unknown", "0.00", "1.00"],
    );
  }
  assert.equal(find(rows, "S0002", "total").pay_directly, "1.00");
  assert.equal((await stat(target)).mode & 0o777, 0o600);
  assert.deepEqual(await readdir(parent), ["payout.csv"]);
});

test("the CSV is never written into a dataset release", async () => {
  const release = join(store, "release");
  const nested = join(release, "sessions");
  const elsewhere = join(store, "private");
  await mkdir(nested, { recursive: true });
  await mkdir(elsewhere);
  await writeFile(join(release, "manifest.json"), "{}");
  for (const dir of [release, nested]) {
    await assert.rejects(writeExport(env, "2026-11", join(dir, "payout.csv")), /outside any dataset release/);
  }
  assert.deepEqual((await readdir(release)).sort(), ["manifest.json", "sessions"]);
  assert.deepEqual(await readdir(nested), []);
  await writeExport(env, "2026-11", join(elsewhere, "payout.csv"));
  assert.deepEqual(await readdir(elsewhere), ["payout.csv"]);
});

test("a release moved into an empty destination during the export gets no CSV", async (t) => {
  const destination = join(await realpath(store), "release");
  await mkdir(destination);
  const originalMkdtemp = fs.mkdtemp;
  const publishing = t.mock.method(fs, "mkdtemp", async (prefix, ...args) => {
    // What a builder's rename does between the first marker check and the staging directory.
    if (prefix.startsWith(destination)) await writeFile(join(destination, "manifest.json"), "{}");
    return originalMkdtemp(prefix, ...args);
  });
  syncBuiltinESMExports();
  try {
    await assert.rejects(writeExport(env, "2026-11", join(destination, "payout.csv")), /outside any dataset release/);
  } finally {
    publishing.mock.restore();
    syncBuiltinESMExports();
  }
  assert.deepEqual(await readdir(destination), ["manifest.json"]);
});

test("an originals assembly that starts during export keeps the CSV out of its tree", async (t) => {
  const originals = join(await realpath(store), "originals");
  await mkdir(originals);
  const marker = join(originals, ".parley-assembling");
  const originalMkdtemp = fs.mkdtemp;
  const assembling = t.mock.method(fs, "mkdtemp", async (prefix, ...args) => {
    // The assembler reserves the prepared directory after the export's first check.
    if (dirname(prefix) === originals) await mkdir(marker, { mode: 0o700 });
    return originalMkdtemp(prefix, ...args);
  });
  syncBuiltinESMExports();
  try {
    for (const dir of [originals, marker]) {
      await assert.rejects(writeExport(env, "2026-11", join(dir, "payout.csv")), /outside any dataset release/);
    }
  } finally {
    assembling.mock.restore();
    syncBuiltinESMExports();
  }
  assert.deepEqual(await readdir(originals), [".parley-assembling"]);
  assert.deepEqual(await readdir(marker), []);
});

test("a marker lookup error aborts the export before staging", async (t) => {
  const parent = await realpath(store);
  const nested = join(parent, "exports");
  await mkdir(nested);
  const marker = join(parent, "manifest.json");
  const originalLstat = fs.lstat;
  const lookup = t.mock.method(fs, "lstat", async (path, ...args) => {
    if (path === marker) {
      assert.deepEqual(await readdir(nested), []);
      throw Object.assign(new Error("Simulated marker lookup failure"), { code: "EIO" });
    }
    return originalLstat(path, ...args);
  });
  syncBuiltinESMExports();
  try {
    await assert.rejects(writeExport(env, "2026-11", join(nested, "payout.csv")), { code: "EIO" });
  } finally {
    lookup.mock.restore();
    syncBuiltinESMExports();
  }
  assert.deepEqual(await readdir(nested), []);
});

test("a dangling marker symlink also blocks the export", async () => {
  await fs.symlink("missing", join(store, ".git"));
  await assert.rejects(writeExport(env, "2026-11", join(store, "payout.csv")), /outside any git checkout/);
  assert.deepEqual(await readdir(store), [".git"]);
});

test("no Worker route serves payouts, the dataset export holds none, and the file stays out of git", async () => {
  const person = await enroll(env, mailbox, "payee@example.invalid");
  await speakers("S0002");
  await registerSession(env, "SE0001", "S0001", "S0002");
  await track("SE0001", "T0001", "S0001");
  await track("SE0001", "T0002", "S0002");
  await measure("SE0001", "T0001", 60);
  await run("UPDATE speakers SET release_enabled=1");
  await setRate(env, { type: "recording", amount: "987.654321", from: "2026-01-01" });
  await decide(env, { status: "accepted", month: "2026-11", contributor: "S0001" });
  const { csv } = await payout(env, "2026-11");
  assert.match(csv, /payee@example\.invalid.*987\.654321/);

  const bindings = { DATASET: env.DATASET, AUDIO: env.AUDIO, EXPORT_TOKEN: "synthetic" };
  const get = (path) =>
    exporter.fetch(new Request(origin + path, { headers: { authorization: "Bearer synthetic" } }), bindings);
  for (const path of ["/payout", "/export/payout", "/operator/payout"]) {
    assert.equal((await contributor.fetch(request(path, person.cookie), env)).status, 404);
    assert.equal((await get(path)).status, 404);
  }
  const served = [await (await get("/export")).text(), await (await get("/export/SE0001")).text()];
  const { results } = await env.DATASET.prepare("SELECT id, object_key FROM tracks").all();
  for (const { id, object_key } of results) {
    await env.AUDIO.put(object_key, "audio");
    await run("UPDATE tracks SET receipt=? WHERE id=?", JSON.stringify({ size: 5 }), id);
  }
  await handoff(env, "SE0001", join(store, "handoff"));
  served.push(await readFile(join(store, "handoff", "upload.json"), "utf8"));
  assert.match(served[0], /S0001/);
  for (const body of served)
    assert.doesNotMatch(body, /example\.invalid|987|amount|accepted|rate|paid|seconds|duration/);

  const { target: written } = await writeExport(env, "2026-11", join(store, "out.csv"));
  assert.equal(await readFile(written, "utf8"), csv);
  assert.equal((await stat(written)).mode & 0o777, 0o600);
  await assert.rejects(writeExport(env, "2026-11", written), /EEXIST/);
  await mkdir(join(store, ".git"));
  await assert.rejects(writeExport(env, "2026-11", join(store, "again.csv")), /outside any git/);
});
