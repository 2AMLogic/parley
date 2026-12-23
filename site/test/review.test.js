import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdtemp, mkdir, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, test } from "node:test";
import { chromium } from "playwright";
import { getPlatformProxy } from "wrangler";
import contributor from "../contributor.js";
import { importSession } from "../import.js";
import { withdraw } from "../withdrawal.js";
import { activeTime, idleSeconds } from "../review-assets/review/active-time.js";
import { migrate } from "./migrations.js";

const origin = "https://parley.example";
const session = "/review/SE0001";
const segment = session + "/SG0001";
const key = "tracks/S0001/SE0001/T0001/normalised.flac";
let platform, env, store, path, reviewer, other, speaker, flac;

async function login(email) {
  const token = createHash("sha256").update(email).digest("hex");
  await env.IDENTITY.prepare("INSERT INTO logins(session_hash,email,expires_at) VALUES (?,?,unixepoch()+3600)")
    .bind(createHash("sha256").update(token).digest("hex"), email)
    .run();
  return "__Host-parley=" + token;
}

function request(path, cookie = reviewer, fields) {
  return contributor.fetch(
    new Request(origin + path, {
      method: fields ? "POST" : "GET",
      headers: { origin, cookie },
      body: fields && new URLSearchParams(fields),
    }),
    env,
  );
}

function fields(version, transcript, translation, action = "save") {
  return { version, transcript, translation, action, key: crypto.randomUUID() };
}

async function fixture(id = "SE0001") {
  const tracks = [
    { id: "T0001", speaker: "S0001", language: "en" },
    { id: "T0002", speaker: "S0002", language: "es" },
  ];
  for (const t of tracks) {
    const dir = `audio/${id}/${t.id}`;
    Object.assign(t, {
      audio: dir + "/normalised.flac",
      sample_rate: 16000,
      channels: 1,
      codec: "flac",
      duration: 4,
    });
    await mkdir(join(store, dir), { recursive: true });
    await writeFile(join(store, t.audio), flac);
  }
  const segments = tracks.map((t, index) => ({
    id: "SG000" + (index + 1),
    track: t.id,
    speaker: t.speaker,
    language: t.language,
    start: 0.25,
    end: 3.75,
  }));
  segments.push({ ...segments[0], id: "SG0003", start: 3.8, end: 4 });
  const path = join(store, "ingest", id + ".json");
  await writeFile(path, JSON.stringify({ ingest_version: 1, session: id, tracks, segments }));
  return path;
}

beforeEach(async () => {
  platform = await getPlatformProxy({ configPath: "wrangler.contributors.jsonc", persist: false });
  env = { ...platform.env, SITE_ORIGIN: origin };
  await migrate(env);
  for (const code of ["S0001", "S0002", "S0003"]) {
    await env.DATASET.prepare(
      "INSERT INTO speakers(code,first_language,region,age_band) VALUES (?,'en','Test','25-34')",
    )
      .bind(code)
      .run();
  }
  for (const email of ["first@example.invalid", "second@example.invalid"]) {
    await env.IDENTITY.prepare("INSERT INTO reviewers(email) VALUES (?)").bind(email).run();
  }
  reviewer = await login("first@example.invalid");
  other = await login("second@example.invalid");
  await env.IDENTITY.prepare(
    "INSERT INTO accounts(id,email) VALUES ('synthetic','speaker@example.invalid')",
  ).run();
  speaker = await login("speaker@example.invalid");
  store = await mkdtemp(join(tmpdir(), "parley-review-"));
  await mkdir(join(store, "ingest"));
  // Generate four seconds of synthetic samples. No recording is checked in.
  const pcm = Buffer.alloc(4 * 16000 * 2);
  for (let i = 0; i < pcm.length / 2; i++) pcm.writeInt16LE(Math.round(8000 * Math.sin(i / 11)), i * 2);
  const generated = join(store, "tone.flac");
  execFileSync(
    "flac",
    [
      "--silent",
      "--output-name=" + generated,
      "--force-raw-format",
      "--endian=little",
      "--sign=signed",
      "--channels=1",
      "--bps=16",
      "--sample-rate=16000",
      "--input-size=" + pcm.length,
      "-",
    ],
    { input: pcm },
  );
  flac = await readFile(generated);
  path = await fixture();
});

afterEach(async () => {
  await platform?.dispose();
  if (store) await rm(store, { recursive: true, force: true });
});

test("both participants fence import, tasks, streamed FLAC and saves; IDs are scoped to the session", async () => {
  await env.DATASET.prepare("INSERT INTO sessions VALUES ('SE0001','S0002','S0001')").run();
  await importSession(env, path);
  await importSession(env, await fixture("SE0002"));
  assert.equal((await (await request(session + "/T0001.flac")).arrayBuffer()).byteLength, flac.length);
  assert.equal(await env.DATASET.prepare("SELECT count(*) FROM review_tasks").first("count(*)"), 6);
  for (const cookie of ["", speaker, other]) {
    if (cookie === other)
      await env.IDENTITY.prepare("UPDATE reviewers SET active=0 WHERE reviewer_number=2").run();
    for (const url of ["/review", session, segment, session + "/T0001.flac"]) {
      assert.equal((await request(url, cookie)).status, 403);
    }
    assert.equal((await request(segment, cookie, fields(0, "placeholder", ""))).status, 403);
  }
  await withdraw(env, "S0001");
  assert.equal(await env.AUDIO.head(key), null);
  assert.doesNotMatch(await (await request("/review")).text(), /SE0001/);
  for (const url of [session, segment, session + "/T0002.flac"])
    assert.equal((await request(url)).status, 404);
  assert.equal((await request(segment, reviewer, fields(0, "placeholder", ""))).status, 404);
  await assert.rejects(importSession(env, path), /withdrawn/);
});

test("import rejects unknown or mismatched speakers and cleans up a withdrawal during an upload", async () => {
  await env.DATASET.prepare("DELETE FROM speakers WHERE code='S0002'").run();
  await assert.rejects(importSession(env, path), /Unknown/);
  await env.DATASET.prepare(
    "INSERT INTO speakers(code,first_language,region,age_band) VALUES ('S0002','es','Test','25-34')",
  ).run();
  await env.DATASET.prepare("INSERT INTO sessions VALUES ('SE0001','S0001','S0003')").run();
  await assert.rejects(importSession(env, path), /mismatched/);
  assert.equal(await env.AUDIO.head(key), null);
  await env.DATASET.prepare("DELETE FROM sessions").run();
  const audio = env.AUDIO;
  env.AUDIO = {
    delete: (keys) => audio.delete(keys),
    async put(...args) {
      await withdraw({ ...env, AUDIO: audio }, "S0002");
      await audio.put(...args);
    },
  };
  await assert.rejects(importSession(env, path), /withdrew/);
  assert.equal(await audio.head(key), null);
  assert.equal((await request(session)).status, 404);
  // Recover a matching writer that stopped after its R2 put and before its final check.
  await audio.put(key, flac);
  await assert.rejects(importSession(env, path), /withdrawn/);
  assert.equal(await audio.head(key), null);
});

test("a matching import retry removes late audio after another writer published the session", async () => {
  await importSession(env, path);
  assert.equal((await withdraw(env, "S0001")).status, 200);
  // Seed the storage state left by an interrupted upload to the already published session.
  await env.AUDIO.put(key, flac);
  await assert.rejects(importSession(env, path), /withdrawn/);
  assert.equal(await env.AUDIO.head(key), null);
  assert.ok(await env.AUDIO.head("tracks/S0002/SE0001/T0002/normalised.flac"));
});

test("a failed late deletion stays queued until a fresh withdrawal pass drains the speaker prefix", async () => {
  await importSession(env, path);
  assert.equal((await withdraw(env, "S0001")).status, 200);
  const audio = env.AUDIO;
  const failedDelete = {
    async delete() {
      throw Error("temporary storage failure");
    },
  };
  const olderPass = {
    async list(options) {
      const page = await audio.list(options);
      assert.equal(page.objects.length, 0);
      await audio.put(key, flac);
      await assert.rejects(importSession({ ...env, AUDIO: failedDelete }, path), /temporary storage failure/);
      return page;
    },
  };
  assert.equal((await withdraw({ ...env, AUDIO: olderPass }, "S0001")).status, 202);
  const completion = () =>
    env.DATASET.prepare("SELECT completed_at FROM withdrawals WHERE code='S0001'").first("completed_at");
  assert.equal(await completion(), null);
  assert.ok(await audio.head(key));
  await contributor.scheduled({}, env);
  assert.equal(await audio.head(key), null);
  assert.ok(await completion());
  assert.ok(await audio.head("tracks/S0002/SE0001/T0002/normalised.flac"));
});

// The machine-draft writer is allowed to seed only version one.
function draft(id = "SG0001") {
  const text = (value) =>
    JSON.stringify({
      text: value,
      provenance: ["model:parley-test@0.1.0"],
      review: { status: "unreviewed" },
    });
  return env.DATASET.prepare(
    `INSERT INTO review_versions(session,segment,version,transcript,translation)
    VALUES ('SE0001',?,1,?,?) ON CONFLICT DO NOTHING`,
  )
    .bind(id, text("placeholder source"), text("placeholder target"))
    .run();
}

test("review keeps immutable versions, completion, idempotency and field-level provenance", async () => {
  await importSession(env, path);
  await draft();
  const accepted = fields(1, "placeholder source", "placeholder target", "done");
  const retry = await Promise.all([
    request(segment, reviewer, accepted),
    request(segment, reviewer, accepted),
  ]);
  const receipts = await Promise.all(retry.map((r) => r.json()));
  assert.deepEqual(receipts[0], receipts[1]);
  assert.equal(receipts[0].version, 2);
  assert.ok(Math.abs(Date.now() / 1000 - receipts[0].completed_at) < 60);
  const current = async () => (await request(segment)).json();
  let saved = await current();
  assert.deepEqual(saved.transcript.review, { status: "reviewed", by: "R0001" });
  assert.deepEqual(saved.transcript.provenance, ["model:parley-test@0.1.0"]);
  assert.equal((await request(segment, other, fields(1, "stale", ""))).status, 409);
  const edit = async (base, code, source, target, action) => {
    assert.equal((await request(segment, code, fields(base, source, target, action))).status, 200);
  };
  await edit(2, reviewer, "first edit", "placeholder target");
  saved = await current();
  assert.equal(saved.translation_stale, 1);
  assert.equal(saved.completed_at, null);
  assert.deepEqual(saved.transcript.review, { status: "unreviewed" });
  await edit(3, other, "second edit", "revised target");
  await edit(4, reviewer, "third edit", "revised target");
  await edit(5, reviewer, "third edit", "revised target", "done");
  await draft();
  await importSession(env, path);
  saved = await current();
  assert.equal(saved.version, 6);
  assert.equal(saved.translation_stale, 0);
  assert.deepEqual(saved.transcript.provenance, ["model:parley-test@0.1.0", "human:R0002", "human:R0001"]);
  assert.deepEqual(saved.translation.review, { status: "unreviewed" });
  const history = (await env.DATASET.prepare("SELECT * FROM review_versions ORDER BY version").all()).results;
  assert.equal(history.length, 6);
  assert.equal(JSON.parse(history[2].transcript).text, "first edit");
  assert.deepEqual(
    history.slice(1).map((r) => r.reviewer),
    ["R0001", "R0001", "R0002", "R0001", "R0001"],
  );
  assert.ok(history.every((r) => Math.abs(Date.now() / 1000 - r.saved_at) < 60));
  assert.ok(!JSON.stringify(history).includes("@example.invalid"));
  const badOrigin = new Request(origin + segment, {
    method: "POST",
    body: new URLSearchParams(accepted),
    headers: { cookie: reviewer, origin: "https://other.example" },
  });
  assert.equal((await contributor.fetch(badOrigin, env)).status, 403);
  const badType = new Request(origin + segment, {
    method: "POST",
    body: "{}",
    headers: { origin, cookie: reviewer },
  });
  assert.equal((await contributor.fetch(badType, env)).status, 415);
  const changed = JSON.parse(await readFile(path));
  changed.segments[0].end = 3;
  await writeFile(path, JSON.stringify(changed));
  await assert.rejects(importSession(env, path), /Different audio or segments/);
});

test("an interrupted import stays hidden and concurrent first saves cannot replace each other", async () => {
  const audio = env.AUDIO;
  env.AUDIO = {
    async put(name, ...args) {
      if (name.includes("T0002")) throw Error("interrupted upload");
      return audio.put(name, ...args);
    },
  };
  await assert.rejects(importSession(env, path), /interrupted upload/);
  assert.equal((await request(session)).status, 404);
  assert.equal((await request(session + "/T0001.flac")).status, 404);
  env.AUDIO = audio;
  await importSession(env, path);
  const results = await Promise.all(
    [reviewer, other].map((cookie, i) => request(segment, cookie, fields(0, "placeholder " + i, ""))),
  );
  assert.deepEqual(results.map((r) => r.status).sort(), [200, 409]);
  assert.equal((await draft()).meta.changes, 0);
  assert.equal((await (await request(segment)).json()).version, 1);
});

test("a reviewer completes a bilingual session in Chromium using the segment waveform and shortcuts", async () => {
  await importSession(env, path);
  await using browser = await chromium.launch();
  const page = await browser.newPage();
  const reads = [];
  await page.route(origin + "/**", async (route) => {
    const input = route.request();
    const url = new URL(input.url());
    const body = input.postData();
    const response = await request(url.pathname, reviewer, body ? new URLSearchParams(body) : undefined);
    if (url.pathname.endsWith(".flac")) reads.push(url.pathname);
    await route.fulfill({
      status: response.status,
      headers: Object.fromEntries(response.headers),
      body: Buffer.from(await response.arrayBuffer()),
    });
  });
  // Observe the real Web Audio start calls while still decoding and playing the generated FLAC.
  await page.addInitScript(() => {
    window.plays = [];
    const start = AudioBufferSourceNode.prototype.start;
    AudioBufferSourceNode.prototype.start = function (when, offset, duration) {
      window.plays.push({ offset, duration, rate: this.buffer.sampleRate, time: this.context.currentTime });
      window.playContext = this.context;
      return start.call(this, when, offset, duration);
    };
  });
  await page.goto(origin + "/review");
  await page.getByRole("link", { name: "SE0001" }).click();
  await page.waitForFunction(
    () => location.hash === "#SG0001" || !document.querySelector("#segments").disabled,
  );
  assert.equal(new URL(page.url()).hash, "#SG0001", await page.locator("#notice").innerText());
  const source = page.locator("#transcript");
  const target = page.locator("#translation");
  await source.focus();
  await source.press("Alt+p");
  await page.waitForFunction(
    () => window.plays.length && window.playContext.currentTime - window.plays[0].time > 0.12,
  );
  await source.press("Alt+r");
  await page.waitForFunction(() => window.plays.length === 2);
  const [play, replay] = await page.evaluate(() => window.plays);
  assert.equal(play.rate, 16000);
  assert.equal(play.offset, 0.25);
  assert.equal(play.duration, 3.5);
  assert.equal(replay.offset, play.offset);
  assert.ok(replay.duration > 0 && replay.duration <= 2);
  await page.waitForFunction(
    () => window.playContext.currentTime > window.plays[1].time + window.plays[1].duration + 0.1,
  );
  await source.press("Alt+p");
  await page.waitForFunction(
    () =>
      window.plays.length === 3 &&
      window.playContext.currentTime > window.plays[2].time + window.plays[2].duration + 0.1,
  );
  await source.press("Alt+r");
  await page.waitForFunction(() => window.plays.length === 4);
  const tail = await page.evaluate(() => window.plays[3]);
  assert.equal(tail.offset, 1.75);
  assert.equal(tail.duration, 2);
  assert.equal(await source.inputValue(), "");
  assert.equal(await source.getAttribute("lang"), "en");
  assert.equal(await target.getAttribute("lang"), "es");
  await source.fill("placeholder one");
  await target.fill("placeholder two");
  // A second tab has saved in the meantime. Keep both typed fields for reconciliation.
  assert.equal((await request(segment, other, fields(0, "concurrent edit", ""))).status, 200);
  await page.getByRole("button", { name: "Mark done" }).click();
  await page
    .locator("#comparison")
    .getByText(/concurrent edit/)
    .waitFor();
  assert.equal(await source.inputValue(), "placeholder one");
  assert.equal(await target.inputValue(), "placeholder two");
  await page.getByRole("button", { name: "Use this version as my editing base" }).click();
  await page.getByRole("button", { name: "Mark done" }).click();
  await page.getByRole("status").getByText("Saved version 2.").waitFor();
  await target.press("Alt+n");
  await page.waitForFunction(() => location.hash === "#SG0002");
  assert.equal(await source.getAttribute("lang"), "es");
  assert.equal(await target.getAttribute("lang"), "en");
  await source.fill("placeholder three");
  await target.fill("placeholder four");
  await page.getByRole("button", { name: "Mark done" }).click();
  await page.getByRole("status").getByText("Saved version 1.").waitFor();
  await source.press("Alt+n");
  await page.waitForFunction(() => location.hash === "#SG0003");
  await page.getByRole("button", { name: "No usable speech" }).click();
  await page.getByRole("status").getByText("Saved version 1.").waitFor();
  const silent = await (await request(session + "/SG0003")).json();
  assert.equal(silent.transcript, null);
  assert.equal(silent.translation, null);
  assert.equal(silent.no_speech, 1);
  assert.ok(silent.completed_at);
  assert.deepEqual(reads, [session + "/T0001.flac", session + "/T0002.flac"]);
  await page.getByRole("link", { name: "All sessions" }).click();
  await page.getByText(/3 of 3 done/).waitFor();
});

test("the editor opens a test segment with both texts empty although a draft is stored", async () => {
  await env.DATASET.prepare("INSERT INTO sessions VALUES ('SE0001','S0001','S0002')").run();
  await importSession(env, path);
  await env.DATASET.prepare("UPDATE speakers SET split='test' WHERE code='S0001'").run();
  await draft();
  await draft("SG0002");
  await using browser = await chromium.launch();
  const page = await browser.newPage();
  await page.route(origin + "/**", async (route) => {
    const input = route.request();
    const body = input.postData();
    const response = await request(
      new URL(input.url()).pathname,
      reviewer,
      body ? new URLSearchParams(body) : undefined,
    );
    await route.fulfill({
      status: response.status,
      headers: Object.fromEntries(response.headers),
      body: Buffer.from(await response.arrayBuffer()),
    });
  });
  const opened = (id) =>
    page.waitForFunction(
      (segment) => location.hash === "#" + segment && !document.querySelector("#editor").disabled,
      id,
    );
  await page.goto(origin + session + "#SG0001");
  await opened("SG0001");
  assert.equal(await page.locator("#transcript").inputValue(), "");
  assert.equal(await page.locator("#translation").inputValue(), "");
  assert.match(await page.locator("#state").innerText(), /Test segment: no draft is shown\./);
  await page.locator("#transcript").fill("placeholder one");
  await page.locator("#translation").fill("placeholder uno");
  await page.getByRole("button", { name: "Mark done" }).click();
  await page.getByRole("status").getByText("Saved version 2.").waitFor();
  const saved = await (await request(segment)).json();
  assert.deepEqual(saved.transcript.provenance, ["human:R0001"]);
  assert.deepEqual(saved.translation.provenance, ["human:R0001"]);
  await page.locator("#next").click();
  await opened("SG0002");
  assert.equal(await page.locator("#transcript").inputValue(), "placeholder source");
  assert.doesNotMatch(await page.locator("#state").innerText(), /Test segment/);
});

async function thirdReviewer() {
  await env.IDENTITY.prepare("INSERT INTO reviewers(email) VALUES ('third@example.invalid')").run();
  return login("third@example.invalid");
}

const saveAs = (id, cookie, base, transcript, translation, action, seconds) =>
  request(session + "/" + id, cookie, { ...fields(base, transcript, translation, action), seconds });

test("the second pass selects finished segments by a fixed number and always takes test segments", async () => {
  await importSession(env, path);
  const ids = ["SG0001", "SG0002", "SG0003"];
  for (const id of ids)
    assert.equal(
      (await request(session + "/" + id, reviewer, fields(0, "placeholder " + id, "texto", "done"))).status,
      200,
    );
  // What one reviewer is offered, at one rate.
  const offered = async (cookie, rate) => {
    env.SECOND_PASS_RATE = rate;
    const count = Number(
      (await (await request("/review", cookie)).text()).match(/(\d+) for a second pass/)?.[1] ?? 0,
    );
    const options = [
      ...(await (await request(session, cookie)).text()).matchAll(
        /<option value="(SG\d{4})">([^<]*)<\/option>/g,
      ),
    ];
    const passes = {};
    for (const id of ids) passes[id] = (await (await request(session + "/" + id, cookie)).json()).next_pass;
    return {
      count,
      listed: options.filter(([, , label]) => label.includes("Second pass")).map(([, id]) => id),
      passes,
    };
  };
  const selected = async (rate) =>
    (
      await env.DATASET.prepare(
        "SELECT segment FROM current_review_tasks WHERE test OR sample < ? ORDER BY segment",
      )
        .bind(rate)
        .all()
    ).results.map((r) => r.segment);
  const none = { count: 0, listed: [], passes: { SG0001: 1, SG0002: 1, SG0003: 1 } };
  assert.deepEqual(await offered(other, "0"), none);
  // The segments of a speaker in the test split are always selected.
  await env.DATASET.prepare("UPDATE speakers SET split='test' WHERE code='S0002'").run();
  for (const rate of ["0", "0.5", "1"]) {
    const expected = await selected(Number(rate));
    const { count, listed, passes } = await offered(other, rate);
    assert.deepEqual(listed, expected, rate);
    assert.equal(count, expected.length);
    assert.deepEqual(
      ids.filter((id) => passes[id] === 2),
      expected,
    );
  }
  // The first passes above finished while nothing was selected at rate 0.
  assert.deepEqual(await selected(0), ["SG0002"]);
  assert.deepEqual(await selected(1), ids);
  // A reviewer who did the first pass is never offered the second pass.
  for (const rate of ["0", "0.5", "1"]) assert.deepEqual(await offered(reviewer, rate), none);
  // A rate outside 0 to 1 is refused.
  for (const rate of ["1.5", "-1", "abc", " "]) {
    env.SECOND_PASS_RATE = rate;
    assert.equal((await request("/review")).status, 500, rate);
    assert.equal((await request(segment, reviewer, fields(3, "placeholder", "texto"))).status, 500);
  }
  delete env.SECOND_PASS_RATE;
  assert.equal((await request("/review")).status, 500);
});

test("only a reviewer who saved no first-pass version takes the second pass, which closes the first pass", async () => {
  await importSession(env, path);
  env.SECOND_PASS_RATE = "1";
  const third = await thirdReviewer();
  const task = async (cookie) => await (await request(segment, cookie)).json();
  // Two people share the first pass. The reply to the second save is lost.
  assert.equal((await request(segment, reviewer, fields(0, "shared one", ""))).status, 200);
  const lost = fields(1, "shared one", "shared two", "done");
  assert.equal((await request(segment, other, lost)).status, 200);
  for (const cookie of [reviewer, other]) {
    assert.equal((await task(cookie)).next_pass, 1);
    assert.equal((await task(cookie)).closed, false);
  }
  // Until the second pass starts, its own reviewers can still reopen the first pass.
  assert.equal((await request(segment, reviewer, fields(2, "reopened", "shared two"))).status, 200);
  assert.equal((await task(third)).next_pass, 1);
  assert.equal((await request(segment, other, fields(3, "reopened", "shared two", "done"))).status, 200);
  assert.equal((await task(third)).next_pass, 2);
  assert.equal((await request(segment, third, fields(4, "second pass text", "shared two"))).status, 200);
  // First-pass reviewers can no longer save, but the retry of a lost save gets its receipt.
  for (const cookie of [reviewer, other]) {
    const current = await task(cookie);
    assert.equal(current.next_pass, 1);
    assert.equal(current.closed, true);
    const refused = await request(segment, cookie, fields(5, "late edit", "late edit", "done"));
    assert.equal(refused.status, 409);
    assert.match((await refused.json()).error, /first pass is closed/);
  }
  const retry = await request(segment, other, lost);
  assert.equal(retry.status, 200);
  assert.equal((await retry.json()).version, 2);
  // The second pass stays open to the reviewers who may take it.
  assert.equal(
    (await request(segment, third, fields(5, "second pass text", "shared two", "done"))).status,
    200,
  );
  const history = await env.DATASET.prepare(
    "SELECT reviewer, pass, completed_at FROM review_versions ORDER BY version",
  ).all();
  assert.deepEqual(
    history.results.map((r) => [r.reviewer, r.pass]),
    [
      ["R0001", 1],
      ["R0002", 1],
      ["R0001", 1],
      ["R0002", 1],
      ["R0003", 2],
      ["R0003", 2],
    ],
  );
  assert.doesNotMatch(await (await request(session)).text(), /Second pass/);
  assert.match(await (await request(session, third)).text(), /SG0001 · Done/);
});

test("a finished second pass marks both texts reviewed by its reviewer and keeps the first pass", async () => {
  await importSession(env, path);
  env.SECOND_PASS_RATE = "1";
  const third = await thirdReviewer();
  const current = async (id) => await (await request(session + "/" + id)).json();
  // Unchanged texts: a model draft accepted in the first pass.
  await draft();
  assert.equal(
    (await request(segment, reviewer, fields(1, "placeholder source", "placeholder target", "done"))).status,
    200,
  );
  assert.equal(
    (await request(segment, third, fields(2, "placeholder source", "placeholder target", "done"))).status,
    200,
  );
  let saved = await current("SG0001");
  const reviewed = { status: "reviewed", by: "R0003" };
  assert.deepEqual(saved.transcript, {
    text: "placeholder source",
    provenance: ["model:parley-test@0.1.0"],
    review: reviewed,
  });
  assert.deepEqual(saved.translation, {
    text: "placeholder target",
    provenance: ["model:parley-test@0.1.0"],
    review: reviewed,
  });
  assert.equal(saved.pass, 2);
  assert.ok(saved.second_completed_at);
  // Changed texts: a correction makes the second reviewer the last producer.
  const second = session + "/SG0002";
  assert.equal(
    (await request(second, reviewer, fields(0, "texto primero", "first text", "done"))).status,
    200,
  );
  // A changed source still needs its translation checked before the second pass can finish.
  assert.equal(
    (await request(second, third, fields(1, "texto corregido", "first text", "done"))).status,
    400,
  );
  assert.equal(
    (await request(second, third, fields(1, "texto corregido", "first text", "save"))).status,
    200,
  );
  assert.equal(
    (await request(second, third, fields(2, "texto corregido", "first text", "done"))).status,
    200,
  );
  saved = await current("SG0002");
  assert.deepEqual(saved.transcript, {
    text: "texto corregido",
    provenance: ["human:R0001", "human:R0003"],
    review: reviewed,
  });
  assert.deepEqual(saved.translation, {
    text: "first text",
    provenance: ["human:R0001"],
    review: reviewed,
  });
  // No usable speech: a finished second pass leaves both texts empty, as a first pass does.
  const third_ = session + "/SG0003";
  assert.equal((await request(third_, reviewer, fields(0, "placeholder", "texto", "done"))).status, 200);
  assert.equal((await request(third_, third, fields(1, "", "", "no-speech"))).status, 200);
  saved = await current("SG0003");
  assert.equal(saved.transcript, null);
  assert.equal(saved.translation, null);
  assert.equal(saved.no_speech, 1);
  assert.ok(saved.second_completed_at);
  // The first-pass versions are still stored as they were saved.
  const history = (
    await env.DATASET.prepare(
      "SELECT segment, version, pass, transcript, completed_at FROM review_versions ORDER BY segment, version",
    ).all()
  ).results;
  assert.deepEqual(
    history.map((r) => [r.segment, r.version, r.pass]),
    [
      ["SG0001", 1, 1],
      ["SG0001", 2, 1],
      ["SG0001", 3, 2],
      ["SG0002", 1, 1],
      ["SG0002", 2, 2],
      ["SG0002", 3, 2],
      ["SG0003", 1, 1],
      ["SG0003", 2, 2],
    ],
  );
  assert.deepEqual(JSON.parse(history[3].transcript), {
    text: "texto primero",
    provenance: ["human:R0001"],
    review: { status: "unreviewed" },
  });
  assert.deepEqual(JSON.parse(history[1].transcript).review, { status: "reviewed", by: "R0001" });
  // Only a finished pass has a completion time.
  assert.deepEqual(
    history.map((r) => r.completed_at !== null),
    [false, true, true, true, false, true, true, true],
  );
});

test("a test segment shows no model draft, inherits none and always returns for a second pass", async () => {
  await env.DATASET.prepare("INSERT INTO sessions VALUES ('SE0001','S0001','S0002')").run();
  await importSession(env, path);
  await env.DATASET.prepare("UPDATE speakers SET split='test' WHERE code='S0001'").run();
  await draft();
  await draft("SG0002");
  const task = async (id, cookie = reviewer) => await (await request(session + "/" + id, cookie)).json();
  const transcript = async (id) => (await task(id)).transcript;
  assert.equal((await task("SG0001")).version, 1);
  assert.equal(await transcript("SG0001"), null);
  assert.equal((await task("SG0001")).translation, null);
  assert.equal((await transcript("SG0002")).text, "placeholder source");
  const written = { provenance: ["human:R0001"], review: { status: "unreviewed" } };
  const mine = fields(1, "written from the recording", "texto de la transcripción", "done");
  assert.equal((await request(segment, reviewer, mine)).status, 200);
  let saved = await task("SG0001");
  assert.deepEqual(saved.transcript, { text: "written from the recording", ...written });
  assert.deepEqual(saved.translation, { text: "texto de la transcripción", ...written });
  assert.doesNotMatch(JSON.stringify(saved), /model:/);
  const seeded = await env.DATASET.prepare(
    "SELECT transcript FROM review_versions WHERE segment='SG0001' AND version=1",
  ).first();
  assert.deepEqual(JSON.parse(seeded.transcript).provenance, ["model:parley-test@0.1.0"]);
  env.SECOND_PASS_RATE = "0";
  assert.equal((await task("SG0001")).next_pass, 1);
  assert.equal((await task("SG0001", other)).next_pass, 2);
  assert.equal((await task("SG0002", other)).next_pass, 1);
  const checked = fields(2, "written from the recording", "texto de la transcripción", "done");
  assert.equal((await request(segment, other, checked)).status, 200);
  saved = await task("SG0001");
  const reviewed = { provenance: ["human:R0001"], review: { status: "reviewed", by: "R0002" } };
  assert.deepEqual(saved.transcript, { text: "written from the recording", ...reviewed });
  assert.deepEqual(saved.translation, { text: "texto de la transcripción", ...reviewed });
});

test("work is counted once per segment and pass from the saved versions, and a repeated save adds nothing", async () => {
  await importSession(env, path);
  env.SECOND_PASS_RATE = "1";
  const third = await thirdReviewer();
  const work = async () =>
    (
      await env.DATASET.prepare(
        "SELECT segment, type, reviewer, language, completed_at FROM review_work ORDER BY segment, type",
      ).all()
    ).results.map(({ segment, type, reviewer, language, completed_at }) => [
      segment,
      type,
      reviewer,
      language,
      completed_at,
    ]);
  const time = async () =>
    (
      await env.DATASET.prepare(
        "SELECT reviewer, pass, sum(active_seconds) AS seconds FROM review_versions GROUP BY reviewer, pass ORDER BY reviewer, pass",
      ).all()
    ).results.map((r) => [r.reviewer, r.pass, r.seconds]);
  // One reviewer transcribes and another translates: each is credited with their own part.
  assert.equal((await saveAs("SG0001", reviewer, 0, "first draft", "", "save", 30)).status, 200);
  const done = { ...fields(1, "first draft", "segundo texto", "done"), seconds: 45 };
  // The same save arrives twice.
  const retries = await Promise.all([request(segment, other, done), request(segment, other, done)]);
  assert.deepEqual(
    retries.map((r) => r.status),
    [200, 200],
  );
  assert.deepEqual(await await retries[0].json(), await await retries[1].json());
  const first = await work();
  assert.deepEqual(
    first.map(([segment, type, reviewer, language]) => [segment, type, reviewer, language]),
    [
      ["SG0001", "transcription", "R0001", "en"],
      ["SG0001", "translation", "R0002", "es"],
    ],
  );
  assert.ok(first.every(([, , , , completed_at]) => Math.abs(Date.now() / 1000 - completed_at) < 60));
  assert.deepEqual(await time(), [
    ["R0001", 1, 30],
    ["R0002", 1, 45],
  ]);
  // Reopening and finishing both passes again adds no work.
  assert.equal((await saveAs("SG0001", reviewer, 2, "first draft", "segundo texto", "done", 0)).status, 200);
  assert.equal((await saveAs("SG0001", third, 3, "first draft", "segundo texto", "done", 0)).status, 200);
  assert.equal((await saveAs("SG0001", third, 4, "primer texto", "segundo texto", "save", 0)).status, 200);
  assert.equal((await saveAs("SG0001", third, 5, "primer texto", "segundo texto", "done", 0)).status, 200);
  // A first pass marked as no usable speech counts as such, even if it is later transcribed.
  assert.equal((await saveAs("SG0003", reviewer, 0, "", "", "no-speech", 0)).status, 200);
  assert.equal((await saveAs("SG0003", reviewer, 1, "late text", "texto tardío", "done", 0)).status, 200);
  assert.equal((await saveAs("SG0003", third, 2, "late text", "texto tardío", "done", 0)).status, 200);
  const counted = await work();
  assert.deepEqual(
    counted.map(([segment, type, reviewer, language]) => [segment, type, reviewer, language]),
    [
      ["SG0001", "second_pass", "R0003", "en"],
      ["SG0001", "transcription", "R0001", "en"],
      ["SG0001", "translation", "R0002", "es"],
      ["SG0003", "no_speech", "R0001", "en"],
      ["SG0003", "second_pass", "R0003", "en"],
    ],
  );
  // Counts come from the saved versions, so a withdrawal changes nothing.
  await withdraw(env, "S0001");
  assert.deepEqual(await work(), counted);
  assert.equal((await request(segment)).status, 404);
});

test("active time claims are cut to the time since the reviewer's previous save and to one hour", async () => {
  await importSession(env, path);
  const claimed = async (id) =>
    (
      await env.DATASET.prepare(
        "SELECT active_seconds FROM review_versions WHERE segment=? ORDER BY version DESC LIMIT 1",
      )
        .bind(id)
        .first()
    )["active_seconds"];
  assert.equal((await saveAs("SG0001", reviewer, 0, "placeholder", "", "save", 5000)).status, 200);
  assert.equal(await claimed("SG0001"), 3600);
  await env.DATASET.prepare(
    "UPDATE review_versions SET saved_at=unixepoch()-12 WHERE segment='SG0001'",
  ).run();
  assert.equal((await saveAs("SG0002", reviewer, 0, "placeholder", "", "save", 500)).status, 200);
  // The claim is cut to the elapsed seconds, which are 12 or 13 across a clock tick.
  assert.ok([12, 13].includes(await claimed("SG0002")));
  await env.DATASET.prepare(
    "UPDATE review_versions SET saved_at=unixepoch()-600 WHERE segment='SG0002'",
  ).run();
  assert.equal((await saveAs("SG0003", reviewer, 0, "placeholder", "", "save", 5)).status, 200);
  assert.equal(await claimed("SG0003"), 5);
  for (const seconds of ["-1", "1.5", "abc", "", "1234567"])
    assert.equal(
      (await request(segment, reviewer, { ...fields(1, "placeholder", ""), seconds })).status,
      400,
      seconds,
    );
  // A request without a figure claims nothing.
  assert.equal((await request(segment, reviewer, fields(1, "placeholder"))).status, 200);
  assert.equal(await claimed("SG0001"), 0);
});

test("active time adds the gaps between actions and drops longer pauses", () => {
  let now = 0;
  const clock = activeTime(() => now);
  clock.act();
  now = 20_000;
  clock.act();
  now += (idleSeconds + 1) * 1000;
  clock.act();
  now += 30_000;
  clock.act();
  assert.equal(clock.take(), 50);
  assert.equal(clock.take(), 0);
  clock.act();
  now += idleSeconds * 1000;
  clock.act();
  now += 1500;
  clock.act();
  assert.equal(clock.take(), 62);
});
