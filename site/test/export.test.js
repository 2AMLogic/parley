import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { afterEach, beforeEach, test } from "node:test";
import exporter from "../export.js";
import { enroll, openEnv, registerSession } from "./support.js";

// The export Worker's three routes behind one credential: the index, a session, and a track.
const origin = "https://export.example.test";
const token = "synthetic-export-token";
const bearer = "Bearer " + token;
const STAMP = 1797984000;
const ZERO = 1798027200000;
const FILL = { card: "pharmacy-pickup", version: 1, details: {} };
const REVIEWED = {
  text: "Listo, gracias.",
  provenance: ["human:R0007"],
  review: { status: "reviewed", by: "R0009" },
};
const UNREVIEWED = {
  text: "Listo, gracias.",
  provenance: ["human:R0007"],
  review: { status: "unreviewed" },
};
const DRAFT = {
  text: "Ready, thanks.",
  provenance: ["model:parley-asr@0.1.0"],
  review: { status: "unreviewed" },
};
const TRACKS = [
  {
    id: "T0001",
    speaker: "S0001",
    language: "en",
    offset: 0.0,
    device_class: "laptop",
    room_noise: "quiet",
  },
  {
    id: "T0002",
    speaker: "S0002",
    language: "es",
    offset: 0.4,
    device_class: "phone",
    room_noise: "moderate",
  },
];
let platform, env, mailbox;

// The Worker's bindings, as the deploy config gives them.
const bindings = () => ({ DATASET: env.DATASET, AUDIO: env.AUDIO, EXPORT_TOKEN: token });
// A request with ``authorization`` as its header, and with none when it is left out.
const get = (path, authorization) =>
  exporter.fetch(
    new Request(origin + path, { headers: authorization === undefined ? {} : { authorization } }),
    bindings(),
  );
const authed = (path) => get(path, bearer);

const run = (sql, ...values) => env.DATASET.prepare(sql).bind(...values).run();

// The rows the recorder, the room and the importer write for a session with two stored tracks.
async function stored(session, a, b, { clock = ZERO, completed = true } = {}) {
  await registerSession(env, session, a, b);
  await run(
    "INSERT INTO rooms(session,card,card_version,card_fill,half_a,half_b,clock_zero) VALUES (?,?,?,?,?,?,?)",
    session,
    FILL.card,
    FILL.version,
    JSON.stringify(FILL),
    "{}",
    "{}",
    clock,
  );
  await run("INSERT INTO review_imports(session,fingerprint,ready) VALUES (?,?,1)", session, "f" + session);
  for (const [n, track] of TRACKS.entries()) {
    const speaker = n ? b : a;
    await run(
      `INSERT INTO tracks(session,id,speaker,attempt,language,container,upload_id,object_key,duration,offset,
        device_class,room_noise,completed_at,receipt) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)`,
      session,
      track.id,
      speaker,
      "attempt-" + n,
      track.language,
      "wav",
      randomUUID(),
      `tracks/${speaker}/${session}/${track.id}/${randomUUID()}/original.wav`,
      completed ? 12.5 : null,
      completed ? track.offset : null,
      completed ? track.device_class : null,
      completed ? track.room_noise : null,
      completed ? STAMP : null,
      completed ? "{}" : null,
    );
    await run(
      "INSERT INTO review_tracks(session,track,speaker,language) VALUES (?,?,?,?)",
      session,
      track.id,
      speaker,
      track.language,
    );
  }
}

async function task(session, segment, track, start, end) {
  await run(
    "INSERT INTO review_tasks(session,segment,track,start,end) VALUES (?,?,?,?,?)",
    session,
    segment,
    track,
    start,
    end,
  );
}

async function version(session, segment, n, { reviewer, pass, texts, completed, noSpeech, stale }) {
  await run(
    `INSERT INTO review_versions(session,segment,version,reviewer,save_key,saved_at,transcript,translation,
      translation_stale,no_speech,pass,completed_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)`,
    session,
    segment,
    n,
    reviewer ?? null,
    reviewer ? randomUUID() : null,
    STAMP + n,
    noSpeech ? null : JSON.stringify(texts.transcript),
    noSpeech ? null : JSON.stringify(texts.translation),
    Number(Boolean(stale)),
    Number(Boolean(noSpeech)),
    pass ?? 1,
    completed ? STAMP : null,
  );
}

beforeEach(async () => {
  ({ platform, env, mailbox } = await openEnv());
});

afterEach(async () => {
  await platform?.dispose();
});

test("every route refuses a missing or wrong credential, and nothing else is served", async () => {
  const a = await enroll(env, mailbox, "a@example.invalid");
  const b = await enroll(env, mailbox, "b@example.invalid");
  await stored("SE0001", a.code, b.code);
  await env.AUDIO.put("tracks/S0001/SE0001/T0001/normalised.flac", "synthetic track");
  for (const path of ["/export", "/export/SE0001", "/export/SE0001/T0001.flac"]) {
    for (const authorization of [
      undefined,
      "",
      "Bearer wrong",
      "Bearer " + token + "x",
      "Token " + token,
      token,
    ]) {
      const response = await get(path, authorization);
      assert.equal(response.status, 403, `${path} with ${JSON.stringify(authorization)}`);
      assert.equal(await response.text(), "", "a refusal explains nothing");
      assert.equal(response.headers.get("cache-control"), "no-store");
    }
    const response = await authed(path);
    assert.equal(response.status, 200, path);
    assert.equal(response.headers.get("cache-control"), "no-store");
  }
  // Without a configured credential the Worker serves nothing, whatever is sent.
  const unconfigured = await exporter.fetch(
    new Request(origin + "/export", { headers: { authorization: bearer } }),
    { ...bindings(), EXPORT_TOKEN: undefined },
  );
  assert.equal(unconfigured.status, 403);
  // Only the three routes, by GET: no other path, no object key and no upload of the site's own.
  for (const path of [
    "/",
    "/export/",
    "/export/SE1",
    "/export/SE0001/",
    "/export/SE0001/T0001.wav",
    "/export/SE0001/normalised.flac",
    "/export/SE0001/T0001/original.wav",
    "/export/../SE0001",
    "/export/SE0001/..%2F..%2FS0002",
    "/audio/SE0001/T0001.flac",
    "/tracks/S0001/SE0001/T0001/normalised.flac",
  ]) {
    const response = await authed(path);
    assert.equal(response.status, 404, path);
    assert.equal(await response.text(), "", path);
  }
  for (const method of ["POST", "PUT", "DELETE", "HEAD"]) {
    const response = await exporter.fetch(
      new Request(origin + "/export", { method, headers: { authorization: bearer } }),
      bindings(),
    );
    assert.equal(response.status, 404, method);
  }
});

test("a session's export carries its room, its tracks and the current text of each segment", async () => {
  const a = await enroll(env, mailbox, "a@example.invalid");
  const b = await enroll(env, mailbox, "b@example.invalid");
  await stored("SE0001", a.code, b.code);
  // SG0001: a first pass, then a second one that marked both texts reviewed.
  await task("SE0001", "SG0001", "T0001", 0.5, 1.5);
  await version("SE0001", "SG0001", 1, {
    reviewer: "R0007",
    pass: 1,
    texts: { transcript: DRAFT, translation: UNREVIEWED },
    completed: true,
  });
  await version("SE0001", "SG0001", 2, {
    reviewer: "R0009",
    pass: 2,
    texts: { transcript: REVIEWED, translation: REVIEWED },
    completed: true,
  });
  // SG0002: finished by one reviewer, so both texts are still unreviewed.
  await task("SE0001", "SG0002", "T0002", 2.0, 3.0);
  await version("SE0001", "SG0002", 1, {
    reviewer: "R0007",
    pass: 1,
    texts: { transcript: UNREVIEWED, translation: UNREVIEWED },
    completed: true,
  });
  // SG0003: marked as holding no usable speech.
  await task("SE0001", "SG0003", "T0001", 4.0, 5.0);
  await version("SE0001", "SG0003", 1, {
    reviewer: "R0007",
    pass: 1,
    texts: {},
    completed: true,
    noSpeech: true,
  });
  // SG0004: a model draft nobody has accepted.
  await task("SE0001", "SG0004", "T0002", 6.0, 7.0);
  await version("SE0001", "SG0004", 1, { texts: { transcript: DRAFT, translation: DRAFT } });
  // SG0005: saved, but not marked done.
  await task("SE0001", "SG0005", "T0001", 8.0, 9.0);
  await version("SE0001", "SG0005", 1, {
    reviewer: "R0007",
    pass: 1,
    texts: { transcript: UNREVIEWED, translation: UNREVIEWED },
  });

  const response = await authed("/export/SE0001");
  assert.equal(response.status, 200);
  assert.equal(response.headers.get("content-type"), "application/json");
  const served = await response.json();
  assert.deepEqual(served, {
    id: "SE0001",
    split: "train",
    speaker_a: "S0001",
    speaker_b: "S0002",
    card: FILL.card,
    card_fill: FILL,
    clock_zero: ZERO,
    tracks: TRACKS,
    segments: [
      {
        id: "SG0001",
        track: "T0001",
        language: "en",
        start: 0.5,
        end: 1.5,
        completed_at: STAMP,
        no_speech: 0,
        translation_stale: 0,
        transcript: REVIEWED,
        translation: REVIEWED,
      },
      {
        id: "SG0002",
        track: "T0002",
        language: "es",
        start: 2.0,
        end: 3.0,
        completed_at: STAMP,
        no_speech: 0,
        translation_stale: 0,
        transcript: UNREVIEWED,
        translation: UNREVIEWED,
      },
      {
        id: "SG0003",
        track: "T0001",
        language: "en",
        start: 4.0,
        end: 5.0,
        completed_at: STAMP,
        no_speech: 1,
        translation_stale: 0,
        transcript: null,
        translation: null,
      },
      {
        id: "SG0004",
        track: "T0002",
        language: "es",
        start: 6.0,
        end: 7.0,
        completed_at: null,
        no_speech: 0,
        translation_stale: 0,
        transcript: DRAFT,
        translation: DRAFT,
      },
      {
        id: "SG0005",
        track: "T0001",
        language: "en",
        start: 8.0,
        end: 9.0,
        completed_at: null,
        no_speech: 0,
        translation_stale: 0,
        transcript: UNREVIEWED,
        translation: UNREVIEWED,
      },
    ],
  });
  // Nothing of the identity database, and no column of the site's own, is in what is served.
  const { id: account } = await env.IDENTITY.prepare("SELECT id FROM accounts WHERE email=?")
    .bind("a@example.invalid")
    .first();
  const index = await (await authed("/export")).json();
  assert.deepEqual(
    index.sessions,
    [{ id: "SE0001", speaker_a: "S0001", speaker_b: "S0002" }],
  );
  for (const text of [JSON.stringify(index), JSON.stringify(served)]) {
    for (const value of ["@example.invalid", account, "object_key", "original.wav", "attempt-", "saved_at"]) {
      assert.ok(!text.includes(value), `the export holds ${value}`);
    }
  }
});

test("the audio route serves a track only while its session is exportable, on each request", async () => {
  const a = await enroll(env, mailbox, "a@example.invalid");
  const b = await enroll(env, mailbox, "b@example.invalid");
  const c = await enroll(env, mailbox, "c@example.invalid");
  await stored("SE0001", a.code, b.code);
  const own = new Uint8Array([1, 2, 3, 4]);
  const partner = new Uint8Array([5, 6, 7, 8, 9]);
  await env.AUDIO.put("tracks/S0001/SE0001/T0001/normalised.flac", own);
  await env.AUDIO.put("tracks/S0002/SE0001/T0002/normalised.flac", partner);
  // The upload the recorder made is never served, nor is anything under another key.
  await env.AUDIO.put("tracks/S0001/SE0001/" + randomUUID() + "/original.wav", "an upload");

  for (const [track, bytes] of [
    ["T0001", own],
    ["T0002", partner],
  ]) {
    const response = await authed(`/export/SE0001/${track}.flac`);
    assert.equal(response.status, 200);
    assert.equal(response.headers.get("content-type"), "audio/flac");
    assert.equal(response.headers.get("content-length"), String(bytes.length));
    assert.equal(response.headers.get("cache-control"), "no-store");
    assert.deepEqual(new Uint8Array(await response.arrayBuffer()), bytes);
  }
  for (const path of ["/export/SE0001/T0009.flac", "/export/SE0009/T0001.flac"]) {
    const response = await authed(path);
    assert.equal(response.status, 404, path);
    assert.equal(await response.text(), "", path);
  }
  // A session whose normalised track is not in storage.
  await stored("SE0002", b.code, a.code);
  assert.equal((await authed("/export/SE0002/T0001.flac")).status, 404);

  // A speaker withdraws after the import: the audio is still in storage, and still not served.
  await stored("SE0003", a.code, c.code);
  const withdrawnKey = "tracks/S0003/SE0003/T0002/normalised.flac";
  await env.AUDIO.put(withdrawnKey, "still stored");
  assert.equal((await authed("/export/SE0003/T0002.flac")).status, 200);
  await run("INSERT INTO withdrawals(code) VALUES (?)", c.code);
  assert.ok(await env.AUDIO.head(withdrawnKey), "the deletion job has not run yet");
  assert.equal((await authed("/export/SE0003/T0002.flac")).status, 404);
  assert.equal((await authed("/export/SE0003")).status, 404);
  const index = await (await authed("/export")).json();
  assert.deepEqual(
    index.sessions.map(({ id }) => id),
    ["SE0001", "SE0002"],
  );
  assert.deepEqual(
    index.speakers.map(({ code }) => code),
    [a.code, b.code],
  );

  // A session between speakers in different splits could never be released.
  await stored("SE0004", a.code, c.code);
  await run("UPDATE speakers SET split='dev' WHERE code=?", c.code);
  await run("DELETE FROM withdrawals WHERE code=?", c.code);
  await env.AUDIO.put("tracks/S0003/SE0004/T0002/normalised.flac", "still stored");
  assert.equal((await authed("/export/SE0004/T0002.flac")).status, 404);
  assert.equal((await authed("/export/SE0004")).status, 404);
  // A speaker who is not eligible for release, here a minor, takes the session out the same way.
  await run("UPDATE speakers SET split='train', age_band='under-18' WHERE code=?", c.code);
  assert.equal((await authed("/export/SE0004")).status, 404);
});

test("a session without a room or with unfinished tracks is served as it stands", async () => {
  const a = await enroll(env, mailbox, "a@example.invalid");
  const b = await enroll(env, mailbox, "b@example.invalid");
  await registerSession(env, "SE0001", a.code, b.code);
  assert.deepEqual(await (await authed("/export/SE0001")).json(), {
    id: "SE0001",
    split: "train",
    speaker_a: "S0001",
    speaker_b: "S0002",
    card: null,
    card_fill: null,
    clock_zero: null,
    tracks: [],
    segments: [],
  });
  await stored("SE0002", a.code, b.code, { clock: null, completed: false });
  const served = await (await authed("/export/SE0002")).json();
  // What assembly needs is missing, and served as that: the command leaves the session out.
  assert.deepEqual(
    served.tracks,
    TRACKS.map((track) => ({ ...track, offset: null, device_class: null, room_noise: null })),
  );
  assert.equal(served.clock_zero, null);
  assert.deepEqual(served.segments, []);
});
