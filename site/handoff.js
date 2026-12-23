// Local operator entry point: write a stored session's two originals and ingest's upload metadata.
import { mkdir, writeFile } from "node:fs/promises";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { getPlatformProxy } from "wrangler";
import { ingestUpload, objectKey } from "./upload.js";

const TRACKS = ["T0001", "T0002"];

export async function handoff(env, session, out) {
  const db = env.DATASET;
  if (!(await db.prepare("SELECT 1 FROM sessions WHERE id=?").bind(session).first())) {
    throw Error("Unknown session");
  }
  const withdrawn = `SELECT 1 FROM sessions WHERE id=?
    AND EXISTS (SELECT 1 FROM withdrawals WHERE code IN (speaker_a, speaker_b))`;
  if (await db.prepare(withdrawn).bind(session).first()) {
    throw Error("A speaker of this session has withdrawn, so it stays private");
  }
  const { results } = await db.prepare("SELECT * FROM tracks WHERE session=? ORDER BY id")
    .bind(session)
    .all();
  const missing = TRACKS.filter(
    (id) => !results.some((row) => row.id === id && row.completed_at !== null),
  );
  if (missing.length) throw Error(`Not stored yet: ${missing.join(", ")}`);
  await mkdir(out, { recursive: true });

  const files = [];
  for (const row of results) {
    const key = objectKey(row.speaker, row.session, row.id, row.container);
    const object = await env.AUDIO.get(key);
    if (!object || object.size !== JSON.parse(row.receipt).size) {
      throw Error(`${row.id} is missing from storage`);
    }
    // A withdrawal while the originals were read keeps the session private.
    if (await db.prepare(withdrawn).bind(session).first()) {
      throw Error("A speaker of this session has withdrawn, so it stays private");
    }
    const name = `${row.id}.${row.container}`;
    await writeFile(resolve(out, name), new Uint8Array(await object.arrayBuffer()));
    files.push(name);
  }
  const manifest = resolve(out, "upload.json");
  await writeFile(manifest, JSON.stringify(ingestUpload(session, results), null, 2) + "\n");
  return { manifest, files };
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  const [session, out, configPath = "wrangler.contributors.jsonc"] = process.argv.slice(2);
  if (!/^SE\d{4}$/.test(session || "") || !out || process.argv.length > 5) {
    throw Error("Usage: node handoff.js <session> <directory> [wrangler-config]");
  }
  const platform = await getPlatformProxy({ configPath });
  try {
    const { manifest, files } = await handoff(platform.env, session, out);
    console.log(`Handoff written: ${manifest} (${files.join(", ")})`);
  } finally {
    await platform.dispose();
  }
}
