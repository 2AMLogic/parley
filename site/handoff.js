// Local operator entry point: write a stored session's two originals and ingest's upload metadata.
import { mkdir, mkdtemp, readdir, realpath, rename, rm, writeFile } from "node:fs/promises";
import { dirname, join, resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { getPlatformProxy } from "wrangler";
import { ingestUpload } from "./upload.js";

const TRACKS = ["T0001", "T0002"];
const WRITTEN = /^(upload\.json|T000[12]\.[a-z0-9]+)$/;

const unlessMissing = (value) => (error) => {
  if (error.code === "ENOENT") return value;
  throw error;
};

// Put the finished directory in place whole. An earlier handoff there is removed only after that.
async function publish(stage, target) {
  const earlier = `${stage}-earlier`;
  const replaces = await rename(target, earlier).then(() => true, unlessMissing(false));
  try {
    await rename(stage, target);
  } catch (error) {
    if (replaces) await rename(earlier, target);
    throw error;
  }
  if (replaces) await rm(earlier, { recursive: true });
}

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

  const target = await realpath(out).catch(unlessMissing(resolve(out)));
  const present = await readdir(target).catch(unlessMissing([]));
  if (!present.every((name) => WRITTEN.test(name))) {
    throw Error("The directory holds other files. Name a new one, or one an earlier handoff wrote");
  }
  await mkdir(dirname(target), { recursive: true });
  // Only the operator can read this directory, and nothing of a failed handoff stays behind.
  const stage = await mkdtemp(`${target}.partial-`);
  try {
    const files = [];
    for (const row of results) {
      const object = await env.AUDIO.get(row.object_key);
      if (!object || object.size !== JSON.parse(row.receipt).size) {
        throw Error(`${row.id} is missing from storage`);
      }
      const name = `${row.id}.${row.container}`;
      await writeFile(join(stage, name), new Uint8Array(await object.arrayBuffer()));
      files.push(name);
    }
    const metadata = JSON.stringify(ingestUpload(session, results), null, 2) + "\n";
    await writeFile(join(stage, "upload.json"), metadata);
    // A withdrawal while the originals were read keeps the session private.
    if (await db.prepare(withdrawn).bind(session).first()) {
      throw Error("A speaker of this session has withdrawn, so it stays private");
    }
    await publish(stage, target);
    return { manifest: join(target, "upload.json"), files };
  } finally {
    await rm(stage, { recursive: true, force: true });
  }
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
