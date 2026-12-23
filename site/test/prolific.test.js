import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { afterEach, beforeEach, test } from "node:test";
import { Ajv2020 } from "ajv/dist/2020.js";
import { getPlatformProxy } from "wrangler";
import contributor, { authorizeRecording } from "../contributor.js";
import exporter from "../export.js";
import { verifyEntry } from "../prolific.js";
import { migrate } from "./migrations.js";

const origin = "https://parley.example";
const submissionPath = "https://api.prolific.com/api/v1/submissions/";
const study = "60d9aadeb86739de712faee0";
const otherStudy = "60d9aadeb86739de712faee1";
const pid = "0f1e2d3c4b5a69788796a5b4";
const other = "5a4b3c2d1e0f9a8b7c6d5e4f";
const s1 = "111111111111111111111111";
const s2 = "222222222222222222222222";
const s3 = "333333333333333333333333";
const s4 = "444444444444444444444444";
const prolificToken = "synthetic-prolific-token";
const operatorToken = "synthetic-operator-token";
const profile = { first_language: "es", region: "Example region", age_band: "25-34" };
const secrets = [pid, other, study, otherStudy, s1, s2, s3, s4];
const real = {
  fetch: globalThis.fetch,
  console: Object.fromEntries(
    ["log", "info", "warn", "error", "debug"].map((level) => [level, console[level]]),
  ),
};
let platform, env, submissions, calls, logs, output, sent, allow;

function prolific(reply) {
  globalThis.fetch = async (url, init) => {
    if (!String(url).startsWith(submissionPath)) return real.fetch(url, init);
    return reply(url, init);
  };
}

function recordReplies() {
  prolific((url, init) => {
    calls.push({ url: String(url), headers: new Headers(init.headers) });
    const record = submissions.get(String(url).slice(submissionPath.length, -1));
    return record
      ? Response.json(record)
      : Response.json({ error: { status: 404 } }, { status: 404 });
  });
}

beforeEach(async () => {
  submissions = new Map();
  calls = [];
  logs = [];
  output = [];
  sent = [];
  allow = true;
  platform = await getPlatformProxy({ configPath: "wrangler.contributors.jsonc", persist: false });
  env = {
    ...platform.env,
    EMAIL: {
      async send(message) {
        sent.push(message);
      },
    },
    LINK_LIMITER: {
      async limit() {
        return { success: true };
      },
    },
    ENTRY_LIMITER: {
      async limit() {
        return { success: allow };
      },
    },
    EMAIL_FROM: "signin@example.invalid",
    SITE_ORIGIN: origin,
    CONTRIBUTOR_SIGNUP: "true",
    TERMS_VERSION: "test-p1",
    TERMS_TEXT: "Synthetic test fixture",
    PROLIFIC_API_TOKEN: prolificToken,
    OPERATOR_TOKEN: operatorToken,
  };
  for (const [db, name] of [
    [env.IDENTITY, "identity"],
    [env.DATASET, "dataset"],
  ]) {
    await migrate(db, name);
  }
  for (const level of Object.keys(real.console)) {
    console[level] = (...args) => logs.push(args.map(String).join(" "));
  }
  recordReplies();
});

afterEach(async () => {
  Object.assign(console, real.console);
  globalThis.fetch = real.fetch;
  await platform?.dispose();
});

async function handle(request) {
  const response = await contributor.fetch(request, env);
  const text = await response.clone().text();
  output.push(text, ...response.headers.getSetCookie(), response.headers.get("location") || "");
  return response;
}

function request(path, cookie = "", fields) {
  const init = { headers: { origin, cookie } };
  if (fields) Object.assign(init, { method: "POST", body: new URLSearchParams(fields) });
  return new Request(origin + path, init);
}

function entry(submission, participant = pid, studyId = study, cookie = "") {
  const query = new URLSearchParams({
    PROLIFIC_PID: participant,
    STUDY_ID: studyId,
    SESSION_ID: submission,
  });
  return handle(request("/enter?" + query, cookie));
}

const session = (response) =>
  response.headers.getSetCookie().find((c) => c.startsWith("__Host-parley="))?.split(";")[0];

const count = (db, sql, ...values) =>
  db
    .prepare(sql)
    .bind(...values)
    .first("n");

const rows = async (db, sql) => (await db.prepare(sql).all()).results;

function active(submission, participant = pid) {
  submissions.set(submission, {
    id: submission,
    participant,
    status: "ACTIVE",
    started_at: "2026-12-23T10:00:00Z",
    completed_at: null,
    entered_code: null,
    study_id: study,
    parent_study_id: null,
    bonus_payments: [],
    return_requested: null,
    payment_info: null,
  });
  return submission;
}

async function enroll(submission, participant = pid) {
  const cookie = session(await entry(active(submission, participant), participant));
  assert.ok(cookie, "a verified entry opens a session");
  assert.equal((await handle(request("/signup", cookie, profile))).status, 303);
  assert.equal(
    (await handle(request("/consent", cookie, { version: env.TERMS_VERSION }))).status,
    303,
  );
  const code = await authorizeRecording(request("/", cookie), env);
  assert.ok(code);
  return { cookie, code };
}

async function storeTracks(code) {
  const keys = ["original.wav", "normalized.flac"].map(
    (name) => "tracks/" + code + "/SE0001/" + name,
  );
  for (const key of keys) await env.AUDIO.put(key, "synthetic bytes");
  return keys;
}

async function exportData() {
  const response = await exporter.fetch(
    new Request(origin + "/export", { headers: { Authorization: "Bearer synthetic-export-token" } }),
    { DATASET: env.DATASET, EXPORT_TOKEN: "synthetic-export-token" },
  );
  assert.equal(response.status, 200);
  return response.json();
}

const operate = (authorization, participant) =>
  handle(
    new Request(origin + "/operator/withdraw", {
      method: "POST",
      headers: authorization === undefined ? {} : { authorization },
      body: new URLSearchParams({ prolific_pid: participant }),
    }),
  );

async function refused(response, status) {
  const body = await response.text();
  assert.equal(response.status, status, body);
  assert.equal(response.headers.getSetCookie().length, 0);
  assert.ok(!body.includes("<a ") && !body.includes("<form"), "nothing but the explanation");
  assert.ok(!/email|password/i.test(body));
  for (const value of secrets) {
    assert.ok(!body.includes(value), "the refusal repeats no entry parameter");
  }
  return body;
}

test("verifyEntry agrees with the Python verify_entry cases", () => {
  const submission = { participant_id: "p1", status: "ACTIVE", study_id: "st1" };
  assert.equal(verifyEntry(submission, "p1", "st1"), true);
  assert.equal(verifyEntry(submission, "p2", "st1"), false);
  assert.equal(verifyEntry(submission, "p1", "st2"), false);
  for (const status of ["AWAITING_REVIEW", "TIMED-OUT", "APPROVED", "RESERVED", ""]) {
    assert.equal(verifyEntry({ ...submission, status }, "p1", "st1"), false, status);
  }
  assert.equal(verifyEntry({ ...submission, study_id: null }, "p1", "st1"), false);
});

test("a verified entry reaches consent without any request for an email, name or password", async () => {
  const entered = await entry(active(s1));
  assert.equal(entered.status, 303);
  assert.equal(entered.headers.get("location"), "/");
  assert.equal(entered.headers.get("cache-control"), "no-store");
  assert.equal(entered.headers.get("referrer-policy"), "no-referrer");
  const cookie = session(entered);
  assert.match(cookie || "", /^__Host-parley=[a-f0-9]{64}$/);
  for (const set of entered.headers.getSetCookie()) {
    assert.match(set, /;\sPath=\/;/);
    assert.match(set, /HttpOnly/i);
    assert.match(set, /Secure/i);
  }
  assert.deepEqual(
    calls.map((c) => c.url),
    [submissionPath + s1 + "/"],
  );
  assert.equal(calls[0].headers.get("authorization"), "Token " + prolificToken);

  const home = await handle(request("/", cookie));
  assert.equal(home.status, 200);
  assert.match(await home.text(), /Create your speaker profile/);
  assert.match(await (await handle(request("/terms", cookie))).text(), /Create your speaker profile/);
  const signedUp = await handle(request("/signup", cookie, profile));
  assert.equal(signedUp.status, 303);
  assert.equal(signedUp.headers.get("location"), "/terms");
  const terms = await handle(request("/terms", cookie));
  assert.equal(terms.status, 200);
  const form = await terms.text();
  assert.match(form, /Synthetic test fixture/);
  assert.match(form, /action="\/consent"/);
  assert.equal(
    (await handle(request("/consent", cookie, { version: env.TERMS_VERSION }))).status,
    303,
  );
  const account = await handle(request("/", cookie));
  assert.match(await account.text(), /Contributor account/);
  assert.equal(await authorizeRecording(request("/", cookie), env), "S0001");

  assert.deepEqual(await rows(env.IDENTITY, "SELECT speaker_number, email, prolific_pid FROM accounts"), [
    { speaker_number: 1, email: null, prolific_pid: pid },
  ]);
  assert.match(await env.IDENTITY.prepare("SELECT id FROM accounts").first("id"), /^[a-f0-9-]{36}$/);
  assert.equal(await count(env.IDENTITY, "SELECT count(*) n FROM acceptances"), 1);
  assert.equal(sent.length, 0, "nothing is emailed");
  for (const document of output) {
    assert.ok(!/email|password|e-mail/i.test(document), "no identifier is requested");
  }
});

test("recording stays blocked until the current terms are accepted", async () => {
  const cookie = session(await entry(active(s1)));
  const signedIn = request("/", cookie);
  assert.equal(await authorizeRecording(signedIn, env), null);
  assert.equal(
    (await handle(request("/consent", cookie, { version: env.TERMS_VERSION }))).status,
    403,
  );
  assert.equal(
    (await handle(request("/signup", cookie, { ...profile, age_band: "under-18" }))).status,
    403,
  );
  assert.equal(await count(env.IDENTITY, "SELECT count(*) n FROM accounts"), 0);
  assert.equal((await handle(request("/signup", cookie, profile))).status, 303);
  assert.equal(await authorizeRecording(signedIn, env), null);

  env.TERMS_VERSION = "test-p2";
  env.TERMS_TEXT = "Synthetic test fixture two";
  assert.match(await (await handle(request("/terms", cookie))).text(), /test-p2/);
  assert.equal(await authorizeRecording(signedIn, env), null);
  assert.equal(
    (await handle(request("/consent", cookie, { version: "test-p1" }))).status,
    409,
  );
  assert.equal(await authorizeRecording(signedIn, env), null);
  assert.equal((await handle(request("/consent", cookie, { version: "test-p2" }))).status, 303);
  assert.equal(await authorizeRecording(signedIn, env), "S0001");
  assert.deepEqual(
    await env.IDENTITY.prepare(
      "SELECT a.email, a.prolific_pid, c.version FROM acceptances c JOIN accounts a ON a.id=c.account_id",
    ).first(),
    { email: null, prolific_pid: pid, version: "test-p2" },
  );

  env.TERMS_VERSION = "test-p3";
  assert.equal(await authorizeRecording(signedIn, env), null);
  env.TERMS_VERSION = "test-p2";
  env.CONTRIBUTOR_SIGNUP = "false";
  assert.equal(await authorizeRecording(signedIn, env), null);
});

test("a forged, mismatched or reused entry is refused", async () => {
  const before = calls.length;
  for (const query of [
    "",
    `?PROLIFIC_PID=${pid}&STUDY_ID=${study}`,
    `?SESSION_ID=not-a-submission&PROLIFIC_PID=${pid}&STUDY_ID=${study}`,
    `?SESSION_ID=${"abcdef0123456789abcdef01".toUpperCase()}&PROLIFIC_PID=${pid}&STUDY_ID=${study}`,
    `?SESSION_ID=${s1}&PROLIFIC_PID=&STUDY_ID=${study}`,
    `?SESSION_ID=${s1}&PROLIFIC_PID=${pid}&STUDY_ID=`,
    `?SESSION_ID=${s1}&PROLIFIC_PID=${"a".repeat(65)}&STUDY_ID=${study}`,
    `?SESSION_ID=${s1}&PROLIFIC_PID=${pid}&STUDY_ID=${study}%2F..%2F`,
    `?SESSION_ID=${s1}/..&PROLIFIC_PID=${pid}&STUDY_ID=${study}`,
  ]) {
    await refused(await handle(request("/enter" + query)), 403);
    assert.equal(calls.length, before, "a malformed link never reaches Prolific: " + query);
  }

  await refused(await entry(s1), 403);
  assert.equal(calls.length, before + 1, "an unknown submission is one read");
  active(s1);
  await refused(await entry(s1, other), 403);
  await refused(await entry(s1, pid, otherStudy), 403);
  for (const status of ["AWAITING REVIEW", "TIMED-OUT", "APPROVED", "REJECTED", "RETURNED", "RESERVED"]) {
    submissions.get(s1).status = status;
    await refused(await entry(s1), 403);
  }

  allow = false;
  await refused(await entry(active(s2, other), other), 429);
  allow = true;
  delete submissions.get(active(s2)).participant;
  submissions.get(s2).participant_id = pid;
  assert.equal((await entry(s2)).status, 303, "Prolific's participant_id spelling is read too");

  active(s1);
  for (const reply of [
    () => {
      throw new TypeError("simulated outage");
    },
    () => new Response("busy", { status: 429 }),
    () => new Response("error", { status: 500 }),
    () => new Response("<html>proxy</html>", { status: 200 }),
    () => new Response(null, { status: 302, headers: { location: "https://elsewhere.example/" } }),
  ]) {
    prolific(() => reply());
    await refused(await entry(s1), 503);
  }
  env.PROLIFIC_API_TOKEN = undefined;
  calls = [];
  await refused(await entry(s1), 503);
  assert.equal(calls.length, 0, "nothing is asked of Prolific without a token");
  env.PROLIFIC_API_TOKEN = prolificToken;
  recordReplies();

  const first = await entry(s1);
  const cookie = session(first);
  assert.ok(cookie);
  assert.equal(await count(env.IDENTITY, "SELECT count(*) n FROM logins"), 2);
  assert.equal(await count(env.IDENTITY, "SELECT count(*) n FROM entries"), 2);
  assert.match(await refused(await entry(s1), 403), /another browser/);

  const again = await entry(s1, pid, study, cookie);
  assert.equal(again.status, 303);
  assert.equal(again.headers.get("location"), "/");
  assert.equal(again.headers.getSetCookie().length, 0);
  assert.equal(again.headers.get("referrer-policy"), "no-referrer");
  assert.equal(await count(env.IDENTITY, "SELECT count(*) n FROM logins"), 2);

  assert.equal((await handle(request("/signup", cookie, profile))).status, 303);
  assert.equal(await count(env.IDENTITY, "SELECT count(*) n FROM accounts"), 1);
  await refused(await entry(s1), 403);
  await refused(await entry(s1, other), 403);
  assert.equal(await count(env.IDENTITY, "SELECT count(*) n FROM logins"), 2);
  assert.equal(await count(env.IDENTITY, "SELECT count(*) n FROM accounts"), 1);
  assert.equal(await count(env.DATASET, "SELECT count(*) n FROM speakers"), 1);

  await env.IDENTITY.prepare("UPDATE logins SET expires_at=0 WHERE prolific_pid=?").bind(pid).run();
  await refused(await entry(s1, pid, study, cookie), 403);
  assert.equal(await count(env.IDENTITY, "SELECT count(*) n FROM logins"), 2);

  env.CONTRIBUTOR_SIGNUP = "false";
  calls = [];
  await refused(await entry(active(s3, other), other), 403);
  assert.equal(calls.length, 0, "a paused site spends nothing on an unknown participant");
  const back = session(await entry(active(s4)));
  assert.ok(back);
  assert.match(await (await handle(request("/", back))).text(), /Contributor account/);
  assert.equal(await authorizeRecording(request("/", back), env), null);
});

test("a returning participant with a fresh verified entry can withdraw without an email", async () => {
  const { cookie: first, code } = await enroll(s1);
  const { cookie: otherCookie, code: otherCode } = await enroll(s2, other);
  assert.notEqual(code, otherCode);
  const keys = await storeTracks(code);
  const keep = await storeTracks(otherCode);
  const activeExport = await exportData();
  const ajv = new Ajv2020();
  const schema = async (name) =>
    JSON.parse(await readFile(new URL("../../schema/" + name + ".schema.json", import.meta.url)));
  ajv.addSchema(await schema("common"));
  const validate = ajv.compile(await schema("speaker"));
  assert.equal(activeExport.speakers.length, 2);
  for (const speaker of activeExport.speakers) {
    assert.ok(validate(speaker), JSON.stringify(validate.errors));
  }

  const back = session(await entry(active(s3)));
  assert.ok(back);
  assert.notEqual(back, first);
  assert.equal(await authorizeRecording(request("/", back), env), code);
  assert.match(await (await handle(request("/", back))).text(), new RegExp(code));
  assert.equal(await count(env.IDENTITY, "SELECT count(*) n FROM accounts"), 2);
  assert.equal(
    await count(env.IDENTITY, "SELECT count(*) n FROM accounts WHERE prolific_pid=?", pid),
    1,
  );
  assert.equal(await count(env.IDENTITY, "SELECT count(*) n FROM logins WHERE prolific_pid=?", pid), 2);

  const withdrawn = await handle(request("/withdraw", back, {}));
  assert.equal(withdrawn.status, 200);
  assert.match(await withdrawn.text(), /Withdrawal complete/);
  assert.equal(await authorizeRecording(request("/", first), env), null);
  assert.equal(await authorizeRecording(request("/", back), env), null);
  assert.equal(await count(env.IDENTITY, "SELECT count(*) n FROM logins WHERE prolific_pid=?", pid), 0);
  assert.deepEqual(
    await env.IDENTITY.prepare("SELECT email, prolific_pid FROM accounts WHERE speaker_number=1").first(),
    { email: null, prolific_pid: null },
  );
  for (const key of keys) assert.equal(await env.AUDIO.head(key), null);
  for (const key of keep) assert.ok(await env.AUDIO.head(key));
  assert.equal(await authorizeRecording(request("/", otherCookie), env), otherCode);
  const after = await exportData();
  assert.deepEqual(
    after.speakers.map((s) => s.code),
    [otherCode],
  );
  assert.equal(sent.length, 0);

  const fresh = await entry(active(s4));
  assert.equal(fresh.status, 303, await fresh.text());
  const returned = await handle(request("/", session(fresh)));
  assert.equal(returned.status, 200);
  assert.match(await returned.text(), /Create your speaker profile/);
  assert.equal(await count(env.IDENTITY, "SELECT count(*) n FROM accounts WHERE prolific_pid=?", pid), 0);
});

test("an authorized operator can start a withdrawal for a Prolific participant", async () => {
  const { cookie, code } = await enroll(s1);
  const { cookie: otherCookie, code: otherCode } = await enroll(s2, other);
  const keys = await storeTracks(code);
  const keep = await storeTracks(otherCode);
  const activeExport = await exportData();
  const untouched = async () => {
    assert.equal(await authorizeRecording(request("/", cookie), env), code);
    assert.equal(await authorizeRecording(request("/", otherCookie), env), otherCode);
    for (const key of [...keys, ...keep]) assert.ok(await env.AUDIO.head(key));
    assert.equal(await count(env.DATASET, "SELECT count(*) n FROM withdrawals"), 0);
    assert.equal(await count(env.IDENTITY, "SELECT count(*) n FROM logins"), 2);
    assert.deepEqual(await exportData(), activeExport);
  };

  for (const [authorization, participant, status] of [
    [undefined, pid, 403],
    ["", pid, 403],
    ["Bearer wrong", pid, 403],
    ["Bearer " + operatorToken + "x", pid, 403],
    ["Token " + operatorToken, pid, 403],
    ["Bearer " + prolificToken, pid, 403],
    ["Bearer " + operatorToken, "unknown-participant", 404],
    ["Bearer " + operatorToken, "", 404],
    ["Bearer " + operatorToken, "speaker@example.invalid", 404],
    ["Bearer " + operatorToken, otherStudy, 404],
  ]) {
    const denied = await operate(authorization, participant);
    assert.equal(denied.status, status, `${authorization} ${participant}`);
    const body = await denied.text();
    for (const value of secrets.concat(code, otherCode)) assert.ok(!body.includes(value));
    await untouched();
  }
  const notForm = await handle(
    new Request(origin + "/operator/withdraw", {
      method: "POST",
      headers: { authorization: "Bearer " + operatorToken },
      body: JSON.stringify({ prolific_pid: pid }),
    }),
  );
  assert.equal(notForm.status, 415);
  await untouched();

  const done = await operate("Bearer " + operatorToken, pid);
  assert.equal(done.status, 200);
  assert.equal(done.headers.get("cache-control"), "no-store");
  assert.deepEqual(await done.json(), { status: "complete" });
  assert.equal(await authorizeRecording(request("/", cookie), env), null);
  assert.equal(await count(env.IDENTITY, "SELECT count(*) n FROM logins WHERE prolific_pid=?", pid), 0);
  assert.deepEqual(
    await env.IDENTITY.prepare("SELECT email, prolific_pid FROM accounts WHERE speaker_number=1").first(),
    { email: null, prolific_pid: null },
  );
  for (const key of keys) assert.equal(await env.AUDIO.head(key), null);
  for (const key of keep) assert.ok(await env.AUDIO.head(key));
  assert.equal(await authorizeRecording(request("/", otherCookie), env), otherCode);
  assert.equal(await count(env.DATASET, "SELECT count(*) n FROM withdrawals WHERE code=?", code), 1);
  assert.equal((await operate("Bearer " + operatorToken, pid)).status, 404);

  const audio = env.AUDIO;
  env.AUDIO = { list: (opts) => audio.list(opts), async delete() { throw Error("simulated R2 failure"); } };
  const pending = await operate("Bearer " + operatorToken, other);
  env.AUDIO = audio;
  assert.equal(pending.status, 202);
  assert.deepEqual(await pending.json(), { status: "pending" });
  assert.equal(await authorizeRecording(request("/", otherCookie), env), null);
  assert.equal(await count(env.IDENTITY, "SELECT count(*) n FROM logins"), 0);
  assert.equal(await count(env.IDENTITY, "SELECT count(*) n FROM accounts WHERE prolific_pid IS NOT NULL"), 0);
  assert.ok(await audio.head(keep[0]));
  assert.deepEqual(await exportData(), { speakers: [], sessions: [] });
  await contributor.scheduled({}, env);
  for (const key of keep) assert.equal(await audio.head(key), null);
  assert.equal(await count(env.DATASET, "SELECT count(*) n FROM withdrawals WHERE completed_at IS NULL"), 0);
  assert.equal(sent.length, 0);
});

test("the Prolific id reaches no log, page, cookie or dataset path", async () => {
  await refused(await entry(s1), 403);
  active(s1);
  await refused(await entry(s1, other), 403);
  await refused(await entry(s1, pid, otherStudy), 403);
  submissions.get(s1).status = "TIMED-OUT";
  await refused(await entry(s1), 403);
  prolific((url) => {
    throw new TypeError("simulated outage " + url);
  });
  await refused(await entry(s1), 503);
  submissions.get(s1).status = "ACTIVE";
  recordReplies();

  const { cookie, code } = await enroll(s1);
  await refused(await entry(s1), 403);
  await storeTracks(code);
  await handle(request("/", cookie));
  await handle(request("/terms", cookie));
  await handle(request("/withdraw", cookie, {}));
  const second = await enroll(s2, other);
  await storeTracks(second.code);
  await handle(request("/operator/withdraw", "", { prolific_pid: other }));
  await operate("Bearer " + operatorToken, other);
  const third = await enroll(s3);
  await storeTracks(third.code);
  const last = await entry(active(s4));
  assert.equal(last.status, 303);
  await handle(request("/withdraw", session(last)));

  const dataset = JSON.stringify([
    await rows(env.DATASET, "SELECT * FROM speakers"),
    await rows(env.DATASET, "SELECT * FROM withdrawals"),
    await rows(env.DATASET, "SELECT sql FROM sqlite_master"),
  ]);
  const places = {
    logs: logs.join("\n"),
    pages: output.join("\n"),
    export: JSON.stringify(await exportData()),
    objectKeys: (await env.AUDIO.list({ prefix: "tracks/" })).objects.map((o) => o.key).join(),
    dataset,
  };
  assert.match(places.logs, /Prolific entry check unavailable/);
  assert.match(places.pages, /Withdrawal complete/);
  assert.ok(places.objectKeys.includes(third.code));
  for (const [place, text] of Object.entries(places)) {
    for (const value of secrets) assert.ok(!text.includes(value), `${place} repeats ${value}`);
  }
  assert.ok(!/prolific|participant/i.test(dataset), "the dataset has no column for a Prolific id");
  for (const call of calls) {
    assert.ok(call.url.startsWith(submissionPath), "Prolific is asked only about a submission");
  }

  const tables = {};
  for (const name of ["accounts", "logins", "entries", "acceptances", "magic_links"]) {
    tables[name] = await rows(env.IDENTITY, `SELECT * FROM ${name}`);
  }
  const holders = (value) =>
    Object.keys(tables).filter((name) => JSON.stringify(tables[name]).includes(value));
  assert.deepEqual(holders(pid), ["accounts", "logins"]);
  assert.deepEqual(holders(other), []);
  assert.equal(tables.accounts.filter((a) => a.prolific_pid === pid).length, 1);
  assert.equal(await count(env.IDENTITY, "SELECT count(*) n FROM accounts WHERE speaker_number<3 AND prolific_pid IS NOT NULL"), 0);
  assert.equal(sent.length, 0);
});
