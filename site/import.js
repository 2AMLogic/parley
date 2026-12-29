// Local operator entry point. Only this process reads the ingest store.
import { createHash } from "node:crypto";
import { openAsBlob } from "node:fs";
import { readFile } from "node:fs/promises";
import { basename, dirname, resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { getPlatformProxy } from "wrangler";

function requireInput(ok, message) {
  if (!ok) throw new Error(message);
}

async function readSession(path) {
  const { ingest_version, session, tracks, segments } = JSON.parse(await readFile(path, "utf8"));
  requireInput(
    ingest_version === 1 && /^SE\d{4}$/.test(session) && basename(path) === session + ".json",
    "Expected a version 1 ingest result named for its session",
  );
  requireInput(
    Array.isArray(tracks) &&
      tracks.length === 2 &&
      tracks[0].speaker !== tracks[1].speaker &&
      tracks[0].id !== tracks[1].id,
    "Expected two different tracks and speakers",
  );
  const files = [];
  // The measured length of each original, which payouts use. It is not part of the fingerprint,
  // so importing a session again records it for a session imported before it was kept.
  const measured = [];
  for (const { id, speaker, language, audio, codec, sample_rate, channels, duration, original } of tracks) {
    requireInput(
      /^T\d{4}$/.test(id) &&
        /^S\d{4}$/.test(speaker) &&
        ["en", "es"].includes(language) &&
        audio === `audio/${session}/${id}/normalised.flac` &&
        codec === "flac" &&
        sample_rate === 16000 &&
        channels === 1 &&
        Number.isFinite(duration) &&
        duration > 0,
      "Invalid normalised track metadata",
    );
    if (original?.duration !== undefined) {
      requireInput(Number.isFinite(original.duration) && original.duration > 0, "Invalid original duration");
      measured.push({ id, speaker, seconds: original.duration });
    }
    const blob = await openAsBlob(resolve(dirname(path), "..", audio));
    requireInput(blob.size > 0, "Empty normalised track");
    const hash = createHash("sha256");
    for await (const chunk of blob.stream()) hash.update(chunk);
    files.push({ id, speaker, language, duration, digest: hash.digest("hex"), blob });
  }
  requireInput(Array.isArray(segments) && segments.length <= 9999, "Invalid segment list");
  const ids = new Set();
  const tasks = segments.map(({ id, track, speaker, language, start, end }) => {
    const file = files.find((f) => f.id === track);
    requireInput(
      /^SG\d{4}$/.test(id) &&
        !ids.has(id) &&
        file &&
        file.speaker === speaker &&
        file.language === language &&
        Number.isFinite(start) &&
        Number.isFinite(end) &&
        start >= 0 &&
        end > start &&
        end <= file.duration,
      "Invalid segment " + id,
    );
    ids.add(id);
    return { id, track, start, end };
  });
  const metadata = [files.map(({ blob, ...fields }) => fields), tasks];
  const fingerprint = createHash("sha256").update(JSON.stringify(metadata)).digest("hex");
  return { session, files, tasks, fingerprint, measured };
}

export async function importSession(env, path) {
  const { session, files, tasks, fingerprint, measured } = await readSession(path);
  const db = env.DATASET;
  const [a, b] = files.map((f) => f.speaker);
  const registeredPair = "SELECT 1 FROM sessions WHERE id=? AND speaker_a IN (?,?) AND speaker_b IN (?,?)";
  const eligible = `${registeredPair}
    AND NOT EXISTS (SELECT 1 FROM withdrawals WHERE code IN (speaker_a,speaker_b))`;
  const pair = [session, a, b, a, b];
  const key = (f) => `tracks/${f.speaker}/${session}/${f.id}/normalised.flac`;
  const [, , imported] = await db.batch([
    db
      .prepare(
        `INSERT INTO sessions(id,speaker_a,speaker_b) SELECT ?,?,?
      WHERE (SELECT count(*) FROM speakers WHERE code IN (?,?))=2
      AND NOT EXISTS (SELECT 1 FROM withdrawals WHERE code IN (?,?))
      ON CONFLICT(id) DO NOTHING`,
      )
      .bind(session, a, b, a, b, a, b),
    db
      .prepare(
        `INSERT INTO review_imports(session,fingerprint) SELECT ?,? WHERE EXISTS (${eligible})
      ON CONFLICT(session) DO NOTHING`,
      )
      .bind(session, fingerprint, ...pair),
    db
      .prepare(`SELECT fingerprint,ready,EXISTS (${eligible}) AS eligible FROM review_imports WHERE session=?`)
      .bind(...pair, session),
    // Keep measurements for the registered pair even if a withdrawal prevents review.
    // Check the pair and the reservation in the same batch that claims the import.
    ...measured.map(({ id, speaker, seconds }) =>
      db
        .prepare(
          `INSERT INTO track_measurements(session,track,seconds)
      SELECT session,id,? FROM tracks
      WHERE session=? AND id=? AND speaker=? AND completed_at IS NOT NULL
        AND EXISTS (${registeredPair})
        AND NOT EXISTS (SELECT 1 FROM review_imports WHERE session=tracks.session AND fingerprint<>?)
      ON CONFLICT(session,track) DO NOTHING`,
        )
        .bind(seconds, session, id, speaker, ...pair, fingerprint),
    ),
  ]);
  const claim = imported.results[0];

  async function discardIneligibleTracks() {
    // Another writer may have published this import while our upload was in flight.
    // Preserve the other speaker's published track. Discard both if still unpublished.
    const { results: withdrawn } = await db
      .prepare(
        `SELECT w.code, i.ready FROM review_imports i CROSS JOIN withdrawals w
         WHERE i.session=? AND w.code IN (?,?)`,
      )
      .bind(session, a, b)
      .all();
    if (!withdrawn.length) return;
    const discard = withdrawn[0].ready
      ? files.filter((file) => withdrawn.some((w) => w.code === file.speaker))
      : files;
    try {
      await env.AUDIO.delete(discard.map(key));
    } catch (error) {
      // The withdrawal may already have finished. Let the scheduled worker retry
      // the speaker prefixes, even if an older cleanup pass is still completing.
      await db
        .prepare(
          `UPDATE withdrawals SET completed_at=NULL, cleanup_generation=cleanup_generation+1
           WHERE code IN (?,?)`,
        )
        .bind(a, b)
        .run();
      throw error;
    }
  }

  if (!claim?.eligible) {
    if (claim?.fingerprint === fingerprint) await discardIneligibleTracks();
    throw new Error("Unknown, withdrawn or mismatched session speakers");
  }
  requireInput(
    claim.fingerprint === fingerprint,
    "Different audio or segments already reserved for this session",
  );
  if (claim.ready) return;

  async function checkSpeakers() {
    const allowed = await db.prepare(eligible).bind(...pair).first();
    if (allowed) return;
    await discardIneligibleTracks();
    throw new Error("Speaker withdrew during import");
  }

  for (const file of files) {
    await checkSpeakers();
    try {
      await env.AUDIO.put(key(file), file.blob, { httpMetadata: { contentType: "audio/flac" } });
    } finally {
      await checkSpeakers();
    }
    await db
      .prepare(
        `INSERT INTO review_tracks(session,track,speaker,language) VALUES (?,?,?,?)
      ON CONFLICT(session,track) DO NOTHING`,
      )
      .bind(session, file.id, file.speaker, file.language)
      .run();
  }
  // Bound each batch. Partial rows are invisible until finalization and safe to replay.
  for (let i = 0; i < tasks.length; i += 100) {
    await db.batch(
      tasks.slice(i, i + 100).map((t) =>
        db
          .prepare(
            `INSERT INTO review_tasks(session,segment,track,start,end) VALUES (?,?,?,?,?)
       ON CONFLICT(session,segment) DO NOTHING`,
          )
          .bind(session, t.id, t.track, t.start, t.end),
      ),
    );
  }
  await db
    .prepare(`UPDATE review_imports SET ready=1 WHERE session=? AND EXISTS (${eligible})`)
    .bind(session, ...pair)
    .run();
  await checkSpeakers();
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  const [path, configPath = "wrangler.contributors.jsonc"] = process.argv.slice(2);
  if (!path || process.argv.length > 4)
    throw Error("Usage: node import.js <store>/ingest/SEnnnn.json [wrangler-config]");
  const platform = await getPlatformProxy({ configPath });
  try {
    await importSession(platform.env, path);
    console.log("Review import complete:", basename(path));
  } finally {
    await platform.dispose();
  }
}
