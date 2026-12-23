// Private track storage for the recorder. A track goes to the AUDIO bucket in parts, one per
// request, and is assembled into one original under the speaker's prefix. site/README.md,
// "Recorder and storage contract", documents the three routes.

export const PART_BYTES = 8 * 1024 * 1024; // R2 keeps every part but the last at 5 MiB or more
const ROUTE = /^\/track\/(SE\d{4})\/(start|part|complete)$/;
const METHOD = { start: "POST", part: "PUT", complete: "POST" };
const TYPE = {
  start: "application/json",
  part: "application/octet-stream",
  complete: "application/json",
};
const ATTEMPT = /^[A-Za-z0-9_-]{8,64}$/;
const LANGUAGES = ["en", "es"];
const CONTAINERS = {
  wav: "audio/wav",
  flac: "audio/flac",
  ogg: "audio/ogg",
  oga: "audio/ogg",
  opus: "audio/ogg",
  mp3: "audio/mpeg",
  aiff: "audio/aiff",
  aif: "audio/aiff",
};
// R2 error codes. After the last three the stored parts can never become the original: the
// upload is gone, a part does not match what was recorded, or a part is too small.
const NO_SUCH_UPLOAD = "10024";
const UNUSABLE = new Set([NO_SUCH_UPLOAD, "10025", "10011"]);

function reply(data, status = 200) {
  return Response.json(data, {
    status,
    headers: { "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff" },
  });
}

export function objectKey(speaker, session, track, container) {
  return `tracks/${speaker}/${session}/${track}/original.${container}`;
}

const trackRow = (db, session, track) =>
  db.prepare("SELECT * FROM tracks WHERE session=? AND id=?").bind(session, track).first();

async function storedParts(db, session, track) {
  const { results } = await db
    .prepare(
      "SELECT position, size, etag FROM track_parts WHERE session=? AND track=? ORDER BY position",
    )
    .bind(session, track)
    .all();
  return results;
}

// How much of the track is in storage, and whether its end has arrived: a part shorter than
// the others is the last one.
function progress(parts) {
  const last = parts.at(-1);
  return {
    received: parts.reduce((sum, { size }) => sum + size, 0),
    sealed: Boolean(last && last.size < PART_BYTES),
  };
}

const withdrawn = (db, speaker) =>
  db.prepare("SELECT 1 FROM withdrawals WHERE code=?").bind(speaker).first();

async function deleteRows(db, row) {
  await db.batch([
    db.prepare("DELETE FROM track_parts WHERE session=? AND track=?").bind(row.session, row.id),
    db
      .prepare("DELETE FROM tracks WHERE session=? AND id=? AND completed_at IS NULL")
      .bind(row.session, row.id),
  ]);
}

// End an open upload: its parts in R2, any original an interrupted finalization left at its key,
// and its rows. A failure is thrown, so a withdrawal that started one stays pending and is
// tried again.
export async function discardUpload(env, db, row) {
  const key = objectKey(row.speaker, row.session, row.id, row.container);
  await env.AUDIO.resumeMultipartUpload(key, row.upload_id).abort();
  await env.AUDIO.delete(key);
  await deleteRows(db, row);
}

const r2Code = (error) =>
  String(error?.code ?? /\((\d+)\)\s*$/.exec(error?.message ?? "")?.[1] ?? "");

// The speaker withdrew while this track was being stored, so nothing of it may remain: the
// object at `key`, and the parts of `upload` while it is still open. If R2 refuses, the
// withdrawal is left pending for the scheduled cleanup, which deletes under the speaker's prefix.
// The new generation keeps a cleanup pass that is already running from finishing the withdrawal.
async function late(env, db, speaker, key, upload) {
  try {
    if (upload) await upload.abort();
    await env.AUDIO.delete(key);
  } catch {
    await db
      .prepare(
        `UPDATE withdrawals SET completed_at=NULL, cleanup_generation=cleanup_generation+1
        WHERE code=?`,
      )
      .bind(speaker)
      .run();
  }
  return reply({ error: "This speaker code has withdrawn. The track was not kept." }, 403);
}

function state(session, speaker, id, row, parts) {
  const done = row.completed_at != null;
  const { received, sealed } = progress(parts);
  return reply({
    session,
    track: id,
    speaker,
    part_bytes: PART_BYTES,
    received,
    sealed: done || sealed,
    completed: done,
    receipt: done ? JSON.parse(row.receipt) : null,
  });
}

const acknowledgement = (session, id, speaker, position, size, received, sealed) =>
  reply({ session, track: id, speaker, part_bytes: PART_BYTES, position, size, received, sealed });

async function start(env, db, { session, speaker, id }, input) {
  const { language, container, attempt } = input ?? {};
  if (
    !LANGUAGES.includes(language) ||
    !Object.hasOwn(CONTAINERS, container) ||
    !ATTEMPT.test(attempt ?? "")
  ) {
    return reply(
      { error: "Name the language spoken, the audio format and this upload attempt." },
      400,
    );
  }
  let row = await trackRow(db, session, id);
  if (row?.completed_at != null) {
    return state(session, speaker, id, row, await storedParts(db, session, id));
  }
  // The recorder no longer holds the audio of its earlier attempt.
  if (row && row.attempt !== attempt) {
    await discardUpload(env, db, row);
    row = null;
  }
  if (!row) {
    const key = objectKey(speaker, session, id, container);
    const upload = await env.AUDIO.createMultipartUpload(key, {
      httpMetadata: { contentType: CONTAINERS[container] },
    });
    row = { session, id, speaker, attempt, completed_at: null, receipt: null };
    try {
      await db
        .prepare(
          `INSERT INTO tracks(session, id, speaker, attempt, language, container, upload_id)
          VALUES (?, ?, ?, ?, ?, ?, ?)`,
        )
        .bind(session, id, speaker, attempt, language, container, upload.uploadId)
        .run();
    } catch (error) {
      await upload.abort().catch(() => {});
      throw error;
    }
  }
  return state(session, speaker, id, row, await storedParts(db, session, id));
}

async function part(env, db, request, { session, id }, params) {
  const row = await trackRow(db, session, id);
  const position = params.get("position");
  if (!row || row.completed_at != null || row.attempt !== params.get("attempt")) {
    return reply({ error: "This upload is not open. Ask for the track's state." }, 409);
  }
  if (!/^\d{1,9}$/.test(position ?? "")) {
    return reply({ error: "Name the byte position where this part continues the track." }, 400);
  }
  if (Number(request.headers.get("Content-Length")) > PART_BYTES) {
    return reply({ error: `A part is at most ${PART_BYTES} bytes.` }, 413);
  }
  const bytes = new Uint8Array(await request.arrayBuffer());
  if (!bytes.length) return reply({ error: "A part holds audio." }, 400);
  if (bytes.length > PART_BYTES) {
    return reply({ error: `A part is at most ${PART_BYTES} bytes.` }, 413);
  }
  const parts = await storedParts(db, session, id);
  const { received, sealed } = progress(parts);
  const at = Number(position);
  const conflict = (error) => reply({ error, received }, 409);
  if (at % PART_BYTES !== 0) return conflict("A part starts where the previous one ends.");
  if (at < received) {
    // Sent again after its acknowledgement was lost: the same audio adds nothing.
    return parts.find((p) => p.position === at)?.size === bytes.length
      ? acknowledgement(session, id, row.speaker, at, bytes.length, received, sealed)
      : conflict(`Storage holds other audio at byte ${at}. Resume from byte ${received}.`);
  }
  if (at > received) return conflict(`Send the audio from byte ${received}.`);
  if (sealed) return conflict("The end of the track is stored. Complete the upload.");
  const key = objectKey(row.speaker, session, id, row.container);
  const { etag } = await env.AUDIO.resumeMultipartUpload(key, row.upload_id).uploadPart(
    parts.length + 1,
    bytes,
  );
  await db
    .prepare("INSERT INTO track_parts(session, track, position, size, etag) VALUES (?, ?, ?, ?, ?)")
    .bind(session, id, at, bytes.length, etag)
    .run();
  return acknowledgement(
    session,
    id,
    row.speaker,
    at,
    bytes.length,
    received + bytes.length,
    bytes.length < PART_BYTES,
  );
}

async function complete(env, db, { session, speaker, id }, input) {
  const { attempt, duration, offset } = input ?? {};
  if (
    typeof duration !== "number" ||
    !Number.isFinite(duration) ||
    duration <= 0 ||
    typeof offset !== "number" ||
    !Number.isFinite(offset)
  ) {
    return reply(
      { error: "Name how long the track recorded and where it starts on the session clock." },
      400,
    );
  }
  let row = await trackRow(db, session, id);
  // A retry of a completion whose receipt was lost.
  if (row?.completed_at != null) return reply(JSON.parse(row.receipt));
  if (!row || row.attempt !== attempt) {
    return reply({ error: "This upload is not open. Ask for the track's state." }, 409);
  }
  const parts = await storedParts(db, session, id);
  if (!parts.length) return reply({ error: "Nothing of this track is stored yet." }, 400);
  const key = objectKey(speaker, session, id, row.container);
  const upload = env.AUDIO.resumeMultipartUpload(key, row.upload_id);
  if (await withdrawn(db, speaker)) return late(env, db, speaker, key, upload);

  // Storage may have assembled the original before an earlier finalization saved that.
  let object = await env.AUDIO.head(key);
  if (!object) {
    const uploaded = parts.map(({ position, etag }) => ({
      partNumber: position / PART_BYTES + 1,
      etag,
    }));
    try {
      object = await upload.complete(uploaded);
    } catch (error) {
      object = await env.AUDIO.head(key);
      if (!object) {
        if (!UNUSABLE.has(r2Code(error))) throw error;
        if (r2Code(error) !== NO_SUCH_UPLOAD) await upload.abort().catch(() => {});
        await deleteRows(db, row);
        return reply(
          { error: "Storage lost the parts of this upload. Start it again.", restart: true },
          409,
        );
      }
    }
  }
  if (object.size !== progress(parts).received) {
    await env.AUDIO.delete(key);
    await deleteRows(db, row);
    return reply({ error: "Stored audio does not match this upload. Start it again." }, 409);
  }
  const receipt = {
    session,
    track: id,
    speaker,
    audio: key,
    size: object.size,
    etag: object.httpEtag,
    uploaded: object.uploaded.toISOString(),
    duration,
    offset,
    completed_at: Math.floor(Date.now() / 1000),
  };
  // The exclusion is checked again as the completion is saved, after storage wrote the original.
  const saved = await db
    .prepare(
      `UPDATE tracks SET duration=?, offset=?, completed_at=?, receipt=?
      WHERE session=? AND id=? AND completed_at IS NULL
      AND NOT EXISTS (SELECT 1 FROM withdrawals WHERE code=?)`,
    )
    .bind(duration, offset, receipt.completed_at, JSON.stringify(receipt), session, id, speaker)
    .run();
  if (saved.meta.changes) return reply(receipt);
  row = await trackRow(db, session, id);
  // Another request completed this track meanwhile, or the speaker withdrew as storage finished.
  return row?.completed_at != null ? reply(JSON.parse(row.receipt)) : late(env, db, speaker, key);
}

// The upload metadata that docs/ingest.md defines, and nothing else: no duration, no upload
// state and nothing that identifies a contributor.
export function ingestUpload(session, tracks) {
  return {
    session,
    licence: "CC-BY-4.0",
    tracks: tracks.map((track) => ({
      id: track.id,
      speaker: track.speaker,
      language: track.language,
      audio: `${track.id}.${track.container}`,
      offset: track.offset,
    })),
  };
}

// `speaker` is what authorizeRecording returned for the request: the signed-in speaker's code,
// or null when recording is unavailable to them.
export async function track(request, env, url, speaker) {
  const route = ROUTE.exec(url.pathname);
  if (!route) return reply({ error: "Unknown upload route." }, 404);
  const [, session, action] = route;
  if (request.method !== METHOD[action]) {
    return new Response(null, { status: 405, headers: { Allow: METHOD[action] } });
  }
  if (request.headers.get("Origin") !== env.SITE_ORIGIN) {
    return reply({ error: "Request denied" }, 403);
  }
  if (!speaker) {
    return reply({ error: "Recording is unavailable. Sign in, or review your eligibility." }, 403);
  }
  if (request.headers.get("Content-Type")?.split(";")[0] !== TYPE[action]) {
    return reply({ error: `Send ${TYPE[action]}.` }, 415);
  }
  const db = env.DATASET;
  const pair = await db.prepare("SELECT speaker_a, speaker_b FROM sessions WHERE id=?")
    .bind(session)
    .first();
  if (!pair || ![pair.speaker_a, pair.speaker_b].includes(speaker)) {
    return reply({ error: "No recording session of yours has this reference." }, 404);
  }
  const binding = { session, speaker, id: speaker === pair.speaker_a ? "T0001" : "T0002" };
  if (action === "part") return part(env, db, request, binding, url.searchParams);
  const input = await request.json().catch(() => null);
  if (action === "start") return start(env, db, binding, input);
  return complete(env, db, binding, input);
}
