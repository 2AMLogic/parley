import assert from "node:assert/strict";
import { mkdtemp, readFile, readdir, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import contributor from "../contributor.js";
import { handoff } from "../handoff.js";
import { recorderScript } from "../recorder-client.js";
import { PART_BYTES } from "../upload.js";
import {
  enroll,
  openEnv,
  recorder,
  registerSession,
  request,
  spyBucket,
  storeTrack,
  submit,
} from "./support.js";

const SESSION = "SE0001";
const SAID = { device_class: "laptop", room_noise: "quiet" };
const START = { language: "en", container: "wav", attempt: "attempt-0001", ...SAID };
const COMPLETE = { attempt: "attempt-0001", duration: 131.138, offset: 0.25, ...SAID };

const omit = (fields, ...names) =>
  Object.fromEntries(Object.entries(fields).filter(([name]) => !names.includes(name)));

// Deterministic bytes that are not audio: the storage path never looks inside a track.
function track(size, seed = 7) {
  const bytes = new Uint8Array(size);
  let state = seed;
  for (let i = 0; i < size; i++) {
    state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
    bytes[i] = state >>> 24;
  }
  return bytes;
}

// Two eligible speakers in one session, and the private bucket with its multipart calls recorded.
async function pairing(t) {
  const { platform, env, mailbox } = await openEnv();
  t.after(() => platform.dispose());
  const alice = await enroll(env, mailbox, "alice@example.invalid");
  const bob = await enroll(env, mailbox, "bob@example.invalid");
  assert.deepEqual([alice.code, bob.code], ["S0001", "S0002"]);
  await registerSession(env, SESSION, alice.code, bob.code);
  const real = env.AUDIO;
  const { bucket, calls } = spyBucket(real);
  env.AUDIO = bucket;
  return {
    env,
    mailbox,
    real,
    bucket,
    calls,
    alice,
    bob,
    aliceTrack: recorder(env, alice.cookie),
    bobTrack: recorder(env, bob.cookie),
  };
}

async function refused(promise, status, received) {
  const result = await promise;
  assert.equal(result.status, status);
  assert.ok(result.body.error);
  if (received !== undefined) assert.equal(result.body.received, received);
  return result;
}

// Where storage puts the original of the track's current upload.
const keyOf = (env, id = "T0001") =>
  env.DATASET.prepare("SELECT object_key FROM tracks WHERE session=? AND id=?")
    .bind(SESSION, id)
    .first("object_key");

// A directory of its own for one test.
async function scratch(t) {
  const directory = await mkdtemp(join(tmpdir(), "parley-handoff-"));
  t.after(() => rm(directory, { recursive: true, force: true }));
  return directory;
}

const storedBytes = async (real, key) =>
  new Uint8Array(await (await real.get(key)).arrayBuffer());

// Storage makes the original, then the record of the completion is lost. Returns what restores D1.
function loseCompletionRecord(env) {
  const db = env.DATASET;
  let failing = true;
  env.DATASET = {
    prepare(sql) {
      if (!failing || !sql.includes("UPDATE tracks SET")) return db.prepare(sql);
      failing = false;
      return {
        bind: () => ({ run: async () => { throw Error("simulated D1 failure"); } }),
      };
    },
    batch: (...args) => db.batch(...args),
  };
  return () => {
    env.DATASET = db;
  };
}

test("a track is stored in parts, resumes after a lost acknowledgement and completes once", async (t) => {
  const { env, real, calls, alice, aliceTrack } = await pairing(t);
  const source = track(2 * PART_BYTES + 1000, 9);
  const state = { session: SESSION, track: "T0001", speaker: alice.code, part_bytes: PART_BYTES };

  const opened = await aliceTrack.start(SESSION, START);
  assert.deepEqual(opened, {
    status: 200,
    body: { ...state, received: 0, sealed: false, completed: false, receipt: null },
  });
  const key = await keyOf(env);
  assert.match(key, /^tracks\/S0001\/SE0001\/T0001\/[0-9a-f-]{36}\/original\.wav$/);

  // The first part is stored but its acknowledgement is lost. Sending it again adds nothing.
  const first = source.subarray(0, PART_BYTES);
  await aliceTrack.part(SESSION, START.attempt, 0, first);
  const again = await aliceTrack.part(SESSION, START.attempt, 0, first);
  assert.deepEqual(again, {
    status: 200,
    body: { ...state, position: 0, size: PART_BYTES, received: PART_BYTES, sealed: false },
  });
  // Reconnecting asks for the state and resumes from the retained audio.
  assert.equal((await aliceTrack.start(SESSION, START)).body.received, PART_BYTES);
  const second = await aliceTrack.part(
    SESSION,
    START.attempt,
    PART_BYTES,
    source.subarray(PART_BYTES, 2 * PART_BYTES),
  );
  assert.equal(second.body.received, 2 * PART_BYTES);
  assert.equal(second.body.sealed, false);
  const last = await aliceTrack.part(
    SESSION,
    START.attempt,
    2 * PART_BYTES,
    source.subarray(2 * PART_BYTES),
  );
  assert.deepEqual(last.body, {
    ...state,
    position: 2 * PART_BYTES,
    size: 1000,
    received: source.length,
    sealed: true,
  });

  const done = await aliceTrack.complete(SESSION, COMPLETE);
  assert.equal(done.status, 200);
  const { body: receipt } = done;
  const object = await real.get(key);
  assert.deepEqual(receipt, {
    session: SESSION,
    track: "T0001",
    speaker: alice.code,
    audio: key,
    size: source.length,
    etag: object.httpEtag,
    uploaded: object.uploaded.toISOString(),
    duration: COMPLETE.duration,
    offset: COMPLETE.offset,
    completed_at: receipt.completed_at,
  });
  assert.ok(Math.abs(Date.now() / 1000 - receipt.completed_at) < 60);
  assert.deepEqual(new Uint8Array(await object.arrayBuffer()), source);
  const saved = await env.DATASET.prepare(
    "SELECT language, duration, offset, completed_at, device_class, room_noise FROM tracks WHERE session=? AND id='T0001'",
  )
    .bind(SESSION)
    .first();
  assert.deepEqual(saved, {
    language: "en",
    ...SAID,
    duration: COMPLETE.duration,
    offset: COMPLETE.offset,
    completed_at: receipt.completed_at,
  });

  // The receipt is lost: asking again gives the same acknowledgement and completes nothing again.
  assert.deepEqual(await aliceTrack.complete(SESSION, COMPLETE), done);
  assert.equal(calls.complete.length, 1);
  assert.deepEqual(await aliceTrack.start(SESSION, START), {
    status: 200,
    body: { ...state, received: source.length, sealed: true, completed: true, receipt },
  });
});

test("an upload is bound to a signed-in participant of its session", async (t) => {
  const { env, mailbox, alice, bob, aliceTrack, bobTrack } = await pairing(t);
  assert.equal((await recorder(env, "").start(SESSION, START)).status, 403);
  const mallory = await enroll(env, mailbox, "mallory@example.invalid");
  assert.equal(mallory.code, "S0003");
  assert.equal((await recorder(env, mallory.cookie).start(SESSION, START)).status, 404);
  assert.equal((await aliceTrack.start("SE0002", START)).status, 404);
  const elsewhere = request(`/track/${SESSION}/start`, alice.cookie, {
    method: "POST",
    body: JSON.stringify(START),
    headers: { origin: "https://elsewhere.example", "content-type": "application/json" },
  });
  assert.equal((await contributor.fetch(elsewhere, env)).status, 403);
  const form = request(`/track/${SESSION}/start`, alice.cookie, {
    method: "POST",
    body: new URLSearchParams(START),
  });
  assert.equal((await contributor.fetch(form, env)).status, 415);
  for (const invalid of [
    { ...START, language: "fr" },
    { ...START, container: "exe" },
    { ...START, attempt: "short" },
  ]) {
    assert.equal((await aliceTrack.start(SESSION, invalid)).status, 400);
  }
  assert.equal(
    (await contributor.fetch(request(`/track/${SESSION}/part`, alice.cookie), env)).status,
    405,
  );

  // Pausing sign-up pauses recording authorization with it.
  env.CONTRIBUTOR_SIGNUP = "false";
  assert.equal((await aliceTrack.start(SESSION, START)).status, 403);
  env.CONTRIBUTOR_SIGNUP = "true";
  assert.equal((await aliceTrack.start(SESSION, START)).body.track, "T0001");
  const partner = await bobTrack.start(SESSION, {
    ...START,
    language: "es",
    attempt: "attempt-0002",
  });
  assert.equal(partner.body.track, "T0002");
  assert.equal(partner.body.speaker, bob.code);
});

test("a track is completed only with a device class and a room noise that are on their lists", async (t) => {
  const { env, real, alice, bob, aliceTrack, bobTrack } = await pairing(t);
  const stored = (session = SESSION, id = "T0001") =>
    env.DATASET.prepare(
      "SELECT device_class, room_noise, completed_at FROM tracks WHERE session=? AND id=?",
    )
      .bind(session, id)
      .first();
  const uploads = () => env.DATASET.prepare("SELECT count(*) AS n FROM tracks").first("n");

  for (const name of ["device_class", "room_noise"]) {
    await refused(aliceTrack.start(SESSION, { ...START, [name]: "made-up" }), 400);
    assert.equal(await uploads(), 0, `no upload is opened for an unlisted ${name}`);
  }
  await aliceTrack.start(SESSION, START);
  await aliceTrack.part(SESSION, START.attempt, 0, track(1000, 5));
  for (const name of ["device_class", "room_noise"]) {
    await refused(aliceTrack.complete(SESSION, { ...COMPLETE, [name]: "made-up" }), 400);
    assert.deepEqual(
      await stored(),
      { ...SAID, completed_at: null },
      `nothing changes for ${name}`,
    );
  }
  assert.equal(await real.head(await keyOf(env)), null, "storage assembles nothing for a refusal");

  const bare = omit(START, "device_class", "room_noise");
  await aliceTrack.start(SESSION, { ...bare, attempt: "attempt-0002" });
  await aliceTrack.part(SESSION, "attempt-0002", 0, track(1000, 6));
  for (const name of ["device_class", "room_noise"]) {
    const partial = omit({ ...COMPLETE, attempt: "attempt-0002" }, name);
    await refused(aliceTrack.complete(SESSION, partial), 400);
  }
  assert.deepEqual(await stored(), { device_class: null, room_noise: null, completed_at: null });
  assert.equal(
    await real.head(await keyOf(env)),
    null,
    "storage assembles nothing while a value is missing",
  );

  const carried = await aliceTrack.complete(SESSION, {
    attempt: "attempt-0002",
    duration: 1,
    offset: 0,
    device_class: "phone",
    room_noise: "moderate",
  });
  assert.equal(carried.status, 200);
  assert.deepEqual(await stored(), {
    device_class: "phone",
    room_noise: "moderate",
    completed_at: carried.body.completed_at,
  });

  const half = {
    language: "es",
    container: "wav",
    attempt: "attempt-0003",
    device_class: "tablet",
  };
  await bobTrack.start(SESSION, half);
  await bobTrack.part(SESSION, half.attempt, 0, track(1000, 7));
  await refused(bobTrack.complete(SESSION, { attempt: half.attempt, duration: 1, offset: 0 }), 400);
  const oneHand = await bobTrack.complete(SESSION, {
    attempt: half.attempt,
    duration: 1,
    offset: 0,
    room_noise: "loud",
  });
  assert.equal(oneHand.status, 200);
  assert.deepEqual(await stored(SESSION, "T0002"), {
    device_class: "tablet",
    room_noise: "loud",
    completed_at: oneHand.body.completed_at,
  });

  await registerSession(env, "SE0002", alice.code, bob.code);
  const opened = { ...START, attempt: "attempt-0004", device_class: "desktop", room_noise: "loud" };
  await aliceTrack.start("SE0002", opened);
  await aliceTrack.part("SE0002", opened.attempt, 0, track(1000, 8));
  const restated = { ...COMPLETE, attempt: opened.attempt, ...SAID };
  const kept = await aliceTrack.complete("SE0002", restated);
  assert.equal(kept.status, 200);
  assert.deepEqual(await stored("SE0002"), {
    device_class: "desktop",
    room_noise: "loud",
    completed_at: kept.body.completed_at,
  });

  const row = await env.DATASET.prepare("SELECT * FROM tracks WHERE session=? AND id=?")
    .bind("SE0002", "T0001")
    .first();
  assert.equal(row.speaker, alice.code);
  assert.deepEqual(Object.keys(row).sort(), [
    "attempt",
    "completed_at",
    "container",
    "device_class",
    "duration",
    "id",
    "language",
    "object_key",
    "offset",
    "receipt",
    "room_noise",
    "session",
    "speaker",
    "upload_id",
  ]);
  for (const identity of ["alice@example.invalid", alice.cookie]) {
    assert.ok(!JSON.stringify(row).includes(identity), "the row names the speaker by code alone");
  }
});

test("parts that do not continue the stored audio are refused, and a new attempt replaces it", async (t) => {
  const { env, calls, alice, aliceTrack } = await pairing(t);
  const other = "attempt-0002";
  await aliceTrack.start(SESSION, START);
  const key = await keyOf(env);
  await refused(aliceTrack.part(SESSION, START.attempt, PART_BYTES, track(10)), 409, 0);
  await refused(aliceTrack.part(SESSION, other, 0, track(10)), 409);
  assert.equal(
    (await aliceTrack.part(SESSION, START.attempt, 0, track(PART_BYTES + 1))).status,
    413,
  );
  assert.equal(
    (await aliceTrack.part(SESSION, START.attempt, 0, new Uint8Array(0))).status,
    400,
  );
  await refused(aliceTrack.part(SESSION, START.attempt, 1, track(10)), 409, 0);
  const form = request(
    `/track/${SESSION}/part?attempt=${START.attempt}&position=0`,
    alice.cookie,
    { method: "PUT", body: new URLSearchParams({ audio: "no" }) },
  );
  assert.equal((await contributor.fetch(form, env)).status, 415);
  await refused(aliceTrack.complete(SESSION, COMPLETE), 400);
  await refused(aliceTrack.complete(SESSION, { ...COMPLETE, attempt: other }), 409);
  for (const invalid of [
    { ...COMPLETE, duration: -1 },
    { ...COMPLETE, offset: "0" },
    { attempt: START.attempt, duration: 1 },
  ]) {
    assert.equal((await aliceTrack.complete(SESSION, invalid)).status, 400);
  }

  const short = track(100, 3);
  const sealed = await aliceTrack.part(SESSION, START.attempt, 0, short);
  assert.equal(sealed.body.sealed, true);
  await refused(aliceTrack.part(SESSION, START.attempt, 100, track(10)), 409, 100);
  assert.deepEqual(await aliceTrack.part(SESSION, START.attempt, 0, short), sealed);
  await refused(aliceTrack.part(SESSION, START.attempt, 0, track(101, 3)), 409, 100);

  // The recorder lost its retained audio and records again: the new attempt discards the old one.
  const uploadId = () => env.DATASET.prepare("SELECT upload_id FROM tracks").first("upload_id");
  const before = await uploadId();
  const restarted = await aliceTrack.start(SESSION, { ...START, attempt: other });
  assert.equal(restarted.body.received, 0);
  assert.equal(restarted.body.sealed, false);
  assert.deepEqual(calls.abort, [key]);
  assert.notEqual(await uploadId(), before);
  assert.notEqual(await keyOf(env), key);
  assert.equal(await env.DATASET.prepare("SELECT count(*) AS n FROM track_parts").first("n"), 0);
  await refused(aliceTrack.part(SESSION, START.attempt, 0, short), 409);
});

test("a finalization that storage finished before its record was saved is finished by the retry", async (t) => {
  const { env, real, calls, aliceTrack } = await pairing(t);
  const source = track(1000, 5);
  await aliceTrack.start(SESSION, START);
  const key = await keyOf(env);
  await aliceTrack.part(SESSION, START.attempt, 0, source);

  const restore = loseCompletionRecord(env);
  await assert.rejects(aliceTrack.complete(SESSION, COMPLETE), /simulated D1 failure/);
  restore();

  const retried = await aliceTrack.complete(SESSION, COMPLETE);
  assert.equal(retried.status, 200);
  assert.equal(retried.body.size, source.length);
  assert.equal(calls.complete.length, 1);
  const object = await real.get(key);
  assert.deepEqual(new Uint8Array(await object.arrayBuffer()), source);
  assert.equal(object.httpEtag, retried.body.etag);
  assert.deepEqual(await aliceTrack.complete(SESSION, COMPLETE), retried);
});

test("a new attempt discards the original an interrupted finalization left behind", async (t) => {
  const { env, real, aliceTrack } = await pairing(t);
  await aliceTrack.start(SESSION, START);
  const key = await keyOf(env);
  await aliceTrack.part(SESSION, START.attempt, 0, track(1000, 5));
  const restore = loseCompletionRecord(env);
  await assert.rejects(aliceTrack.complete(SESSION, COMPLETE), /simulated D1 failure/);
  restore();
  assert.ok(await real.head(key), "storage finished the original");

  // The recorder does not retry the completion: it no longer holds that attempt's audio.
  const restarted = await aliceTrack.start(SESSION, { ...START, attempt: "attempt-0002" });
  assert.equal(restarted.body.received, 0);
  assert.equal(await real.head(key), null);
  const source = track(700, 8);
  const done = await storeTrack(aliceTrack, {
    session: SESSION,
    container: "wav",
    language: "en",
    attempt: "attempt-0002",
    bytes: source,
    duration: 1,
    offset: 0,
  });
  assert.equal(done.status, 200);
  assert.equal(done.body.size, source.length);
  assert.deepEqual(await storedBytes(real, done.body.audio), source);
});

const wav = (attempt, language, bytes) => ({
  session: SESSION,
  container: "wav",
  attempt,
  language,
  bytes,
  duration: 1,
  offset: 0,
});

// Run `meanwhile` once, just before the statement holding `fragment` reaches D1.
function beforeStatement(env, fragment, meanwhile) {
  const db = env.DATASET;
  env.DATASET = {
    prepare(sql) {
      if (!sql.includes(fragment)) return db.prepare(sql);
      env.DATASET = db;
      return {
        bind: (...values) => ({
          async run() {
            await meanwhile();
            return db.prepare(sql).bind(...values).run();
          },
        }),
      };
    },
    batch: (...args) => db.batch(...args),
  };
}

test("a completion that a new attempt overtook leaves the new attempt open for its own audio", async (t) => {
  const { env, real, aliceTrack, bobTrack } = await pairing(t);
  const again = { ...START, attempt: "attempt-0002" };
  await aliceTrack.start(SESSION, START);
  await aliceTrack.part(SESSION, START.attempt, 0, track(3, 5));
  const old = await keyOf(env);

  // Storage has assembled the first attempt. The second one starts before that is recorded.
  beforeStatement(env, "UPDATE tracks SET", async () => {
    assert.ok(await real.head(old), "storage finished the first original");
    assert.equal((await aliceTrack.start(SESSION, again)).status, 200);
  });
  await refused(aliceTrack.complete(SESSION, COMPLETE), 409);
  const state = (await aliceTrack.start(SESSION, again)).body;
  assert.deepEqual([state.completed, state.received, state.receipt], [false, 0, null]);
  assert.equal(await real.head(old), null);

  // The second attempt stores and hands off its own bytes.
  const mine = track(700, 8);
  const theirs = track(900, 9);
  const done = await storeTrack(aliceTrack, wav(again.attempt, "en", mine));
  assert.equal(done.status, 200);
  assert.deepEqual(await storedBytes(real, done.body.audio), mine);
  assert.equal((await storeTrack(bobTrack, wav("attempt-0003", "es", theirs))).status, 200);
  const out = join(await scratch(t), "SE0001");
  await handoff(env, SESSION, out);
  assert.deepEqual(new Uint8Array(await readFile(join(out, "T0001.wav"))), mine);
  assert.deepEqual(new Uint8Array(await readFile(join(out, "T0002.wav"))), theirs);
});

test("a late request of a replaced attempt neither adds to nor removes the new recording", async (t) => {
  const { env, real, aliceTrack } = await pairing(t);
  const second = { ...START, attempt: "attempt-0002" };
  await aliceTrack.start(SESSION, START);

  // A part is in storage but not yet recorded when its upload is replaced.
  beforeStatement(env, "INSERT INTO track_parts", async () => {
    assert.equal((await aliceTrack.start(SESSION, second)).status, 200);
  });
  await refused(aliceTrack.part(SESSION, START.attempt, 0, track(1000, 5)), 409);
  assert.equal((await aliceTrack.start(SESSION, second)).body.received, 0);

  // The third attempt is stored whole while the second one's completion waits to be recorded.
  const mine = track(700, 8);
  let done;
  await aliceTrack.part(SESSION, second.attempt, 0, track(1000, 6));
  beforeStatement(env, "UPDATE tracks SET", async () => {
    done = await storeTrack(aliceTrack, wav("attempt-0003", "en", mine));
  });
  const late = { ...COMPLETE, attempt: second.attempt };
  await refused(aliceTrack.complete(SESSION, late), 409);
  assert.equal(done.status, 200);
  assert.deepEqual(await storedBytes(real, done.body.audio), mine);
  // Asking again does not hand the second attempt the receipt of audio it did not record.
  await refused(aliceTrack.complete(SESSION, late), 409);
  assert.deepEqual(
    (await real.list({ prefix: "tracks/" })).objects.map((object) => object.key),
    [done.body.audio],
  );
});

test("a body over the limit is refused without reading the rest, also when it declares no length", async (t) => {
  const { env, alice, aliceTrack } = await pairing(t);
  await aliceTrack.start(SESSION, START);
  const chunk = 1024 * 1024;
  const send = async (method, path, type, limit) => {
    let sent = 0;
    let cancelled = false;
    const body = new ReadableStream({
      pull(controller) {
        // Stop in the end, so a Worker that reads everything fails the test instead of hanging it.
        if (sent >= limit + 16 * chunk) return controller.close();
        sent += chunk;
        controller.enqueue(new Uint8Array(chunk));
      },
      cancel() {
        cancelled = true;
      },
    });
    const headers = { "content-type": type };
    const init = { method, body, headers, duplex: "half" };
    const streamed = request(`/track/${SESSION}/${path}`, alice.cookie, init);
    assert.equal(streamed.headers.get("content-length"), null);
    assert.equal((await contributor.fetch(streamed, env)).status, 413);
    assert.ok(cancelled, "the rest of the body is not read");
    assert.ok(sent <= limit + 3 * chunk, `read ${sent} bytes`);
  };
  const part = `part?attempt=${START.attempt}&position=0`;
  await send("PUT", part, "application/octet-stream", PART_BYTES);
  await send("POST", "start", "application/json", 0);
  await send("POST", "complete", "application/json", 0);
  assert.equal((await aliceTrack.start(SESSION, START)).body.received, 0);
});

test("a withdrawal during finalization removes the late original, and withdrawal ends an open upload", async (t) => {
  const { env, real, bucket, calls, alice, bob, aliceTrack, bobTrack } = await pairing(t);
  await aliceTrack.start(SESSION, START);
  const key = await keyOf(env);
  await aliceTrack.part(SESSION, START.attempt, 0, track(1000, 5));
  const spied = bucket.resumeMultipartUpload;
  bucket.resumeMultipartUpload = (object, uploadId) => {
    const upload = spied(object, uploadId);
    return {
      ...upload,
      complete: async (parts) => {
        // The speaker withdraws after the Worker's check and before storage completes.
        await env.DATASET.prepare("INSERT INTO withdrawals(code) VALUES (?)")
          .bind(alice.code)
          .run();
        return upload.complete(parts);
      },
    };
  };
  assert.equal((await aliceTrack.complete(SESSION, COMPLETE)).status, 403);
  assert.equal(await real.head(key), null, "the late original is deleted");
  assert.equal((await aliceTrack.start(SESSION, START)).status, 403);
  await contributor.scheduled({}, env);
  assert.deepEqual(
    await env.DATASET.prepare(
      "SELECT (SELECT count(*) FROM tracks) AS tracks, (SELECT count(*) FROM track_parts) AS parts",
    ).first(),
    { tracks: 0, parts: 0 },
  );
  const withdrawal = await env.DATASET.prepare(
    "SELECT completed_at FROM withdrawals WHERE code=?",
  )
    .bind(alice.code)
    .first();
  assert.ok(withdrawal.completed_at);

  // The other speaker withdraws while their upload is open.
  const bobStart = { ...START, language: "es", attempt: "attempt-0002" };
  await bobTrack.start(SESSION, bobStart);
  const open = await keyOf(env, "T0002");
  await bobTrack.part(SESSION, bobStart.attempt, 0, track(1000, 6));
  assert.equal((await submit(env, "/withdraw", {}, bob.cookie)).status, 200);
  assert.ok(calls.abort.includes(open));
  assert.equal(await env.DATASET.prepare("SELECT count(*) AS n FROM tracks").first("n"), 0);
  assert.equal((await bobTrack.start(SESSION, bobStart)).status, 403);
});

test("a late original that storage will not delete keeps the withdrawal queued past a cleanup pass already running", async (t) => {
  const { env, real, bucket, alice, aliceTrack } = await pairing(t);
  const source = track(1000, 5);
  await aliceTrack.start(SESSION, START);
  const key = await keyOf(env);
  await aliceTrack.part(SESSION, START.attempt, 0, source);

  // The speaker withdraws while the original is being made. The cleanup pass has listed an
  // empty prefix when the original arrives, and it finishes only after the late deletion failed.
  const listed = Promise.withResolvers();
  const refusal = Promise.withResolvers();
  const olderPass = {
    ...bucket,
    async list(options) {
      const found = await real.list(options);
      assert.equal(found.objects.length, 0);
      listed.resolve();
      await refusal.promise;
      return found;
    },
  };
  let withdrawal;
  env.AUDIO = {
    ...bucket,
    resumeMultipartUpload: () => ({
      async complete() {
        withdrawal = submit({ ...env, AUDIO: olderPass }, "/withdraw", {}, alice.cookie);
        await Promise.race([listed.promise, withdrawal]);
        return real.put(key, source);
      },
    }),
    async delete() {
      throw new Error("simulated R2 failure");
    },
  };
  assert.equal((await aliceTrack.complete(SESSION, COMPLETE)).status, 403);
  env.AUDIO = bucket;
  refusal.resolve();
  assert.equal((await withdrawal).status, 202, "the older pass does not finish the withdrawal");
  const completion = () =>
    env.DATASET.prepare("SELECT completed_at FROM withdrawals WHERE code=?")
      .bind(alice.code)
      .first("completed_at");
  assert.equal(await completion(), null);
  // The pass ends the open upload after its list, which removes the late original with it.
  assert.equal(await real.head(key), null);

  await contributor.scheduled({}, env);
  assert.ok(await completion());
});

// Storage refuses to end every upload with `message`, the way R2 words an error. Returns what
// ends the refusal.
function refuseAbort(bucket, message) {
  const resume = bucket.resumeMultipartUpload;
  bucket.resumeMultipartUpload = (key, uploadId) => ({
    ...resume(key, uploadId),
    abort: async () => {
      throw new Error(message);
    },
  });
  return () => {
    bucket.resumeMultipartUpload = resume;
  };
}

const GONE = "The specified multipart upload does not exist. (10024)";

test("a new attempt starts when storage says the earlier upload is gone", async (t) => {
  const { env, bucket, aliceTrack } = await pairing(t);
  await aliceTrack.start(SESSION, START);
  const before = await keyOf(env);
  refuseAbort(bucket, GONE);
  const restarted = await aliceTrack.start(SESSION, { ...START, attempt: "attempt-0002" });
  assert.equal(restarted.status, 200);
  assert.deepEqual([restarted.body.received, restarted.body.sealed], [0, false]);
  assert.notEqual(await keyOf(env), before);
  assert.equal(await env.DATASET.prepare("SELECT count(*) AS n FROM tracks").first("n"), 1);
});

// A speaker with a stored original and an open upload that storage refuses to end on every pass.
async function unendedUpload(t, message) {
  const { env, real, bucket, bob, alice, aliceTrack } = await pairing(t);
  const { audio } = (await storeTrack(aliceTrack, wav("attempt-0001", "en", track(700, 8)))).body;
  await registerSession(env, "SE0002", alice.code, bob.code);
  const started = await aliceTrack.start("SE0002", { ...START, attempt: "attempt-0002" });
  assert.equal(started.status, 200);
  await aliceTrack.part("SE0002", "attempt-0002", 0, track(1000, 5));
  const allow = refuseAbort(bucket, message);
  const stored = async () => (await real.list({ prefix: `tracks/${alice.code}/` })).objects;
  assert.deepEqual(
    (await stored()).map((object) => object.key),
    [audio],
  );
  // The open uploads a cleanup pass left, and whether the withdrawal completed.
  const state = () =>
    env.DATASET.prepare(
      `SELECT (SELECT count(*) FROM tracks WHERE completed_at IS NULL) AS open,
        (SELECT completed_at IS NOT NULL FROM withdrawals WHERE code=?) AS completed`,
    )
      .bind(alice.code)
      .first();
  return { env, alice, allow, stored, state };
}

test("a withdrawal is completed when storage says the speaker's open upload is gone", async (t) => {
  const { env, alice, stored, state } = await unendedUpload(t, GONE);
  assert.equal((await submit(env, "/withdraw", {}, alice.cookie)).status, 200);
  assert.deepEqual(await stored(), []);
  assert.deepEqual(await state(), { open: 0, completed: 1 });
});

test("a withdrawal whose open upload storage will not end deletes the stored audio and stays pending", async (t) => {
  const { env, alice, allow, stored, state } = await unendedUpload(
    t,
    "We encountered an internal error. Please try again. (10001)",
  );
  assert.equal((await submit(env, "/withdraw", {}, alice.cookie)).status, 202);
  // The row remains because it names the only upload that can end the parts still in storage.
  for (let pass = 0; pass < 3; pass++) await contributor.scheduled({}, env);
  assert.deepEqual(await stored(), []);
  assert.deepEqual(await state(), { open: 1, completed: 0 });

  // A later pass on which storage ends the upload completes the withdrawal.
  allow();
  await contributor.scheduled({}, env);
  assert.deepEqual(await state(), { open: 0, completed: 1 });
});

test("the handoff writes ingest's metadata and both originals once both tracks are stored", async (t) => {
  const { env, real, alice, bob, aliceTrack, bobTrack } = await pairing(t);
  const out = await scratch(t);
  const common = { session: SESSION, container: "wav" };
  const first = track(1000, 11);
  const second = track(PART_BYTES + 500, 12);
  await assert.rejects(handoff(env, "SE0009", out), /Unknown session/);
  const one = await storeTrack(aliceTrack, {
    ...common,
    attempt: "attempt-0001",
    language: "en",
    bytes: first,
    duration: 6,
    offset: 0,
  });
  assert.equal(one.status, 200);
  await assert.rejects(handoff(env, SESSION, out), /Not stored yet: T0002/);
  const two = await storeTrack(bobTrack, {
    ...common,
    attempt: "attempt-0002",
    language: "es",
    bytes: second,
    duration: 95.5,
    offset: 0.25,
    // Its first part is acknowledged twice: the original is still the recording, once.
    resend: true,
  });
  assert.equal(two.status, 200);

  const result = await handoff(env, SESSION, out);
  assert.deepEqual(result.files, ["T0001.wav", "T0002.wav"]);
  assert.deepEqual(JSON.parse(await readFile(result.manifest, "utf8")), {
    session: SESSION,
    licence: "CC-BY-4.0",
    tracks: [
      { id: "T0001", speaker: alice.code, language: "en", audio: "T0001.wav", offset: 0 },
      { id: "T0002", speaker: bob.code, language: "es", audio: "T0002.wav", offset: 0.25 },
    ],
  });
  assert.deepEqual(new Uint8Array(await readFile(join(out, "T0001.wav"))), first);
  assert.deepEqual(new Uint8Array(await readFile(join(out, "T0002.wav"))), second);
  assert.deepEqual(await storedBytes(real, two.body.audio), second);
  assert.ok(one.body.audio.startsWith(`tracks/${alice.code}/${SESSION}/T0001/`));
  assert.ok(two.body.audio.startsWith(`tracks/${bob.code}/${SESSION}/T0002/`));
  // One whole original per speaker under that speaker's own prefix, and nothing else.
  assert.deepEqual(
    (await real.list({ prefix: "tracks/" })).objects.map((object) => [object.key, object.size]),
    [
      [one.body.audio, first.length],
      [two.body.audio, second.length],
    ],
  );

  await submit(env, "/withdraw", {}, bob.cookie);
  await assert.rejects(handoff(env, SESSION, out), /withdrawn/);
});

test("a handoff that fails leaves no audio behind and keeps an earlier one whole", async (t) => {
  const { env, real, bucket, bob, aliceTrack, bobTrack } = await pairing(t);
  const mine = track(700, 8);
  const theirs = track(900, 9);
  await storeTrack(aliceTrack, wav("attempt-0001", "en", mine));
  const { audio } = (await storeTrack(bobTrack, wav("attempt-0002", "es", theirs))).body;
  const parent = await scratch(t);
  const out = join(parent, "SE0001");

  // The second original is missing after the first one was read.
  env.AUDIO = { ...bucket, get: async (key) => (key === audio ? null : real.get(key)) };
  await assert.rejects(handoff(env, SESSION, out), /T0002 is missing from storage/);
  assert.deepEqual(await readdir(parent), []);
  env.AUDIO = bucket;

  // A repeated handoff replaces the earlier one, and only a directory that holds nothing else.
  await handoff(env, SESSION, out);
  await handoff(env, SESSION, out);
  assert.deepEqual(await readdir(parent), ["SE0001"]);
  await writeFile(join(parent, "notes.txt"), "mine");
  await assert.rejects(handoff(env, SESSION, parent), /holds other files/);
  assert.equal(await readFile(join(parent, "notes.txt"), "utf8"), "mine");
  await rm(join(parent, "notes.txt"));

  // The other speaker withdraws while the last original is being read.
  env.AUDIO = {
    ...bucket,
    async get(key) {
      const object = await real.get(key);
      if (key !== audio) return object;
      return {
        size: object.size,
        async arrayBuffer() {
          const bytes = await object.arrayBuffer();
          await env.DATASET.prepare("INSERT INTO withdrawals(code) VALUES (?)").bind(bob.code).run();
          return bytes;
        },
      };
    },
  };
  await assert.rejects(handoff(env, SESSION, out), /withdrawn/);
  assert.deepEqual(await readdir(parent), ["SE0001"]);
  assert.deepEqual((await readdir(out)).sort(), ["T0001.wav", "T0002.wav", "upload.json"]);
  assert.deepEqual(new Uint8Array(await readFile(join(out, "T0001.wav"))), mine);
  assert.deepEqual(new Uint8Array(await readFile(join(out, "T0002.wav"))), theirs);
});

// ---- The browser's upload step: send() in recorder-client.js, against the real routes ----

const { send } = await import("data:text/javascript," + encodeURIComponent(recorderScript));

// What the recorder holds after stop(): the audio, to send and send again, until acknowledge().
function held(bytes) {
  const held = {
    recording: { audio: new Blob([bytes]), duration: 131.138, offset: 0.25, sampleRate: 48000 },
    acknowledged: 0,
    stopped: 0,
    stop: async () => (held.stopped++, held.recording),
    acknowledge() {
      if (!held.recording) throw new Error("There is no finished recording to acknowledge");
      held.recording = null;
      held.acknowledged++;
    },
  };
  return held;
}

// The page's fetch, answered by the Worker. `lose` names requests whose answer never arrives,
// after the Worker has handled them; `cut` names requests that never reach the Worker.
function browser(env, cookie, { lose = () => false, cut = () => false } = {}) {
  const seen = [];
  const fetch = async (path, init = {}) => {
    seen.push(init.method + " " + path.split("?")[0]);
    if (cut(seen.length - 1)) throw new TypeError("Failed to fetch");
    const response = await contributor.fetch(request(path, cookie, init), env);
    if (lose(seen.length - 1)) throw new TypeError("Failed to fetch");
    return response;
  };
  return { fetch, seen };
}

const STARTS = (seen) => seen.filter((line) => line === "POST /track/SE0001/start").length;

test("the browser's upload step sends the recording in parts and lets go of it once stored", async (t) => {
  const { env, real, alice, calls } = await pairing(t);
  const source = track(2 * PART_BYTES + 1000, 13);
  const recorder = held(source);
  const page = browser(env, alice.cookie);
  const progress = [];
  const receipt = await send(
    recorder,
    { session: SESSION, language: "en", attempt: "attempt-0001", ...SAID },
    { fetch: page.fetch, progress: (...state) => progress.push(state) },
  );
  assert.equal(receipt.size, source.length);
  assert.equal(receipt.duration, 131.138);
  assert.equal(recorder.acknowledged, 1, "storage has the whole track");
  assert.equal(recorder.recording, null);
  assert.deepEqual(await storedBytes(real, receipt.audio), source);
  assert.equal(calls.complete.length, 1);
  assert.deepEqual(page.seen, [
    "POST /track/SE0001/start",
    "PUT /track/SE0001/part",
    "PUT /track/SE0001/part",
    "PUT /track/SE0001/part",
    "POST /track/SE0001/complete",
  ]);
  assert.deepEqual(progress, [
    ["sending", 0],
    ["sending", PART_BYTES / source.length],
    ["sending", (2 * PART_BYTES) / source.length],
    ["sending", 1],
  ]);
});

test("after a lost answer and a cut connection the upload resumes and leaves one original", async (t) => {
  const { env, real, alice, calls } = await pairing(t);
  const source = track(2 * PART_BYTES + 1000, 14);
  const recorder = held(source);
  const sleeps = [];
  const pause = async (ms) => sleeps.push(ms);
  // The first part is stored but its answer is lost; the second never arrives; then all is well.
  const page = browser(env, alice.cookie, {
    lose: (n) => n === 1,
    cut: (n) => n === 3,
  });
  const progress = [];
  const receipt = await send(
    recorder,
    { session: SESSION, language: "en", attempt: "attempt-0001", ...SAID },
    { fetch: page.fetch, progress: (...state) => progress.push(state), pause },
  );
  assert.deepEqual(await storedBytes(real, receipt.audio), source);
  assert.equal(calls.complete.length, 1);
  assert.equal(STARTS(page.seen), 3, "each try asks for the track's state first");
  assert.deepEqual(
    page.seen.filter((line) => line.startsWith("PUT")),
    Array(4).fill("PUT /track/SE0001/part"),
    "the stored part is not sent again",
  );
  // The state is asked for first on every try, so the share already stored shows at once.
  assert.deepEqual(
    progress.map(([state, share]) => state + (share !== undefined ? " " + share.toFixed(3) : "")),
    [
      "sending 0.000",
      "retrying",
      `sending ${(PART_BYTES / source.length).toFixed(3)}`,
      "retrying",
      `sending ${(PART_BYTES / source.length).toFixed(3)}`,
      `sending ${((2 * PART_BYTES) / source.length).toFixed(3)}`,
      "sending 1.000",
    ],
  );
  assert.deepEqual(sleeps, [1000, 2000]);
  assert.deepEqual(
    (await real.list({ prefix: "tracks/" + alice.code + "/" })).objects.map((object) => object.key),
    [receipt.audio],
  );
  assert.equal(recorder.acknowledged, 1);
});

test("a lost receipt is recovered by asking for the state, and nothing is completed twice", async (t) => {
  const { env, real, alice, calls } = await pairing(t);
  const source = track(1000, 15);
  const recorder = held(source);
  const page = browser(env, alice.cookie, { lose: (n) => n === 2 });
  const receipt = await send(
    recorder,
    { session: SESSION, language: "en", attempt: "attempt-0001", ...SAID },
    { fetch: page.fetch, pause: async () => {} },
  );
  assert.equal(receipt.size, source.length);
  assert.equal(calls.complete.length, 1);
  // The completion is not asked for again: the state already carries the receipt.
  assert.deepEqual(page.seen, [
    "POST /track/SE0001/start",
    "PUT /track/SE0001/part",
    "POST /track/SE0001/complete",
    "POST /track/SE0001/start",
  ]);
  assert.equal(recorder.acknowledged, 1);
});

test("a refusal that trying again cannot change gives up at once and keeps the recording", async (t) => {
  const { env, alice } = await pairing(t);
  const recorder = held(track(1000, 16));
  const page = browser(env, alice.cookie);
  env.CONTRIBUTOR_SIGNUP = "false";
  await assert.rejects(
    send(
      recorder,
      { session: SESSION, language: "en", attempt: "attempt-0001", ...SAID },
      { fetch: page.fetch },
    ),
    /Recording is unavailable/,
  );
  assert.deepEqual(page.seen, ["POST /track/SE0001/start"], "nothing is tried again");
  assert.equal(recorder.acknowledged, 0);
  assert.ok(recorder.recording, "the audio stays in the page for a report or another try");
});

test("without both answers about the recording the upload step sends nothing and stops nothing", async (t) => {
  const { env, alice } = await pairing(t);
  const recorder = held(track(1000, 17));
  const page = browser(env, alice.cookie);
  const fields = { session: SESSION, language: "en", attempt: "attempt-0001" };
  for (const answered of [{}, { device_class: "phone" }, { room_noise: "loud" }]) {
    await assert.rejects(
      send(recorder, { ...fields, ...answered }, { fetch: page.fetch }),
      /device class and the room noise/,
    );
  }
  assert.deepEqual(page.seen, [], "storage is not asked");
  assert.equal(recorder.stopped, 0);
  assert.ok(recorder.recording, "the recording stays in the page");
});
