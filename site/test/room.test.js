import assert from "node:assert/strict";
import { createHash, randomBytes } from "node:crypto";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { afterEach, beforeEach, test } from "node:test";
import { chromium } from "playwright";
import { getPlatformProxy, unstable_startWorker } from "wrangler";
import contributor, { authorizeRecording } from "../contributor.js";
import exporter from "../export.js";
import { handoff } from "../handoff.js";
import { deviceClasses, roomNoise } from "../pages.js";
import { pair } from "../pair.js";
import { migrate } from "./migrations.js";

const origin = "https://parley.example";
const terms = "test-room-v1";
const pharmacy = { card: "pharmacy-pickup", seed: 3, today: "2026-12-23" };
const fixture = (name) => fileURLToPath(new URL("fixtures/" + name + ".yml", import.meta.url));
const digest = (text) => createHash("sha256").update(text).digest("hex");
let platform, env, state, worker;

// The platform proxy sets up the databases; the dev server then serves that same state, so
// the browser test reaches the Durable Object, which the proxy cannot run.
async function serve() {
  await platform.dispose();
  platform = null;
  const port = await new Promise((resolve) => {
    const probe = createServer();
    probe.listen(0, "127.0.0.1", () => {
      const { port } = probe.address();
      probe.close(() => resolve(port));
    });
  });
  const url = "http://127.0.0.1:" + port;
  const text = (value) => ({ type: "plain_text", value });
  worker = await unstable_startWorker({
    config: "wrangler.contributors.jsonc",
    dev: { persist: state, server: { hostname: "127.0.0.1", port }, logLevel: "none" },
    bindings: {
      SITE_ORIGIN: text(url),
      CONTRIBUTOR_SIGNUP: text("true"),
      TERMS_VERSION: text(terms),
      TERMS_TEXT: text("Synthetic test fixture"),
      REPORT_TO: text("operator@example.invalid"),
    },
  });
  await worker.url;
  return url;
}

async function speaker(email, language, { split = "train", released = true } = {}) {
  const value = randomBytes(32).toString("hex");
  const [, , account] = await env.IDENTITY.batch([
    env.IDENTITY.prepare("INSERT INTO logins(session_hash,email,expires_at) VALUES (?,?,unixepoch()+86400)").bind(
      digest(value),
      email,
    ),
    env.IDENTITY.prepare("INSERT INTO accounts(id,email) VALUES (?,?)").bind(
      crypto.randomUUID(),
      email,
    ),
    env.IDENTITY.prepare(
      "SELECT id, printf('S%04d',speaker_number) AS code FROM accounts WHERE email=?",
    ).bind(email),
  ]);
  const { id, code } = account.results[0];
  await env.IDENTITY.prepare("INSERT INTO acceptances(account_id,version) VALUES (?,?)")
    .bind(id, terms)
    .run();
  await env.DATASET.prepare(
    "INSERT INTO speakers(code,first_language,region,age_band,split,release_enabled) VALUES (?,?,?,?,?,?)",
  )
    .bind(code, language, "Test region", "25-34", split, released)
    .run();
  return { email, code, value, cookie: "__Host-parley=" + value };
}

function request(path, cookie = "", headers = {}) {
  return new Request(origin + path, { headers: { origin, cookie, ...headers } });
}

const signal = (id, cookie, headers) =>
  contributor.fetch(
    request(`/room/${id}/signal`, cookie, { Upgrade: "websocket", ...headers }),
    env,
  );

async function stored(session) {
  const row = await env.DATASET.prepare(
    "SELECT s.speaker_a, s.speaker_b, r.card, r.card_version, r.card_fill, r.half_a, r.half_b, r.clock_zero FROM sessions s JOIN rooms r ON r.session=s.id WHERE s.id=?",
  )
    .bind(session)
    .first();
  return {
    ...row,
    card_fill: JSON.parse(row.card_fill),
    half_a: JSON.parse(row.half_a),
    half_b: JSON.parse(row.half_b),
  };
}

beforeEach(async () => {
  state = await mkdtemp(join(tmpdir(), "parley-room-"));
  platform = await getPlatformProxy({
    configPath: "wrangler.contributors.jsonc",
    persist: { path: join(state, "v3") },
  });
  env = {
    ...platform.env,
    EMAIL: { async send() {} },
    LINK_LIMITER: { async limit() {} },
    EMAIL_FROM: "signin@example.invalid",
    SITE_ORIGIN: origin,
    CONTRIBUTOR_SIGNUP: "true",
    TERMS_VERSION: terms,
    TERMS_TEXT: "Synthetic test fixture",
    REPORT_LIMITER: {
      async limit() {
        return { success: true };
      },
    },
    REPORT_TO: "operator@example.invalid",
  };
  await migrate(env);
});

afterEach(async () => {
  await worker?.dispose();
  await platform?.dispose();
  worker = platform = null;
  await rm(state, { recursive: true, force: true });
});

test("pairing registers a session with both speakers and one filled card", async () => {
  const a = await speaker("first@example.invalid", "en-US");
  const b = await speaker("second@example.invalid", "es");
  const first = await pair(env, { a: a.code, b: b.code, ...pharmacy, allowUnchecked: true });
  assert.equal(first.session, "SE0001");
  assert.deepEqual(
    { a: first.a, b: first.b, card: first.card, version: first.version, status: first.status },
    { a: "S0001", b: "S0002", card: "pharmacy-pickup", version: 1, status: "example" },
  );
  const room = await stored("SE0001");
  assert.deepEqual([room.speaker_a, room.speaker_b], ["S0001", "S0002"]);
  assert.equal(room.card, "pharmacy-pickup");
  const shown = (half) =>
    Object.fromEntries(half.details.map((detail) => [detail.key, detail.text]));
  const [mine, yours] = [shown(room.half_a), shown(room.half_b)];
  assert.deepEqual(Object.keys(mine), ["customer_name", "prescription_number", "items", "copay"]);
  assert.deepEqual(Object.keys(yours), [
    "customer_name",
    "items",
    "copay",
    "ready_time",
    "pharmacy_phone",
  ]);
  assert.equal(mine.customer_name, yours.customer_name);
  assert.equal(mine.prescription_number, room.card_fill.details.prescription_number.text.en);
  assert.equal(yours.pharmacy_phone, room.card_fill.details.pharmacy_phone.text.es);
  assert.match(room.half_a.goal, new RegExp(mine.customer_name));
  assert.match(room.half_b.goal, new RegExp(yours.customer_name));
  assert.equal(room.half_a.language, "en");
  assert.equal(room.half_b.language, "es");
  assert.equal(
    (await pair(env, { a: a.code, b: b.code, ...pharmacy, allowUnchecked: true })).session,
    "SE0002",
  );
});

test("pairing takes a card file and pairs two speakers of one language", async () => {
  const a = await speaker("first@example.invalid", "es-MX");
  const b = await speaker("second@example.invalid", "es");
  const same = await pair(env, {
    a: a.code,
    b: b.code,
    card: fixture("same-language-card"),
    seed: 5,
    today: pharmacy.today,
    allowUnchecked: true,
  });
  const room = await stored(same.session);
  assert.deepEqual([room.half_a.language, room.half_b.language], ["es", "es"]);
  assert.match(room.half_a.constraints.join(" "), /español/);
});

test("pairing refuses speakers who could never be released together, and unchecked cards", async () => {
  const a = await speaker("first@example.invalid", "en");
  const b = await speaker("second@example.invalid", "es");
  const c = await speaker("third@example.invalid", "es-419", { split: "test" });
  await speaker("fourth@example.invalid", "es");
  await env.DATASET.prepare("INSERT INTO withdrawals(code) VALUES ('S0004')").run();
  const refused = async (options, pattern) => {
    await assert.rejects(
      pair(env, { a: a.code, b: b.code, ...pharmacy, allowUnchecked: true, ...options }),
      pattern,
    );
  };
  await refused({ a: "S0009", b: b.code }, /Unknown speaker S0009/);
  await refused({ a: a.code, b: "S0004" }, /S0004 has withdrawn/);
  await refused({ a: a.code, b: a.code }, /two different speakers/);
  await refused({ a: a.code, b: c.code }, /different dataset splits \(train and test\)/);
  await refused({ a: a.code, b: a.code.toLowerCase() }, /letter S followed by four digits/);
  await refused(
    { a: b.code, b: a.code },
    /S0002 speaks es, but role A of card pharmacy-pickup speaks en/,
  );
  await refused({ card: "no-such-card" }, /no card with id 'no-such-card'/);
  assert.equal(await env.DATASET.prepare("SELECT count(*) n FROM sessions").first("n"), 0);

  for (const card of ["pharmacy-pickup", fixture("draft-card")]) {
    await assert.rejects(
      pair(env, { a: a.code, b: b.code, ...pharmacy, card }),
      /is (example|draft)/,
    );
  }
  const production = await pair(env, {
    a: a.code,
    b: b.code,
    card: fixture("production-card"),
    seed: 7,
  });
  assert.equal((await stored(production.session)).card, "test-cafe-order");
  assert.equal(production.status, "production");
});

test("a change in eligibility before the write leaves sessions and rooms untouched", async () => {
  const a = await speaker("first@example.invalid", "en");
  const b = await speaker("second@example.invalid", "es");
  const db = env.DATASET;
  // A previous session without a room must never receive this pairing's card.
  await db.prepare("INSERT INTO sessions VALUES ('SE0001', ?, ?)").bind(a.code, b.code).run();
  for (const change of [
    "UPDATE speakers SET split='dev' WHERE code=?",
    "INSERT INTO withdrawals(code) VALUES (?)",
  ]) {
    const dataset = {
      prepare: (sql) => db.prepare(sql),
      async batch(statements) {
        await db.prepare(change).bind(b.code).run();
        return db.batch(statements);
      },
    };
    await assert.rejects(
      pair({ DATASET: dataset }, { a: a.code, b: b.code, ...pharmacy, allowUnchecked: true }),
      /eligibility changed/,
    );
    assert.equal(await db.prepare("SELECT count(*) FROM sessions").first("count(*)"), 1);
    assert.equal(await db.prepare("SELECT count(*) FROM rooms").first("count(*)"), 0);
    await db.prepare("UPDATE speakers SET split='train' WHERE code=?").bind(b.code).run();
  }
});

test("the export drops a session whose speakers are in different splits", async () => {
  const a = await speaker("first@example.invalid", "en");
  const b = await speaker("second@example.invalid", "es");
  const c = await speaker("third@example.invalid", "es", { split: "test" });
  await env.DATASET.prepare(
    "INSERT INTO sessions(id,speaker_a,speaker_b) VALUES ('SE0001',?,?),('SE0002',?,?)",
  )
    .bind(a.code, b.code, a.code, c.code)
    .run();
  const response = await exporter.fetch(
    request("/export", "", { Authorization: "Bearer synthetic-export-token" }),
    {
      DATASET: env.DATASET,
      EXPORT_TOKEN: "synthetic-export-token",
    },
  );
  assert.equal(response.status, 200);
  const { sessions } = await response.json();
  assert.deepEqual(sessions, [{ id: "SE0001", speaker_a: "S0001", speaker_b: "S0002" }]);
});

test("a room admits only its assigned speakers and shows each one role's half", async () => {
  const a = await speaker("first@example.invalid", "en");
  const b = await speaker("second@example.invalid", "es");
  const outsider = await speaker("third@example.invalid", "en");
  const { session } = await pair(env, { a: a.code, b: b.code, ...pharmacy, allowUnchecked: true });
  const room = await stored(session);
  const detail = (half, key) => half.details.find((d) => d.key === key).text;
  const privateA = detail(room.half_a, "prescription_number");
  const privateB = [detail(room.half_b, "ready_time"), detail(room.half_b, "pharmacy_phone")];

  const page = async (cookie) => contributor.fetch(request(`/room/${session}`, cookie), env);
  const card = async (cookie) => contributor.fetch(request(`/room/${session}/card`, cookie), env);
  const script = await contributor.fetch(request("/room.js"), env);
  assert.equal(script.status, 200);
  const client = await script.text();
  assert.match(client, /getUserMedia/);
  assert.match(client, /from "\/recorder\.js"/, "the room uses the recorder, not a copy of it");
  // The session clock starts when a participant first opens the room, once, and both read it.
  assert.equal((await stored(session)).clock_zero, null);
  const before = Date.now();
  const zero = /data-zero="(\d+)"/.exec(await (await page(a.cookie)).text())?.[1];
  assert.ok(/^\d+$/.test(zero ?? ""), "the page names the zero of the session clock");
  assert.ok(Number(zero) >= before - 1000 && Number(zero) <= Date.now() + 1000);
  await new Promise((done) => setTimeout(done, 5));
  assert.equal(/data-zero="(\d+)"/.exec(await (await page(b.cookie)).text())?.[1], zero);
  assert.equal((await stored(session)).clock_zero, Number(zero));

  for (const [who, role, language, title, own, other] of [
    [a, "A", "en", "Your recording room", privateA, privateB],
    [b, "B", "es", "Tu sala de grabación", privateB, [privateA]],
  ]) {
    assert.equal(await authorizeRecording(request("/", who.cookie), env), who.code);
    const html = await (await page(who.cookie)).text();
    assert.ok(html.includes(`<section id="room" data-session="${session}" data-role="${role}" data-language="${language}" data-zero="${zero}">`), "the page carries the session clock's zero");
    assert.ok(html.includes(`<h1>${title}</h1>`));
    assert.match(html, /<script type="module" src="\/room\.js"><\/script>/);
    assert.match(html, /class="recorder" aria-label="Recording status"|class="recorder" aria-label="Estado de la grabación"/);
    // Each participant can report a problem from the room, in the language of their role.
    assert.ok(html.includes('<form id="report-form" method="post" action="/report">'));
    assert.ok(html.includes(`<input type="hidden" name="session" value="${session}">`));
    assert.match(html, /<textarea name="text" maxlength="2000" rows="4" required>/);
    assert.ok(html.includes(role === "A" ? "Report a problem privately" : "Informar de un problema en privado"));
    assert.ok(html.includes(role === "A" ? "Finish and send your recording" : "Terminar y enviar mi grabación"));
    const questions = {
      A: ["What are you recording on?", "How noisy is the place you are recording in?"],
      B: ["¿Con qué estás grabando?", "¿Cuánto ruido hay en el lugar donde grabas?"],
    };
    for (const question of questions[role]) assert.ok(html.includes(question), question);
    for (const question of questions[role === "A" ? "B" : "A"]) assert.ok(!html.includes(question));
    const choices = (id) =>
      [...html.matchAll(new RegExp(`<select id="${id}" required>(.*?)</select>`, "g"))].flatMap(
        ([, body]) => [...body.matchAll(/<option value="([^"]*)"/g)].map(([, value]) => value),
      );
    assert.deepEqual(choices("device-class"), ["", ...deviceClasses]);
    assert.deepEqual(choices("room-noise"), ["", ...roomNoise]);
    assert.ok(
      html.includes(
        role === "A"
          ? `Speaker ${who.code}, you are role A`
          : `Hablante ${who.code}, eres el rol B`,
      ),
    );
    assert.ok(html.includes(`<div lang="${language}">`));
    assert.ok(html.includes("placeholder card") || html.includes("marcador de posición"));
    assert.equal((await card(who.cookie)).headers.get("Cache-Control"), "no-store");
    const data = await (await card(who.cookie)).json();
    assert.deepEqual(data, {
      session,
      role,
      card: role === "A" ? room.half_a : room.half_b,
      iceServers: [],
      iceTransportPolicy: "all",
    });
    for (const text of [html, JSON.stringify(data)]) {
      for (const value of [own].flat()) assert.ok(text.includes(value), `${role} sees ${value}`);
      for (const value of other) assert.ok(!text.includes(value), `${role} does not see ${value}`);
    }
  }
  const headers = (await page(a.cookie)).headers;
  assert.match(headers.get("Content-Security-Policy"), /connect-src 'self'/);
  assert.equal(headers.get("Cache-Control"), "no-store");

  const connection = async () => {
    const { iceServers, iceTransportPolicy } = await (await card(a.cookie)).json();
    return { iceServers, iceTransportPolicy };
  };
  env.ROOM_ICE_SERVERS = "[]";
  assert.deepEqual(await connection(), { iceServers: [], iceTransportPolicy: "all" });
  const stun = { urls: ["stun:stun.example.com:3478"] };
  env.ROOM_ICE_SERVERS = JSON.stringify([stun]);
  assert.deepEqual(await connection(), { iceServers: [stun], iceTransportPolicy: "all" });
  for (const url of ["turn:turn.example.com", "TURN:turn.example.com", "TuRnS:turn.example.com"]) {
    const turn = { urls: url, username: "synthetic", credential: "synthetic" };
    env.ROOM_ICE_SERVERS = JSON.stringify([stun, turn]);
    assert.deepEqual(await connection(), {
      iceServers: [stun, { ...turn, urls: [url] }],
      iceTransportPolicy: "relay",
    });
  }
  const invalidLists = ["not JSON", "null", "{}", '[{"urls":[]}]', JSON.stringify([stun, { urls: 7 }])];
  for (const invalid of invalidLists) {
    env.ROOM_ICE_SERVERS = invalid;
    assert.equal((await card(a.cookie)).status, 503);
  }
  delete env.ROOM_ICE_SERVERS;

  // Nobody else enters: not signed in, not assigned, or no longer eligible.
  assert.equal((await page("")).status, 403);
  assert.equal((await card("")).status, 403);
  assert.equal((await signal(session, "")).status, 403);
  assert.equal((await page(outsider.cookie)).status, 404);
  assert.equal((await card(outsider.cookie)).status, 404);
  assert.equal((await signal(session, outsider.cookie)).status, 404);
  assert.equal(
    (await signal(session, a.cookie, { Origin: "https://elsewhere.example" })).status,
    403,
  );
  for (const path of [
    "/room",
    "/room/SE9999",
    "/room/SE1",
    `/room/${session}/other`,
    `/room/${session}/card/x`,
  ]) {
    assert.equal((await contributor.fetch(request(path, a.cookie), env)).status, 404, path);
  }
  delete env.REPORT_TO;
  assert.ok(!(await (await page(a.cookie)).text()).includes("report-form"), "no report form without an operator address");
  env.REPORT_TO = "operator@example.invalid";

  await env.IDENTITY.prepare("UPDATE acceptances SET version='old'").run();
  assert.equal((await page(a.cookie)).status, 403);
  assert.equal((await signal(session, a.cookie)).status, 403);
  await env.IDENTITY.prepare("UPDATE acceptances SET version=?").bind(terms).run();
  await env.DATASET.prepare("INSERT INTO withdrawals(code) VALUES (?)").bind(b.code).run();
  assert.equal((await page(b.cookie)).status, 403);
  assert.equal((await page(a.cookie)).status, 200);
  env.CONTRIBUTOR_SIGNUP = "false";
  assert.equal((await page(a.cookie)).status, 403);
});

async function enter(browser, url, session, who, microphone) {
  const context = await browser.newContext();
  // Full Chromium follows each context's own permissions, where the headless shell cannot.
  if (microphone) await context.grantPermissions(["microphone"], { origin: url });
  await context.addCookies([
    {
      name: "__Host-parley",
      value: who.value,
      domain: "127.0.0.1",
      path: "/",
      secure: true,
      httpOnly: true,
      sameSite: "Lax",
    },
  ]);
  const page = await context.newPage();
  await page.goto(url + "/room/" + session);
  return page;
}

// Keep a handle on the one microphone stream, as the room client holds it.
async function enterWithMicrophone(browser, url, session, who) {
  const page = await enter(browser, url, session, who, true);
  await page.evaluate(() => {
    const devices = navigator.mediaDevices;
    const capture = devices.getUserMedia.bind(devices);
    devices.getUserMedia = async (constraints) => {
      const stream = await capture(constraints);
      window.mic = stream.getAudioTracks()[0];
      window.constraints = constraints;
      return stream;
    };
  });
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  return { page, errors };
}

async function answer(page, device, room) {
  await page.locator("#device-class").selectOption(device);
  await page.locator("#room-noise").selectOption(room);
}

const steps = (page) =>
  page
    .locator("#room [data-step]")
    .evaluateAll((els) => els.filter((e) => !e.hidden).map((e) => e.dataset.step));

test("a recording that cannot start releases the microphone and says to reload", async () => {
  const a = await speaker("first@example.invalid", "en");
  const b = await speaker("second@example.invalid", "es");
  const { session } = await pair(env, { a: a.code, b: b.code, ...pharmacy, allowUnchecked: true });
  const url = await serve();
  await using browser = await chromium.launch({
    channel: "chromium",
    args: ["--use-fake-device-for-media-stream"],
  });
  const { page, errors } = await enterWithMicrophone(browser, url, session, a);
  // The session clock does not answer, so the recorder cannot place the track.
  await page.route("**/clock", (route) => route.abort());
  await page.locator("#check").click();
  await page.locator("#join").click();
  assert.deepEqual(await steps(page), ["passed"]);
  assert.equal(await page.locator('[data-state="idle"]').isVisible(), true);
  await page.locator("#device-class").selectOption("phone");
  await page.locator("#join").click();
  assert.deepEqual(await steps(page), ["passed"]);
  await answer(page, "phone", "moderate");
  await page.locator("#join").click();
  const closed = page.locator('[data-status="closed"]');
  await closed.waitFor();
  assert.match(await closed.innerText(), /Reload this page/);
  assert.equal(await page.evaluate(() => window.mic.readyState), "ended");
  assert.equal(await page.locator("#finish").isVisible(), false);
  // The microphone is the recorder's, with the browser's voice processing off.
  assert.deepEqual(await page.evaluate(() => window.constraints.audio), {
    echoCancellation: false,
    noiseSuppression: false,
    autoGainControl: false,
    channelCount: 1,
  });
  assert.deepEqual(errors, []);
});

test("a closed signalling socket while recording keeps the microphone and rejoins by itself", async () => {
  const a = await speaker("first@example.invalid", "en");
  const b = await speaker("second@example.invalid", "es");
  const { session } = await pair(env, { a: a.code, b: b.code, ...pharmacy, allowUnchecked: true });
  const url = await serve();
  await using browser = await chromium.launch({
    channel: "chromium",
    args: ["--use-fake-device-for-media-stream"],
  });
  const { page, errors } = await enterWithMicrophone(browser, url, session, a);
  const line = (pattern) => page.locator(".recorder").getByText(pattern).first();
  let sockets = 0;
  await page.routeWebSocket("**/signal", (ws) => (sockets++ === 0 ? ws.close() : ws.connectToServer()));
  await page.locator("#check").click();
  await answer(page, "laptop", "quiet");
  await page.locator("#join").click();
  await line(/Recording your microphone\./).waitFor({ state: "visible" });
  await page.locator('[data-status="reconnecting"]').waitFor({ state: "visible" });
  assert.equal(await page.evaluate(() => window.mic.readyState), "live");
  // Nothing is lost by leaving while the recording is not in storage.
  assert.equal(
    await page.evaluate(() => dispatchEvent(new Event("beforeunload", { cancelable: true }))),
    false,
  );
  assert.equal(await page.locator("#finish").isVisible(), true);
  await page.locator('[data-status="waiting"]').waitFor({ state: "visible", timeout: 15_000 });
  assert.ok(sockets >= 2, "the room was joined again");
  assert.equal(await page.evaluate(() => window.mic.readyState), "live");
  assert.deepEqual(errors, []);
});

test("a participant reports a problem from the room page without leaving it", async () => {
  const a = await speaker("first@example.invalid", "en");
  const b = await speaker("second@example.invalid", "es");
  const { session } = await pair(env, { a: a.code, b: b.code, ...pharmacy, allowUnchecked: true });
  const url = await serve();
  await using browser = await chromium.launch({
    channel: "chromium",
    args: ["--use-fake-device-for-media-stream"],
  });
  const { page, errors } = await enterWithMicrophone(browser, url, session, a);
  const sent = [];
  await page.route("**/report", (route) => {
    sent.push(route.request().postData());
    return route.fulfill({ status: sent.length === 1 ? 200 : 503 });
  });
  await page.locator("#check").click();
  await page.locator("#join").waitFor();
  const before = page.url();
  await page.locator("#report-form textarea").fill("The microphone check never passed.");
  await page.getByRole("button", { name: "Send report" }).click();
  await page.locator('[data-report="sent"]').waitFor({ state: "visible" });
  assert.equal(page.url(), before, "the page was not left");
  const fields = new URLSearchParams(sent[0]);
  assert.equal(fields.get("session"), session);
  assert.equal(fields.get("text"), "The microphone check never passed.");
  assert.match(fields.get("status"), /^recording: idle; connection: connecting$/);
  // A report that does not leave says so. The text stays for another try.
  await page.getByRole("button", { name: "Send report" }).click();
  await page.locator('[data-report="failed"]').waitFor({ state: "visible" });
  assert.equal(
    await page.locator("#report-form textarea").inputValue(),
    "The microphone check never passed.",
  );
  assert.deepEqual(errors, []);
});

test(
  "two browsers check their microphones and hear each other in a room",
  { timeout: 120_000 },
  async () => {
    const a = await speaker("first@example.invalid", "en");
    const b = await speaker("second@example.invalid", "es");
    const { session } = await pair(env, {
      a: a.code,
      b: b.code,
      ...pharmacy,
      allowUnchecked: true,
    });
    const room = await stored(session);
    const detail = (half, key) => half.details.find((d) => d.key === key).text;
    const onlyA = [detail(room.half_a, "prescription_number")];
    const onlyB = ["ready_time", "pharmacy_phone"].map((key) => detail(room.half_b, key));
    const shared = detail(room.half_a, "customer_name");
    const url = await serve();

    await using browser = await chromium.launch({
      channel: "chromium",
      args: ["--use-fake-device-for-media-stream"],
    });
    const step = (page) =>
      page
        .locator("#room [data-step]")
        .evaluateAll((els) => els.filter((e) => !e.hidden).map((e) => e.dataset.step));
    const visible = (page, key) =>
      page.locator(`#room [data-status="${key}"]`).waitFor({ state: "visible" });

    const first = await enter(browser, url, session, a, true);
    const second = await enter(browser, url, session, b, false);
    assert.equal(await first.title(), "Your recording room · Parley");
    assert.deepEqual(await step(first), ["idle"]);

    // The browser that refuses the microphone learns how to retry, and cannot start yet.
    await second.getByRole("button", { name: "Comprobar mi micrófono" }).click();
    const retry = second.getByRole("button", { name: "Reintentar" });
    await retry.waitFor();
    assert.deepEqual(await step(second), ["denied"]);
    assert.match(
      await second.locator("#room [data-step='denied']").innerText(),
      /permitirlo, abre los ajustes/,
    );
    assert.equal(await second.locator("#join").isVisible(), false);

    await first.getByRole("button", { name: "Check my microphone" }).click();
    assert.match(
      await first.locator("#conditions").innerText(),
      /What are you recording on\?[\s\S]*How noisy is the place you are recording in\?/,
    );
    await answer(first, "laptop", "quiet");
    await first.getByRole("button", { name: "Join the call" }).click();
    await visible(first, "waiting");
    await second.context().grantPermissions(["microphone"], { origin: url });
    await retry.click();
    assert.match(
      await second.locator("#conditions").innerText(),
      /¿Con qué estás grabando\?[\s\S]*¿Cuánto ruido hay en el lugar donde grabas\?/,
    );
    await answer(second, "phone", "loud");
    await second.getByRole("button", { name: "Entrar en la llamada" }).click();
    for (const page of [first, second]) await visible(page, "connected");

    for (const [page, own, other, role] of [
      [first, onlyA, onlyB, "A"],
      [second, onlyB, onlyA, "B"],
    ]) {
      const text = await page.locator("body").innerText();
      assert.ok(text.includes(shared));
      for (const value of own) assert.ok(text.includes(value));
      for (const value of other) assert.ok(!text.includes(value));
      assert.equal(await page.locator("#room").getAttribute("data-role"), role);
      assert.equal(await page.locator("#room").getAttribute("data-session"), session);
      // The partner's audio is playing: a loud input on one side reaches the other.
      assert.ok((await energy(page)) > 0.1);
    }
    await first.close();
    await visible(second, "left");
  },
);

// The loudest sample of the remote stream while it plays, over about two seconds.
function energy(page) {
  return page.evaluate(async () => {
    const audio = new AudioContext();
    const analyser = audio.createAnalyser();
    analyser.fftSize = 2048;
    audio.createMediaStreamSource(document.getElementById("peer").srcObject).connect(analyser);
    const samples = new Float32Array(analyser.fftSize);
    let peak = 0;
    for (let i = 0; i < 40; i++) {
      await new Promise((resolve) => setTimeout(resolve, 50));
      analyser.getFloatTimeDomainData(samples);
      for (const sample of samples) peak = Math.max(peak, Math.abs(sample));
    }
    await audio.close();
    return peak;
  });
}

test("the account page leads an eligible contributor to their room", async () => {
  const a = await speaker("first@example.invalid", "en");
  const b = await speaker("second@example.invalid", "es");
  const outsider = await speaker("third@example.invalid", "en");
  const { session } = await pair(env, { a: a.code, b: b.code, ...pharmacy, allowUnchecked: true });
  const account = async (cookie) =>
    (await contributor.fetch(request("/account", cookie), env)).text();
  for (const who of [a, b]) {
    const html = await account(who.cookie);
    assert.ok(html.includes(`<a href="/room/${session}">`), "the room is one link away");
    assert.ok(html.includes(`Session ${session}`));
  }
  assert.ok(!(await account(outsider.cookie)).includes("/room/"));
  const signedOut = await contributor.fetch(request("/account", ""), env);
  assert.equal(signedOut.status, 200);
  assert.ok(!(await signedOut.text()).includes("/room/"));
  // Recording is unavailable while sign-up is paused, so the room is not offered.
  env.CONTRIBUTOR_SIGNUP = "false";
  assert.ok(!(await account(a.cookie)).includes("/room/"));
  assert.equal(
    (await contributor.fetch(request(`/room/${session}`, a.cookie), env)).status,
    403,
  );
});

test(
  "two browsers record a call through an outage and store exactly one original each",
  { timeout: 180_000 },
  async (t) => {
    const a = await speaker("first@example.invalid", "en");
    const b = await speaker("second@example.invalid", "es");
    const { session } = await pair(env, {
      a: a.code,
      b: b.code,
      ...pharmacy,
      allowUnchecked: true,
    });
    const url = await serve();
    await using browser = await chromium.launch({
      channel: "chromium",
      args: ["--use-fake-device-for-media-stream"],
    });
    const [first, second] = await Promise.all(
      [a, b].map((who) => enter(browser, url, session, who, true)),
    );
    const pages = [first, second];
    const line = (page, pattern, timeout = 20_000) =>
      page
        .locator(".recorder")
        .getByText(pattern)
        .first()
        .waitFor({ state: "visible", timeout });
    const visible = (page, key, timeout = 20_000) =>
      page.locator(`#room [data-status="${key}"]`).waitFor({ state: "visible", timeout });
    const errors = [];
    for (const page of pages) page.on("pageerror", (error) => errors.push(error.message));

    for (const [page, check, join, said] of [
      [first, "Check my microphone", "Join the call", ["laptop", "quiet"]],
      [second, "Comprobar mi micrófono", "Entrar en la llamada", ["phone", "moderate"]],
    ]) {
      await page.getByRole("button", { name: check }).click();
      await answer(page, ...said);
      await page.getByRole("button", { name: join }).click();
    }
    for (const page of pages) {
      await visible(page, "connected");
      await line(page, /^Recording your microphone\.|^Grabando tu micrófono\./);
      await line(page, /^Connected to your partner\.|^Conectado con tu pareja\./);
    }
    const recorded = Date.now();

    // One device loses the network while its page stays open. Its recording goes on.
    const outageAt = Date.now();
    await first.context().setOffline(true);
    await line(first, /^Connection lost\./);
    await visible(first, "reconnecting");
    assert.equal(
      await first.locator('[data-state="recording"]').isVisible(),
      true,
      "still recording",
    );
    await new Promise((done) => setTimeout(done, 5000));
    await first.context().setOffline(false);
    for (const page of pages) {
      await visible(page, "connected", 30_000);
      await line(page, /^Connected to your partner\.|^Conectado con tu pareja\./, 30_000);
    }
    const returned = Date.now();
    await new Promise((done) => setTimeout(done, 2000));

    // The first speaker's upload is cut twice on the way. The page sends it again by itself.
    let parts = 0;
    const cut = Promise.withResolvers();
    first.on("requestfailed", (request) => {
      if (request.url().includes("/track/")) cut.resolve();
    });
    await first.route("**/track/*/part*", (route) => (parts++ < 2 ? route.abort() : route.continue()));
    // A tab in the background may not redraw, so each page comes forward to be watched.
    await first.bringToFront();
    const finished = Date.now();
    await first.getByRole("button", { name: "Finish and send your recording" }).click();
    await cut.promise;
    await line(first, /^The upload was interrupted\./);
    await second.bringToFront();
    await second.getByRole("button", { name: "Terminar y enviar mi grabación" }).click();
    for (const page of pages)
      await line(page, /You can close this page\.|Ya puedes cerrar esta página\./, 60_000);
    assert.equal(parts, 3);
    for (const page of pages) {
      assert.equal(await page.locator("#finish").isVisible(), false);
      // Stored: the page no longer holds the audio, so leaving is not warned against.
      assert.equal(
        await page.evaluate(() =>
          dispatchEvent(new Event("beforeunload", { cancelable: true })),
        ),
        true,
      );
    }
    assert.deepEqual(errors, []);

    // The dev server's databases and bucket, read back through the proxy.
    await worker.dispose();
    worker = null;
    platform = await getPlatformProxy({
      configPath: "wrangler.contributors.jsonc",
      persist: { path: join(state, "v3") },
    });
    env = { ...platform.env };
    const { results: tracks } = await env.DATASET.prepare(
      "SELECT id, speaker, language, duration, offset, object_key, completed_at, device_class, room_noise FROM tracks WHERE session=? ORDER BY id",
    )
      .bind(session)
      .all();
    assert.deepEqual(
      tracks.map((row) => [row.id, row.speaker, row.language]),
      [["T0001", a.code, "en"], ["T0002", b.code, "es"]],
    );
    assert.deepEqual(
      tracks.map((row) => [row.device_class, row.room_noise]),
      [["laptop", "quiet"], ["phone", "moderate"]],
    );
    const zero = Number(await first.locator("#room").getAttribute("data-zero"));
    for (const row of tracks) {
      assert.ok(row.completed_at !== null, "the upload finished");
      const stored = (
        await env.AUDIO.list({ prefix: `tracks/${row.speaker}/${session}/` })
      ).objects.map((object) => object.key);
      assert.deepEqual(stored, [row.object_key], "exactly one original");
      const bytes = new Uint8Array(await (await env.AUDIO.get(row.object_key)).arrayBuffer());
      const header = new DataView(bytes.buffer);
      const [rate, data] = [header.getUint32(24, true), header.getUint32(40, true)];
      assert.equal(header.getUint16(22, true), 1, "mono");
      const seconds = data / 2 / rate;
      assert.ok(Math.abs(row.duration - seconds) < 0.01, `${row.duration} s`);
      // Recording began before `recorded` and ended after `finished`, outage included.
      assert.ok(seconds >= (finished - recorded) / 1000 - 0.5, `${seconds} s spans the outage`);
      // Where a moment in the call falls in this track, on the session clock.
      const at = (moment) => (moment - zero) / 1000 - row.offset;
      const samples = new Int16Array(bytes.buffer, 44);
      const loudness = (from, to) => {
        let sum = 0;
        let count = 0;
        for (let i = Math.max(0, Math.floor(from * rate)); i < Math.min(samples.length, to * rate); i++) {
          sum += samples[i] ** 2;
          count++;
        }
        return count ? Math.sqrt(sum / count) : 0;
      };
      const overall = loudness(0, seconds);
      const during = loudness(at(outageAt) + 0.5, at(returned) - 0.5);
      t.diagnostic(
        `${row.id}: ${seconds.toFixed(2)} s at ${rate} Hz, offset ${row.offset} s, ` +
          `mean level ${overall.toFixed(1)} over all and ${during.toFixed(1)} during the outage`,
      );
      assert.ok(overall > 0, "the microphone was recorded");
      assert.ok(during > 0.5 * overall, "the outage is covered by recorded audio");
    }
    // Both tracks together hand off to ingest.
    const out = join(await mkdtemp(join(tmpdir(), "parley-room-handoff-")), session);
    t.after(() => rm(out, { recursive: true, force: true }));
    const handed = await handoff(env, session, out);
    assert.deepEqual(handed.files, ["T0001.wav", "T0002.wav"]);
    assert.deepEqual(
      JSON.parse(await readFile(join(out, "upload.json"), "utf8")).tracks.map((track) => track.speaker),
      [a.code, b.code],
    );
  },
);
