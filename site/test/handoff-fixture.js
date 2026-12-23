// Drive the storage path the way a recorder does for a plan of tracks, then write the ingest
// handoff. tests/ingest/test_handoff.py calls it and reads what it wrote with ingest's reader.
import { readFile } from "node:fs/promises";
import { handoff } from "../handoff.js";
import { enroll, openEnv, recorder, registerSession, storeTrack } from "./support.js";

const [planPath, out] = process.argv.slice(2);
if (!planPath || !out) throw Error("Usage: node handoff-fixture.js <plan.json> <directory>");
const plan = JSON.parse(await readFile(planPath, "utf8"));
const { platform, env, mailbox } = await openEnv();
try {
  const speakers = new Map();
  for (const { speaker } of plan.tracks) {
    const enrolled = await enroll(env, mailbox, `${speaker.toLowerCase()}@example.invalid`);
    if (enrolled.code !== speaker) throw Error(`Expected speaker ${speaker}, got ${enrolled.code}`);
    speakers.set(speaker, enrolled);
  }
  await registerSession(env, plan.session, plan.tracks[0].speaker, plan.tracks[1].speaker);

  const stored = [];
  for (const recording of plan.tracks) {
    const client = recorder(env, speakers.get(recording.speaker).cookie);
    const send = client.part;
    const parts = { sent: 0 };
    client.part = (...args) => {
      parts.sent += 1;
      return send(...args);
    };
    const bytes = new Uint8Array(await readFile(recording.file));
    const result = await storeTrack(client, { ...recording, session: plan.session, bytes });
    if (result.status !== 200) throw Error(`${recording.id}: ${JSON.stringify(result.body)}`);
    stored.push({ id: recording.id, parts: parts.sent, receipt: result.body });
  }
  const { manifest, files } = await handoff(env, plan.session, out);
  console.log(JSON.stringify({ manifest, files, stored }));
} finally {
  await platform.dispose();
}
