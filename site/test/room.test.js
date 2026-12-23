import assert from "node:assert/strict";
import { createHash, randomBytes } from "node:crypto";
import { mkdtemp, rm } from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { afterEach, beforeEach, test } from "node:test";
import { chromium } from "playwright";
import { getPlatformProxy, unstable_startWorker } from "wrangler";
import contributor, { authorizeRecording } from "../contributor.js";
import exporter from "../export.js";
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
    "SELECT s.speaker_a, s.speaker_b, r.card, r.card_version, r.card_fill, r.half_a, r.half_b FROM sessions s JOIN rooms r ON r.session=s.id WHERE s.id=?",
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
  assert.match(await script.text(), /getUserMedia/);

  for (const [who, role, language, title, own, other] of [
    [a, "A", "en", "Your recording room", privateA, privateB],
    [b, "B", "es", "Tu sala de grabación", privateB, [privateA]],
  ]) {
    assert.equal(await authorizeRecording(request("/", who.cookie), env), who.code);
    const html = await (await page(who.cookie)).text();
    assert.ok(html.includes(`<section id="room" data-session="${session}" data-role="${role}">`));
    assert.ok(html.includes(`<h1>${title}</h1>`));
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

test("failed joins and a closed signalling socket release the microphone", async () => {
  const a = await speaker("first@example.invalid", "en");
  const b = await speaker("second@example.invalid", "es");
  const { session } = await pair(env, { a: a.code, b: b.code, ...pharmacy, allowUnchecked: true });
  const url = await serve();
  await using browser = await chromium.launch({
    channel: "chromium",
    args: ["--use-fake-device-for-media-stream"],
  });

  for (const failure of ["http", "network", "socket"]) {
    const page = await enter(browser, url, session, a, true);
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.evaluate(() => {
      const devices = navigator.mediaDevices;
      const capture = devices.getUserMedia.bind(devices);
      devices.getUserMedia = async (constraints) => {
        const stream = await capture(constraints);
        window.mic = stream.getAudioTracks()[0];
        return stream;
      };
    });
    if (failure === "http") await page.route("**/card", (r) => r.fulfill({ status: 503 }));
    if (failure === "network") await page.route("**/card", (r) => r.abort());
    if (failure === "socket") await page.routeWebSocket("**/signal", (ws) => ws.close());

    await page.locator("#check").click();
    await page.locator("#join").waitFor();
    assert.equal(await page.evaluate(() => window.mic.readyState), "live", failure);
    await page.locator("#join").click();
    const closed = page.locator('[data-status="closed"]');
    await closed.waitFor();
    assert.match(await closed.innerText(), /Reload this page/);
    assert.equal(await page.evaluate(() => window.mic.readyState), "ended", failure);
    assert.deepEqual(errors, [], failure);
    await page.context().close();
  }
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
    await first.getByRole("button", { name: "Join the call" }).click();
    await visible(first, "waiting");
    await second.context().grantPermissions(["microphone"], { origin: url });
    await retry.click();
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
