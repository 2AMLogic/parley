import assert from "node:assert/strict";
import { test } from "node:test";
import contributor from "../contributor.js";
import { enroll, openEnv, registerSession, request } from "./support.js";

const SESSION = "SE0001";
const text = "The upload stopped at 40% and then the page said it was refused.";
const browser =
  "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1";

async function pairing(t) {
  const { platform, env, mailbox } = await openEnv();
  t.after(() => platform.dispose());
  const alice = await enroll(env, mailbox, "alice@example.invalid");
  const bob = await enroll(env, mailbox, "bob@example.invalid");
  const outsider = await enroll(env, mailbox, "outsider@example.invalid");
  await registerSession(env, SESSION, alice.code, bob.code);
  return { env, mailbox, alice, bob, outsider };
}

// Every row the site keeps, by table, so a test can see that a report added none.
async function kept(env) {
  const counts = {};
  for (const [name, db] of [
    ["identity", env.IDENTITY],
    ["dataset", env.DATASET],
  ]) {
    const { results } = await db
      .prepare(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '_cf_%' AND name<>'d1_migrations'",
      )
      .all();
    for (const { name: table } of results)
      counts[name + "." + table] = Object.values(
        await db.prepare(`SELECT count(*) FROM "${table}"`).first(),
      )[0];
  }
  return counts;
}

test("a participant's report reaches the operator's mailbox and is kept nowhere on the site", async (t) => {
  const { env, mailbox, alice } = await pairing(t);
  const before = await kept(env);
  const sent = mailbox.length;
  const page = await contributor.fetch(
    request("/report", alice.cookie, {
      method: "POST",
      headers: {
        "content-type": "application/x-www-form-urlencoded;charset=UTF-8",
        "user-agent": browser,
      },
      body: new URLSearchParams({ session: SESSION, text, status: "recording: stopped; upload: refused" }),
    }),
    env,
  );
  assert.equal(page.status, 200);
  const mail = mailbox.slice(sent);
  assert.equal(mail.length, 1);
  const [to, from] = [mail[0].to, mail[0].from];
  assert.equal(to, "operator@example.invalid");
  assert.equal(from, env.EMAIL_FROM);
  assert.match(mail[0].subject, new RegExp(SESSION + ".*" + alice.code));
  for (const part of [
    "Session: " + SESSION,
    "Speaker code: " + alice.code,
    "role A",
    "recording: stopped; upload: refused",
    "Safari/604.1",
    text,
  ])
    assert.ok(mail[0].text.includes(part), part);
  // The report names a speaker code and a session, never the contributor's address.
  assert.ok(!mail[0].text.includes("alice@example.invalid"));
  assert.match(mail[0].text, /Sent: \d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}/);
  assert.deepEqual(await kept(env), before, "nothing of the report is stored");
});

test("a report needs a signed-in participant of that session, also while sign-up is paused", async (t) => {
  const { env, mailbox, alice, outsider } = await pairing(t);
  const send = (cookie, fields = {}) =>
    contributor.fetch(
      request("/report", cookie, {
        method: "POST",
        headers: { "content-type": "application/x-www-form-urlencoded" },
        body: new URLSearchParams({ session: SESSION, text, ...fields }),
      }),
      env,
    );
  assert.equal((await send("")).status, 403);
  assert.equal((await send(outsider.cookie)).status, 404, "not a participant");
  assert.equal((await send(alice.cookie, { session: "SE9999" })).status, 404);
  assert.equal((await send(alice.cookie, { session: "SE1" })).status, 400);
  assert.equal((await send(alice.cookie, { session: "../x" })).status, 400);
  const elsewhere = await contributor.fetch(
    request("/report", alice.cookie, {
      method: "POST",
      headers: {
        "content-type": "application/x-www-form-urlencoded",
        origin: "https://elsewhere.example",
      },
      body: new URLSearchParams({ session: SESSION, text }),
    }),
    env,
  );
  assert.equal(elsewhere.status, 403);
  const json = await contributor.fetch(
    request("/report", alice.cookie, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ session: SESSION, text }),
    }),
    env,
  );
  assert.equal(json.status, 415);
  assert.equal((await contributor.fetch(request("/report", alice.cookie), env)).status, 404);
  assert.equal(mailbox.length, 3, "only the three sign-in links were sent");

  // Recording authorization ends with sign-up, but a participant can still report a problem.
  env.CONTRIBUTOR_SIGNUP = "false";
  assert.equal(await contributor.fetch(request("/", alice.cookie), env).then((r) => r.status), 200);
  assert.equal((await send(alice.cookie)).status, 200);
  assert.equal(mailbox.length, 4);
  assert.equal(mailbox.at(-1).to, "operator@example.invalid");
});

test("a report is refused when it is empty, too long or unreadable, and after too many", async (t) => {
  const { env, mailbox, alice } = await pairing(t);
  const send = async (fields) => {
    const response = await contributor.fetch(
      request("/report", alice.cookie, {
        method: "POST",
        headers: { "content-type": "application/x-www-form-urlencoded" },
        body: new URLSearchParams({ session: SESSION, ...fields }),
      }),
      env,
    );
    return response.status;
  };
  assert.equal(await send({ text: "" }), 400);
  assert.equal(await send({ text: "   \n " }), 400);
  assert.equal(await send({ text: "x".repeat(2001) }), 400);
  assert.equal(await send({ text: "A\u0000B" }), 400);
  assert.equal(await send({ text: "x".repeat(2000) }), 200);
  assert.equal(await send({ text: "Line one\r\nLine two\ttab" }), 200);
  assert.ok(mailbox.at(-1).text.includes("Line one\nLine two\ttab"));
  assert.equal(mailbox.length, 5);
  env.REPORT_LIMITER = { async limit() { return { success: false }; } };
  assert.equal(await send({ text }), 429);
  assert.equal(mailbox.length, 5);
});

test("a delivery that fails says so, and no report leaves without an operator address", async (t) => {
  const { env, mailbox, alice } = await pairing(t);
  const send = () =>
    contributor.fetch(
      request("/report", alice.cookie, {
        method: "POST",
        headers: { "content-type": "application/x-www-form-urlencoded" },
        body: new URLSearchParams({ session: SESSION, text }),
      }),
      env,
    );
  const email = env.EMAIL;
  env.EMAIL = { async send() { throw new Error("simulated failure"); } };
  assert.equal((await send()).status, 503);
  env.EMAIL = email;
  delete env.REPORT_TO;
  assert.equal((await send()).status, 503);
  assert.equal(mailbox.length, 3);
  env.REPORT_TO = "operator@example.invalid";
  assert.equal((await send()).status, 200);
});
