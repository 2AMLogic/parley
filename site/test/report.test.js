import assert from "node:assert/strict";
import { beforeEach, afterEach, test } from "node:test";
import { getPlatformProxy } from "wrangler";
import { edits, normalise, render, report } from "../report.js";
import { withdraw } from "../withdrawal.js";
import { migrate } from "./migrations.js";

let platform, env;
const shape = ({
  reviewer,
  pass,
  type,
  language,
  segments,
  errors,
  reference,
  agreements,
  disagreements,
}) => [reviewer, pass, type, language, segments, errors, reference, agreements, disagreements];
const text = (value, ...provenance) =>
  JSON.stringify({ text: value, provenance, review: { status: "unreviewed" } });

async function version(session, segment, number, reviewer, fields) {
  const { pass = 1, transcript, translation, silent = false, done = true, seconds = 0 } = fields;
  await env.DATASET.prepare(
    `INSERT INTO review_versions(session,segment,version,reviewer,save_key,transcript,translation,
      no_speech,pass,active_seconds,completed_at)
    VALUES (?,?,?,?,?,?,?,?,?,?,CASE WHEN ? THEN unixepoch() END)`,
  )
    .bind(
      session,
      segment,
      number,
      reviewer,
      // Only a person's save has a key.
      reviewer && `${session}-${segment}-${number}`,
      transcript ?? null,
      translation ?? null,
      Number(silent),
      pass,
      seconds,
      done,
    )
    .run();
}

beforeEach(async () => {
  platform = await getPlatformProxy({ configPath: "wrangler.contributors.jsonc", persist: false });
  env = platform.env;
  await migrate(env);
  for (const code of ["S0001", "S0002", "S0003", "S0004"])
    await env.DATASET.prepare(
      "INSERT INTO speakers(code,first_language,region,age_band) VALUES (?,'en','Test','25-34')",
    )
      .bind(code)
      .run();
  // Only the identity database can map these addresses to reviewer codes. The report never reads it.
  for (const email of [
    "one@example.invalid",
    "two@example.invalid",
    "three@example.invalid",
    "four@example.invalid",
  ])
    await env.IDENTITY.prepare("INSERT INTO reviewers(email) VALUES (?)").bind(email).run();
  for (const [session, tracks] of [
    ["SE0001", ["S0001", "S0002"]],
    ["SE0002", ["S0003", "S0004"]],
  ]) {
    await env.DATASET.prepare("INSERT INTO sessions VALUES (?,?,?)")
      .bind(session, ...tracks)
      .run();
    await env.DATASET.prepare("INSERT INTO review_imports VALUES (?, 'fingerprint', 1)").bind(session).run();
    for (const [i, speaker] of tracks.entries())
      await env.DATASET.prepare("INSERT INTO review_tracks VALUES (?,?,?,'en')")
        .bind(session, "T000" + (i + 1), speaker)
        .run();
    // The second track is Spanish in every session.
    await env.DATASET.prepare("UPDATE review_tracks SET language='es' WHERE session=? AND track='T0002'")
      .bind(session)
      .run();
    for (const segment of session === "SE0001"
      ? ["SG0001", "SG0002", "SG0003", "SG0004", "SG0005", "SG0006"]
      : ["SG0001"])
      await env.DATASET.prepare("INSERT INTO review_tasks VALUES (?,?,?,0.25,3.75)")
        .bind(session, segment, segment === "SG0002" || segment === "SG0004" ? "T0002" : "T0001")
        .run();
  }
});

afterEach(async () => {
  await platform?.dispose();
});

const fixture = async () => {
  // English: the first pass kept a filler the second pass dropped. The translations match.
  await version("SE0001", "SG0001", 1, "R0001", {
    transcript: text("Hello there, um, how are you?", "human:R0001"),
    translation: text("Hola, ¿cómo estás?", "human:R0001"),
    seconds: 100,
  });
  await version("SE0001", "SG0001", 2, "R0003", {
    pass: 2,
    transcript: text("Hello there how are you", "human:R0001", "human:R0003"),
    translation: text("Hola ¿cómo estás?", "human:R0001"),
    seconds: 30,
  });
  // Spanish: accents differ. Another reviewer wrote the first translation.
  await version("SE0001", "SG0002", 1, "R0001", {
    transcript: text("Que tal, señor Lopez!", "human:R0001"),
    translation: text("Good morning", "human:R0002"),
    seconds: 50,
  });
  await version("SE0001", "SG0002", 2, "R0003", {
    pass: 2,
    transcript: text("Qué tal señor López", "human:R0001", "human:R0003"),
    translation: text("Good morning, sir", "human:R0003"),
    seconds: 40,
  });
  // Only the first pass found no usable speech.
  await version("SE0001", "SG0003", 1, "R0001", { silent: true });
  await version("SE0001", "SG0003", 2, "R0003", {
    pass: 2,
    transcript: text("placeholder", "human:R0003"),
    translation: text("texto", "human:R0003"),
  });
  // Both passes found no usable speech.
  await version("SE0001", "SG0004", 1, "R0002", { silent: true });
  await version("SE0001", "SG0004", 2, "R0003", { pass: 2, silent: true });
  // A second pass that reopens a finished one adds nothing to compare.
  await version("SE0001", "SG0004", 3, "R0003", {
    pass: 2,
    transcript: text("late text", "human:R0003"),
    translation: text("texto tardío", "human:R0003"),
    done: false,
  });
  // A first pass that no second reviewer has taken yet.
  await version("SE0001", "SG0005", 1, "R0004", {
    transcript: text("placeholder", "human:R0004"),
    translation: text("texto", "human:R0004"),
  });
  // A model draft nobody has opened yet. It has no reviewer, so it has no row in any table.
  await version("SE0001", "SG0006", 1, null, {
    transcript: text("placeholder", "model:parley-test@0.1.0"),
    translation: text("texto", "model:parley-test@0.1.0"),
    done: false,
  });
  // Another session, whose speaker later withdraws.
  await version("SE0002", "SG0001", 1, "R0002", {
    transcript: text("Good afternoon", "human:R0002"),
    translation: text("Buenas tardes", "human:R0002"),
  });
  await version("SE0002", "SG0001", 2, "R0003", {
    pass: 2,
    transcript: text("Good evening", "human:R0002", "human:R0003"),
    translation: text("Buenas noches", "human:R0002", "human:R0003"),
    seconds: 10,
  });
};

test("texts are normalised and edit counts are hand-checked", () => {
  assert.equal(normalise("¿Qué tal, Señor López?"), "qué tal señor lópez");
  assert.equal(normalise("It's 5 € — ok…"), "its 5 ok");
  assert.equal(normalise("  CANapé\n\nMÁS  "), "canapé más");
  assert.deepEqual(edits(["a", "b", "c"], ["a", "x"]), [1, 1, 0]);
  assert.deepEqual(edits(["a"], ["a", "b", "c"]), [0, 0, 2]);
  assert.deepEqual(edits(["a", "b"], []), [0, 2, 0]);
  assert.deepEqual(edits([], []), [0, 0, 0]);
});

test("scores aggregate per reviewer, pass, task and language, and missing comparisons are no data", async () => {
  await fixture();
  const { counts, time, agreement } = await report(env.DATASET);
  assert.deepEqual(
    counts.map(({ reviewer, type, language, tasks }) => [reviewer, type, language, tasks]),
    [
      ["R0001", "no_speech", "en", 1],
      ["R0001", "transcription", "en", 1],
      ["R0001", "transcription", "es", 1],
      ["R0001", "translation", "es", 1],
      ["R0002", "no_speech", "es", 1],
      ["R0002", "transcription", "en", 1],
      ["R0002", "translation", "en", 1],
      ["R0002", "translation", "es", 1],
      ["R0003", "second_pass", "en", 3],
      ["R0003", "second_pass", "es", 2],
      ["R0004", "transcription", "en", 1],
      ["R0004", "translation", "es", 1],
    ],
  );
  assert.deepEqual(
    time.map(({ reviewer, pass, seconds }) => [reviewer, pass, seconds]),
    [
      ["R0001", 1, 150],
      ["R0002", 1, 0],
      ["R0003", 2, 80],
      ["R0004", 1, 0],
    ],
  );
  assert.deepEqual(agreement.map(shape), [
    // A disagreement on usable speech is counted apart, with no text to score.
    ["R0001", 1, "no_speech", "en", 0, 0, 0, 0, 1],
    ["R0001", 1, "transcription", "en", 1, 1, 5, 0, 0],
    ["R0001", 1, "transcription", "es", 1, 2, 4, 0, 0],
    ["R0001", 1, "translation", "es", 1, 0, 15, 0, 0],
    ["R0002", 1, "no_speech", "es", 0, 0, 0, 1, 0],
    ["R0002", 1, "transcription", "en", 1, 1, 2, 0, 0],
    ["R0002", 1, "translation", "en", 1, 4, 16, 0, 0],
    ["R0002", 1, "translation", "es", 1, 4, 13, 0, 0],
    ["R0003", 2, "no_speech", "en", 0, 0, 0, 0, 1],
    ["R0003", 2, "no_speech", "es", 0, 0, 0, 1, 0],
    // Errors and reference lengths are summed over the segments before dividing.
    ["R0003", 2, "transcription", "en", 2, 2, 7, 0, 0],
    ["R0003", 2, "transcription", "es", 1, 2, 4, 0, 0],
    ["R0003", 2, "translation", "en", 1, 4, 16, 0, 0],
    ["R0003", 2, "translation", "es", 2, 4, 28, 0, 0],
    // Work that no second pass has compared yet.
    ["R0004", 1, "transcription", "en", 0, 0, 0, 0, 0],
    ["R0004", 1, "translation", "es", 0, 0, 0, 0, 0],
  ]);
});

test("the report prints codes and scores, no data for nothing compared, and no email", async () => {
  await fixture();
  const result = await report(env.DATASET);
  const output = render(result);
  const lines = [
    /R0001\s+first\s+transcription\s+en\s+1\s+word error rate 20\.0 % \(1 error in 5 words\)/,
    /R0001\s+first\s+transcription\s+es\s+1\s+word error rate 50\.0 % \(2 errors in 4 words\)/,
    /R0001\s+first\s+translation\s+es\s+1\s+character similarity 100\.0 % \(0 edits in 15 characters\)/,
    /R0002\s+first\s+translation\s+en\s+1\s+character similarity 75\.0 % \(4 edits in 16 characters\)/,
    /R0003\s+second\s+transcription\s+en\s+2\s+word error rate 28\.6 % \(2 errors in 7 words\)/,
    /R0003\s+second\s+translation\s+es\s+2\s+character similarity 85\.7 % \(4 edits in 28 characters\)/,
    /R0001\s+first\s+no usable speech\s+en\s+1\s+0 agreements, 1 disagreement/,
    /R0002\s+first\s+no usable speech\s+es\s+1\s+1 agreement, 0 disagreements/,
    // Work that no second pass has compared yet is no data, not a perfect score.
    /R0004\s+first\s+transcription\s+en\s+0\s+no data/,
    /R0004\s+first\s+translation\s+es\s+0\s+no data/,
    /R0001\s+first\s+0:02:30/,
    /R0003\s+second\s+0:01:20/,
    /R0003\s+second pass\s+en\s+3/,
    /R0003\s+second\s+no usable speech\s+es\s+1\s+1 agreement, 0 disagreements/,
  ];
  for (const line of lines) assert.match(output, line);
  assert.doesNotMatch(output, /R0004\s+first\s+no usable speech/);
  assert.doesNotMatch(output, /@/);
  assert.doesNotMatch(JSON.stringify(result), /@/);
});

test("a withdrawal leaves the counts and time alone and takes the session out of the agreement", async () => {
  await fixture();
  const before = await report(env.DATASET);
  await withdraw(env, "S0003");
  const after = await report(env.DATASET);
  assert.deepEqual(after.counts, before.counts);
  assert.deepEqual(after.time, before.time);
  assert.deepEqual(after.agreement.map(shape), [
    ["R0001", 1, "no_speech", "en", 0, 0, 0, 0, 1],
    ["R0001", 1, "transcription", "en", 1, 1, 5, 0, 0],
    ["R0001", 1, "transcription", "es", 1, 2, 4, 0, 0],
    ["R0001", 1, "translation", "es", 1, 0, 15, 0, 0],
    ["R0002", 1, "no_speech", "es", 0, 0, 0, 1, 0],
    // The withdrawn session's work is still counted, but nothing of it is compared.
    ["R0002", 1, "transcription", "en", 0, 0, 0, 0, 0],
    ["R0002", 1, "translation", "en", 1, 4, 16, 0, 0],
    ["R0002", 1, "translation", "es", 0, 0, 0, 0, 0],
    ["R0003", 2, "no_speech", "en", 0, 0, 0, 0, 1],
    ["R0003", 2, "no_speech", "es", 0, 0, 0, 1, 0],
    ["R0003", 2, "transcription", "en", 1, 1, 5, 0, 0],
    ["R0003", 2, "transcription", "es", 1, 2, 4, 0, 0],
    ["R0003", 2, "translation", "en", 1, 4, 16, 0, 0],
    ["R0003", 2, "translation", "es", 1, 0, 15, 0, 0],
    ["R0004", 1, "transcription", "en", 0, 0, 0, 0, 0],
    ["R0004", 1, "translation", "es", 0, 0, 0, 0, 0],
  ]);
  const output = render(after);
  assert.match(output, /R0002\s+first\s+transcription\s+en\s+0\s+no data/);
  assert.match(output, /R0002\s+first\s+translation\s+en\s+1\s+character similarity 75\.0 %/);
});
