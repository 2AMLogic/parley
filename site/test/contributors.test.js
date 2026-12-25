import assert from "node:assert/strict";
import { once } from "node:events";
import { readFile } from "node:fs/promises";
import { createServer } from "node:http";
import { text } from "node:stream/consumers";
import { afterEach, beforeEach, test } from "node:test";
import Ajv2020 from "ajv/dist/2020.js";
import { chromium } from "playwright";
import { getPlatformProxy } from "wrangler";
import contributor, { authorizeRecording } from "../contributor.js";
import exporter from "../export.js";
import { signedIn } from "../auth.js";
import { apply, migrate, migrations } from "./migrations.js";

const origin = "https://parley.example";
const email = "speaker@example.invalid";
const profile = { first_language: "pt-BR", region: "Example region", age_band: "25-34" };
let platform, env, sent;

beforeEach(async () => {
  sent = undefined;
  platform = await getPlatformProxy({ configPath: "wrangler.contributors.jsonc", persist: false });
  // Each stub below has to replace a binding the configuration declares.
  for (const name of [
    "EMAIL",
    "LINK_LIMITER",
    "REPORT_LIMITER",
    "EMAIL_FROM",
    "SITE_ORIGIN",
    "CONTRIBUTOR_SIGNUP",
    "TEST_SHARE",
    "DEV_SHARE",
  ])
    assert.ok(Object.hasOwn(platform.env, name), name);
  env = {
    ...platform.env,
    EMAIL: {
      async send(message) {
        sent = message;
      },
    },
    LINK_LIMITER: {
      async limit() {
        return { success: true };
      },
    },
    REPORT_LIMITER: {
      async limit() {
        return { success: true };
      },
    },
    EMAIL_FROM: "signin@example.invalid",
    SITE_ORIGIN: origin,
    CONTRIBUTOR_SIGNUP: "true",
    TEST_SHARE: "0",
    DEV_SHARE: "0",
  };
  await migrate(env);
});

afterEach(async () => {
  await platform?.dispose();
});

function request(path, cookie = "", fields) {
  const init = { headers: { origin, cookie } };
  if (fields) Object.assign(init, { method: "POST", body: new URLSearchParams(fields) });
  return new Request(origin + path, init);
}

function submit(path, fields, cookie = "") {
  return contributor.fetch(request(path, cookie, fields), env);
}

async function signIn(address) {
  sent = undefined;
  const start = await submit("/link", { email: address });
  assert.equal(start.status, 200);
  assert.equal(sent.to, address);
  const link = new URL(sent.text.match(/https:\/\/\S+/)[0]);
  assert.equal(link.origin, origin);
  const intent = start.headers.get("set-cookie").split(";")[0];
  const token = link.hash.slice(1);
  const verify = () => submit("/verify", { token }, intent);
  assert.equal((await submit("/verify", { token })).status, 403);
  assert.equal((await contributor.fetch(request(link.pathname), env)).status, 200);
  const result = await verify();
  assert.equal(result.status, 303);
  const cookie = result.headers.getSetCookie().find((c) => c.startsWith("__Host-parley="));
  assert.match(cookie, /HttpOnly/i);
  assert.match(cookie, /Secure/i);
  assert.equal((await verify()).status, 403);
  return cookie.split(";")[0];
}

test("the identity migration keeps existing email accounts and tells the two account kinds apart", async () => {
  const fresh = await getPlatformProxy({ configPath: "wrangler.contributors.jsonc", persist: false });
  const identity = fresh.env.IDENTITY;
  const token = "e".repeat(64);
  const digest = Array.from(
    new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(token))),
    (byte) => byte.toString(16).padStart(2, "0"),
  ).join("");
  const prolificId = "invented-prolific-id";
  try {
    const files = await migrations("identity");
    await apply(identity, "identity", files.slice(0, 1));
    await identity.batch([
      identity.prepare("INSERT INTO accounts(id, email) VALUES ('existing-account', ?)").bind(email),
      identity
        .prepare("INSERT INTO logins(session_hash, email, expires_at) VALUES (?, ?, unixepoch()+3600)")
        .bind(digest, email),
      identity.prepare("INSERT INTO acceptances(account_id, version) VALUES ('existing-account', 'test-v0')"),
      identity
        .prepare("INSERT INTO magic_links(email, token_hash, intent_hash, sent_at) VALUES (?, ?, ?, unixepoch())")
        .bind(email, "a".repeat(64), "b".repeat(64)),
    ]);

    await apply(identity, "identity", files.slice(1));

    assert.deepEqual(await identity.prepare("SELECT * FROM accounts").first(), {
      speaker_number: 1,
      id: "existing-account",
      email,
      prolific_pid: null,
    });
    const login = await identity.prepare("SELECT * FROM logins").first();
    assert.deepEqual({ ...login, expires_at: "later" }, {
      session_hash: digest,
      email,
      prolific_pid: null,
      expires_at: "later",
    });
    assert.ok(login.expires_at * 1000 > Date.now() + 50 * 60 * 1000);
    assert.deepEqual(
      (await identity.prepare("SELECT account_id, version FROM acceptances").all()).results,
      [{ account_id: "existing-account", version: "test-v0" }],
    );
    assert.equal(
      await identity.prepare("SELECT count(*) n FROM magic_links WHERE email=?").bind(email).first("n"),
      1,
    );
    assert.deepEqual(
      await signedIn(new Request(origin, { headers: { cookie: "__Host-parley=" + token } }), { IDENTITY: identity }),
      { session_hash: digest, id: "existing-account", code: "S0001", reviewer: null },
    );

    for (const statement of [
      identity
        .prepare("INSERT INTO accounts(id, email, prolific_pid) VALUES ('both-kinds', ?, ?)")
        .bind(email, prolificId),
      identity.prepare(
        "INSERT INTO accounts(id, prolific_pid) VALUES ('first', ?), ('second', ?)",
      ).bind(prolificId, prolificId),
      identity.prepare("INSERT INTO logins(session_hash, expires_at) VALUES (?, unixepoch())").bind("c".repeat(64)),
      identity
        .prepare("INSERT INTO logins(session_hash, email, prolific_pid, expires_at) VALUES (?, ?, ?, unixepoch())")
        .bind("d".repeat(64), email, prolificId),
    ]) {
      await assert.rejects(statement.run(), /constraint/);
    }

    await identity.batch([
      identity.prepare("INSERT INTO accounts(id, prolific_pid) VALUES ('prolific-account', ?)").bind(prolificId),
      identity
        .prepare("INSERT INTO logins(session_hash, prolific_pid, expires_at) VALUES (?, ?, unixepoch()+3600)")
        .bind("f".repeat(64), prolificId),
    ]);
    assert.deepEqual(
      (
        await identity.prepare(
          "SELECT a.speaker_number, a.account_id, l.email, l.prolific_pid FROM login_accounts a JOIN logins l ON l.session_hash=a.session_hash ORDER BY a.speaker_number",
        ).all()
      ).results,
      [
        { speaker_number: 1, account_id: "existing-account", email, prolific_pid: null },
        { speaker_number: 2, account_id: "prolific-account", email: null, prolific_pid: prolificId },
      ],
    );
  } finally {
    await fresh.dispose();
  }
});

test("an active reviewer can sign in with enrollment paused and no speaker profile", async () => {
  env.CONTRIBUTOR_SIGNUP = "false";
  await env.IDENTITY.prepare("INSERT INTO reviewers(email) VALUES (?)").bind(email).run();
  const cookie = await signIn(email);
  const home = await contributor.fetch(request("/", cookie), env);
  assert.equal(home.headers.get("Location"), "/review");
  assert.equal((await contributor.fetch(request("/review", cookie), env)).status, 200);
  assert.equal(await authorizeRecording(request("/", cookie), env), null);
  await env.IDENTITY.prepare("UPDATE reviewers SET active=0 WHERE email=?").bind(email).run();
  assert.equal((await contributor.fetch(request("/review", cookie), env)).status, 403);
});

test("a contributor can request a sign-in link from the browser form", async () => {
  await using server = createServer(async (req, res) => {
    const request = new Request(new URL(req.url, env.SITE_ORIGIN), {
      method: req.method,
      headers: req.headers,
      body: req.method === "POST" ? await text(req) : undefined,
    });
    const response = await contributor.fetch(request, env);
    res.writeHead(response.status, Object.fromEntries(response.headers));
    res.end(await response.text());
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  env.SITE_ORIGIN = `http://127.0.0.1:${server.address().port}`;

  await using browser = await chromium.launch();
  const page = await browser.newPage();
  await page.goto(env.SITE_ORIGIN);
  await page.getByLabel("Contact email").fill(email);
  await page.getByRole("button", { name: "Send sign-in link" }).click();
  assert.equal(await page.getByRole("heading", { level: 1 }).innerText(), "Check your email");
  assert.equal(sent.to, email);
});

test("enrollment is gated and recording requires an adult with current operator terms", async () => {
  env.CONTRIBUTOR_SIGNUP = "false";
  assert.equal((await submit("/signup", profile)).status, 404);
  assert.equal((await submit("/consent", { version: "v1" })).status, 404);
  sent = undefined;
  await submit("/link", { email });
  assert.equal(sent, undefined);

  env.CONTRIBUTOR_SIGNUP = "true";
  const cookie = await signIn(email);
  const signedIn = request("/", cookie);
  assert.equal(await authorizeRecording(request("/"), env), null);
  assert.equal((await submit("/signup", { ...profile, age_band: "under-18" }, cookie)).status, 403);
  assert.equal(await env.IDENTITY.prepare("SELECT count(*) n FROM accounts").first("n"), 0);
  assert.equal((await submit("/signup", profile, cookie)).status, 303);
  const crossOrigin = request("/consent", cookie, { version: "test-v1" });
  crossOrigin.headers.set("Origin", "https://elsewhere.example");
  assert.equal((await contributor.fetch(crossOrigin, env)).status, 403);
  assert.equal(await authorizeRecording(signedIn, env), null);
  assert.match(await (await contributor.fetch(request("/terms", cookie), env)).text(), /placeholder/i);
  assert.equal((await submit("/consent", { version: "placeholder" }, cookie)).status, 409);

  env.TERMS_VERSION = "test-v1";
  env.TERMS_TEXT = "Synthetic test fixture";
  const form = await (await contributor.fetch(request("/terms", cookie), env)).text();
  assert.match(form, /Synthetic test fixture/);
  assert.match(form, /test-v1/);
  assert.equal(await authorizeRecording(signedIn, env), null);
  assert.equal((await submit("/consent", { version: "test-v1" }, cookie)).status, 303);
  const record = await env.IDENTITY.prepare(
    "SELECT a.email, c.version, c.accepted_at FROM acceptances c JOIN accounts a ON a.id=c.account_id",
  ).first();
  assert.equal(record.email, email);
  assert.equal(record.version, "test-v1");
  assert.equal((await submit("/consent", { version: "test-v1" }, cookie)).status, 303);
  assert.equal(await env.IDENTITY.prepare("SELECT count(*) n FROM acceptances").first("n"), 1);
  assert.ok(Math.abs(Date.now() / 1000 - record.accepted_at) < 60);
  assert.equal(await authorizeRecording(signedIn, env), "S0001");
  env.TERMS_VERSION = "test-v2";
  assert.equal(await authorizeRecording(signedIn, env), null);
  assert.equal((await submit("/consent", { version: "test-v1" }, cookie)).status, 409);
  assert.equal((await submit("/consent", { version: "test-v2" }, cookie)).status, 303);
  assert.equal(await authorizeRecording(signedIn, env), "S0001");
  await env.DATASET.prepare("UPDATE speakers SET age_band='under-18' WHERE code='S0001'").run();
  assert.equal(await authorizeRecording(signedIn, env), null);
});

async function exportData() {
  const response = await exporter.fetch(
    new Request(origin + "/export", {
      headers: { Authorization: "Bearer synthetic-export-token" },
    }),
    { DATASET: env.DATASET, EXPORT_TOKEN: "synthetic-export-token" },
  );
  assert.equal(response.status, 200);
  return response.json();
}

test("withdrawal fences the dataset before deleting all copies and can resume after failure", async () => {
  env.CONTRIBUTOR_SIGNUP = "true";
  env.TERMS_VERSION = "test-v3";
  env.TERMS_TEXT = "Synthetic test fixture";
  const enroll = async (address) => {
    const cookie = await signIn(address);
    assert.equal((await submit("/signup", profile, cookie)).status, 303);
    assert.equal((await submit("/consent", { version: env.TERMS_VERSION }, cookie)).status, 303);
    return [cookie, await authorizeRecording(request("/", cookie), env)];
  };
  const [cookie, code] = await enroll("withdraw@example.invalid");
  const [, other] = await enroll("other@example.invalid");
  const [, third] = await enroll("third@example.invalid");
  await env.DATASET.prepare("INSERT INTO sessions (id, speaker_a, speaker_b) VALUES ('SE0001', ?, ?)")
    .bind(other, code)
    .run();
  await env.DATASET.prepare(
    "INSERT INTO sessions(id,speaker_a,speaker_b) VALUES ('SE0002',?,?),('SE0003',?,?)",
  )
    .bind(code, third, third, other)
    .run();
  const unaffected = { id: "SE0003", speaker_a: third, speaker_b: other };
  const keys = ["original.wav", "normalized.flac"].map((name) => "tracks/" + code + "/SE0001/" + name);
  const keep = "tracks/" + other + "/SE0001/original.wav";
  for (const key of [...keys, keep]) await env.AUDIO.put(key, "synthetic bytes");

  const active = await exportData();
  const ajv = new Ajv2020();
  const schema = async (name) =>
    JSON.parse(await readFile(new URL("../../schema/" + name + ".schema.json", import.meta.url)));
  ajv.addSchema(await schema("common"));
  const validate = ajv.compile(await schema("speaker"));
  const speaker = active.speakers.find((s) => s.code === code);
  assert.ok(validate(speaker), JSON.stringify(validate.errors));
  assert.deepEqual(active.sessions, [
    { id: "SE0001", speaker_a: other, speaker_b: code },
    { id: "SE0002", speaker_a: code, speaker_b: third },
    unaffected,
  ]);
  const privateId = await env.IDENTITY.prepare("SELECT id FROM accounts WHERE email=?")
    .bind("withdraw@example.invalid")
    .first("id");
  for (const value of ["@example.invalid", privateId, "test-v3", "accepted_at"]) {
    assert.ok(!JSON.stringify(active).includes(value));
  }
  assert.equal((await exporter.fetch(request("/export"), { DATASET: env.DATASET })).status, 403);

  const audio = env.AUDIO;
  env.AUDIO = {
    list: (opts) => audio.list(opts),
    async delete() {
      throw Error("simulated R2 failure");
    },
  };
  env.CONTRIBUTOR_SIGNUP = "false";
  assert.equal((await submit("/withdraw", {}, cookie)).status, 202);
  const pending = await env.DATASET.prepare("SELECT * FROM withdrawals WHERE code=?").bind(code).first();
  assert.ok(pending.requested_at);
  assert.ok(await audio.head(keys[0]));
  assert.equal(
    await env.IDENTITY.prepare("SELECT email FROM accounts WHERE id=?").bind(privateId).first("email"),
    null,
  );
  assert.equal(pending.completed_at, null);
  env.CONTRIBUTOR_SIGNUP = "true";
  assert.equal(await authorizeRecording(request("/", cookie), env), null);
  const withdrawn = await exportData();
  assert.ok(!withdrawn.speakers.some((s) => s.code === code));
  assert.ok(withdrawn.speakers.some((s) => s.code === other));
  assert.deepEqual(withdrawn.sessions, [unaffected]);

  // Limit one retry to a single key to exercise truncated R2 listings.
  env.AUDIO = { list: (opts) => audio.list({ ...opts, limit: 1 }), delete: (keys) => audio.delete(keys) };
  await contributor.scheduled({}, env);
  assert.equal(
    await env.DATASET.prepare("SELECT completed_at FROM withdrawals WHERE code=?")
      .bind(code)
      .first("completed_at"),
    null,
  );
  env.AUDIO = audio;
  await contributor.scheduled({}, env);
  for (const key of keys) assert.equal(await audio.head(key), null);
  assert.ok(await audio.head(keep));
  assert.ok(
    await env.DATASET.prepare("SELECT completed_at FROM withdrawals WHERE code=?")
      .bind(code)
      .first("completed_at"),
  );
  assert.deepEqual(await exportData(), withdrawn);
});

test("sign-up draws a speaker's split once from the shares and refuses without valid ones", async (t) => {
  const split = async (address) => {
    const { code } = await env.IDENTITY.prepare(
      "SELECT printf('S%04d', speaker_number) AS code FROM accounts WHERE email=?",
    )
      .bind(address)
      .first();
    return (
      await env.DATASET.prepare("SELECT split FROM speakers WHERE code=?").bind(code).first()
    )?.split;
  };
  const invalid = [
    [undefined, "unset"],
    ["", "empty"],
    [" ", "blank"],
    ["abc", "text"],
    ["-0.1", "negative"],
    ["1.5", "too-large"],
  ];
  for (const [testShare, devShare, name] of [
    ...invalid.map(([share, name]) => [share, "0", `test-${name}`]),
    ...invalid.map(([share, name]) => ["0", share, `dev-${name}`]),
    ["0.75", "0.5", "sum-too-large"],
    ["1", "0.1", "all-test-and-some-dev"],
  ]) {
    Object.assign(env, { TEST_SHARE: testShare, DEV_SHARE: devShare });
    const refused = await submit("/signup", profile, await signIn(`${name}@example.invalid`));
    assert.equal(refused.status, 500, name);
    assert.match(await refused.text(), /TEST_SHARE and DEV_SHARE must each be a number from 0 to 1/);
  }
  assert.equal(await env.DATASET.prepare("SELECT count(*) n FROM speakers").first("n"), 0);
  assert.equal(await env.IDENTITY.prepare("SELECT count(*) n FROM accounts").first("n"), 0);

  const draws = [0.09, 0.1];
  t.mock.method(Math, "random", () => draws.shift());
  Object.assign(env, { TEST_SHARE: "0.1", DEV_SHARE: "0" });
  const reserved = await signIn("reserved@example.invalid");
  const kept = await signIn("kept@example.invalid");
  assert.equal((await submit("/signup", profile, reserved)).status, 303);
  assert.equal((await submit("/signup", profile, kept)).status, 303);
  assert.equal(await split("reserved@example.invalid"), "test");
  assert.equal(await split("kept@example.invalid"), "train");

  env.TEST_SHARE = "1";
  assert.equal((await submit("/signup", profile, kept)).status, 303);
  Object.assign(env, { TEST_SHARE: "0", DEV_SHARE: "1" });
  assert.equal((await submit("/signup", profile, reserved)).status, 303);
  assert.equal(await split("reserved@example.invalid"), "test");
  assert.equal(await split("kept@example.invalid"), "train");

  env.TERMS_VERSION = "test-v1";
  env.TERMS_TEXT = "Synthetic test fixture";
  const another = await signIn("another@example.invalid");
  assert.equal((await submit("/signup", profile, another)).status, 303);
  for (const cookie of [reserved, kept, another])
    assert.equal((await submit("/consent", { version: env.TERMS_VERSION }, cookie)).status, 303);
  await env.DATASET.prepare(
    "INSERT INTO sessions (id, speaker_a, speaker_b) VALUES ('SE0001', 'S0001', 'S0002'), ('SE0002', 'S0002', 'S0003')",
  ).run();
  const exported = await exportData();
  assert.deepEqual(
    exported.speakers.map(({ code, split }) => [code, split]),
    [["S0001", "test"], ["S0002", "train"], ["S0003", "train"]],
  );
  assert.deepEqual(exported.sessions, [{ id: "SE0002", speaker_a: "S0002", speaker_b: "S0003" }]);
});

test("one draw puts a new speaker in test, dev or train, and the split is kept", async (t) => {
  let draw;
  const random = t.mock.method(Math, "random", () => draw);
  // Binary fractions, so that the boundaries are exact.
  const cases = [
    ["0.25", "0.5", 0, "test"],
    ["0.25", "0.5", 0.2499, "test"],
    ["0.25", "0.5", 0.25, "dev"],
    ["0.25", "0.5", 0.7499, "dev"],
    ["0.25", "0.5", 0.75, "train"],
    ["0.25", "0.5", 0.9999, "train"],
    // No dev share: the draws are those of the test share alone.
    ["0.25", "0", 0.2499, "test"],
    ["0.25", "0", 0.25, "train"],
    ["0", "0", 0, "train"],
    // The two may add up to exactly 1.
    ["0.7", "0.3", 0.9999, "dev"],
    ["0", "1", 0, "dev"],
  ];
  const speakers = [];
  for (const [index, [testShare, devShare, value, expected]] of cases.entries()) {
    Object.assign(env, { TEST_SHARE: testShare, DEV_SHARE: devShare });
    draw = value;
    const cookie = await signIn(`draw-${index}@example.invalid`);
    const before = random.mock.callCount();
    assert.equal((await submit("/signup", profile, cookie)).status, 303);
    assert.equal(random.mock.callCount(), before + 1);
    speakers.push({ cookie, expected });
  }
  const splits = async () =>
    (await env.DATASET.prepare("SELECT split FROM speakers ORDER BY code").all()).results.map(
      ({ split }) => split,
    );
  const expected = speakers.map((speaker) => speaker.expected);
  assert.deepEqual(await splits(), expected);

  for (const [testShare, devShare] of [["1", "0"], ["0", "1"], ["0", "0"]]) {
    Object.assign(env, { TEST_SHARE: testShare, DEV_SHARE: devShare });
    draw = 0;
    for (const { cookie } of speakers)
      assert.equal((await submit("/signup", profile, cookie)).status, 303);
    assert.deepEqual(await splits(), expected);
  }
});
