// Drive the site the way one session is paired, recorded, imported and reviewed, then serve the
// export Worker over HTTP on this machine. tests/release/test_assemble.py calls it with a plan and
// assembles a release from what it serves; it ends when its standard input closes.
import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { readFile } from "node:fs/promises";
import { createServer } from "node:http";
import contributor from "../contributor.js";
import exporter from "../export.js";
import { importSession } from "../import.js";
import { decide, payout, setRate } from "../payout.js";
import { pair } from "../pair.js";
import { reviewSave } from "../review.js";
import { enroll, openEnv, recorder, request, storeTrack } from "./support.js";

const [planPath] = process.argv.slice(2);
if (!planPath) throw Error("Usage: node assemble-fixture.js <plan.json>");
const plan = JSON.parse(await readFile(planPath, "utf8"));
const { platform, env, mailbox } = await openEnv();
// Every finished segment returns for a second pass, so a reviewed one can be made for each state.
env.SECOND_PASS_RATE = "1";

const run = (sql, ...values) => env.DATASET.prepare(sql).bind(...values).run();

// What a reviewer saves on a segment, as the review page sends it.
async function save(session, segment, reviewer, action) {
  const texts = {
    transcript: `Synthetic transcript ${segment}.`,
    translation: `Transcripción sintética ${segment}.`,
  };
  const version = await env.DATASET.prepare(
    "SELECT COALESCE(MAX(version),0) AS version FROM review_versions WHERE session=? AND segment=?",
  )
    .bind(session, segment)
    .first("version");
  const response = await reviewSave(
    env,
    `/review/${session}/${segment}`,
    new URLSearchParams({
      key: randomUUID(),
      version: String(version),
      action,
      transcript: action === "no-speech" ? "" : texts.transcript,
      translation: action === "no-speech" ? "" : texts.translation,
      seconds: "5",
    }),
    { reviewer },
  );
  if (response.status !== 200)
    throw Error(`${segment}: ${reviewer} ${action}: ${response.status} ${await response.text()}`);
}

// How each segment ends up in the review records. "stale" is not reachable from the review page
// once a segment is done, so that flag is set the way a reopened translation leaves it.
const states = {
  reviewed: async (session, segment) => {
    await save(session, segment, "R0007", "done");
    await save(session, segment, "R0009", "done");
  },
  unreviewed: (session, segment) => save(session, segment, "R0007", "done"),
  no_speech: (session, segment) => save(session, segment, "R0007", "no-speech"),
  incomplete: (session, segment) => save(session, segment, "R0007", "save"),
  stale: async (session, segment) => {
    await save(session, segment, "R0007", "done");
    await run(
      "UPDATE review_versions SET translation_stale=1 WHERE session=? AND segment=?",
      session,
      segment,
    );
  },
};

let server;
try {
  // Three contributors: the two of the session, and one who withdraws from a second session.
  const speakers = new Map();
  for (const [code, language] of [["S0001", "en"], ["S0002", "es"], ["S0003", "en"]]) {
    const address = `${code.toLowerCase()}@example.invalid`;
    const { cookie, code: enrolled } = await enroll(env, mailbox, address);
    if (enrolled !== code) throw Error(`Expected speaker ${code}, got ${enrolled}`);
    await run("UPDATE speakers SET first_language=? WHERE code=?", language, code);
    speakers.set(code, cookie);
  }
  const card = { card: plan.card, seed: 3, today: "2026-12-23", allowUnchecked: true };
  const { session } = await pair(env, { a: "S0001", b: "S0002", ...card });

  // The recorder stores each track: its offset on the session clock and the recording conditions.
  for (const track of plan.tracks) {
    const bytes = new Uint8Array(await readFile(`${plan.uploads}/${track.id}.wav`));
    const completion = await storeTrack(recorder(env, speakers.get(track.speaker)), {
      ...track,
      session,
      container: "wav",
      attempt: `attempt-${track.id}`,
      bytes,
    });
    if (completion.status !== 200)
      throw Error(`${track.id}: ${completion.status} ${JSON.stringify(completion.body)}`);
  }
  // The session clock starts when a participant first opens the room, at the wall clock of that
  // moment. The plan's zero is set first, as if the session were recorded then: the room keeps a
  // zero that is already set, so the session keeps its own day whenever this fixture runs.
  await run("UPDATE rooms SET clock_zero=? WHERE session=?", plan.clock_zero, session);
  const page = await contributor.fetch(request(`/room/${session}`, speakers.get("S0001")), env);
  if (page.status !== 200) throw Error(`the room page answered ${page.status}`);
  const { clock_zero: clockZero } = await env.DATASET.prepare(
    "SELECT clock_zero FROM rooms WHERE session=?",
  )
    .bind(session)
    .first();

  await importSession(env, plan.result);
  for (const [segment, state] of Object.entries(plan.segments)) {
    if (!states[state]) throw Error(`Unknown segment state ${state}`);
    await states[state](session, segment);
  }
  // Private payout records for this session, which nothing of a release may carry.
  const month = new Date().toISOString().slice(0, 7);
  const { rate, amount } = plan.payout;
  await setRate(env, { type: "recording", amount: rate, from: "2026-01-01" });
  await decide(env, { status: "accepted", month, contributor: "S0001", type: "recording" });
  const { csv } = await payout(env, month);
  const total = csv
    .split("\r\n")
    .find((line) => line.startsWith(`${month},S0001,direct,s0001@example.invalid,,total,`));
  assert.ok(csv.includes(rate), "Expected the recording rate in the private CSV");
  assert.ok(total?.endsWith(`,${amount},${amount}`), "Expected the earned amount in the private CSV total");

  // A second session whose import is complete and whose speaker then withdraws. Its audio stays in
  // storage until the deletion job runs, as it does while a withdrawal is pending.
  const { code: withdrawn, other: partner } = plan.withdrawn;
  const { session: other } = await pair(env, { a: withdrawn, b: partner, ...card });
  await run("INSERT INTO review_imports(session,fingerprint,ready) VALUES (?,?,'1')", other, "synthetic");
  const audio = await readFile(plan.withdrawn.file);
  for (const { id, language } of plan.tracks) {
    const speaker = id === "T0001" ? withdrawn : partner;
    await run(
      "INSERT INTO review_tracks(session,track,speaker,language) VALUES (?,?,?,?)",
      other,
      id,
      speaker,
      language,
    );
    await env.AUDIO.put(`tracks/${speaker}/${other}/${id}/normalised.flac`, audio);
  }
  await run("INSERT INTO withdrawals(code) VALUES (?)", withdrawn);
  const stored = Boolean(await env.AUDIO.head(`tracks/${withdrawn}/${other}/T0001/normalised.flac`));

  // The export Worker, on this machine, behind the plan's credential.
  server = createServer(async (req, res) => {
    const headers = {};
    if (req.headers.authorization) headers.authorization = req.headers.authorization;
    try {
      const response = await exporter.fetch(
        new Request("http://" + req.headers.host + req.url, { headers }),
        { DATASET: env.DATASET, AUDIO: env.AUDIO, EXPORT_TOKEN: plan.token },
      );
      res.writeHead(response.status, Object.fromEntries(response.headers));
      res.end(Buffer.from(await response.arrayBuffer()));
    } catch (error) {
      res.writeHead(500);
      res.end(String(error));
    }
  });
  await new Promise((ready) => server.listen(0, "127.0.0.1", ready));
  console.log(
    JSON.stringify({
      port: server.address().port,
      token: plan.token,
      session,
      other,
      clock_zero: clockZero,
      stored,
    }),
  );
  await new Promise((closed) => {
    process.stdin.once("end", () => server.close(closed));
    process.stdin.resume();
  });
} catch (error) {
  console.error(error);
  process.exitCode = 1;
} finally {
  server?.close();
  await platform.dispose();
}
