import { Buffer } from "node:buffer";
import { timingSafeEqual } from "node:crypto";

// The export Worker serves three read-only routes behind one credential: the index, what a
// release needs of one session, and the normalised audio of one of its tracks. Its only database
// is the dataset one, so nothing here can reach a contributor's identity.
const headers = { "Cache-Control": "no-store" };
const ROUTE = /^\/export(?:\/(SE\d{4})(?:\/(T\d{4})\.flac)?)?$/;
// A session can be released only with both speakers exportable and in one split.
const EXPORTABLE = {
  joins: `JOIN exportable_speakers a ON a.code=s.speaker_a
          JOIN exportable_speakers b ON b.code=s.speaker_b`,
  sameSplit: "a.split=b.split",
};

const nothing = () => new Response(null, { status: 404, headers });

// A stored JSON text as the object it holds; anything else is served as nothing.
function stored(text) {
  try {
    const value = JSON.parse(text);
    return value && typeof value === "object" ? value : null;
  } catch {
    return null;
  }
}

async function index(env) {
  // A single read transaction sees the same exclusions for speakers and sessions.
  const [speakers, sessions] = await env.DATASET.batch([
    env.DATASET.prepare(
      "SELECT code, split, first_language, region, age_band FROM exportable_speakers ORDER BY code",
    ),
    env.DATASET.prepare(
      `SELECT s.id, s.speaker_a, s.speaker_b FROM sessions s ${EXPORTABLE.joins}
       WHERE ${EXPORTABLE.sameSplit} ORDER BY s.id`,
    ),
  ]);
  return Response.json(
    {
      speakers: speakers.results.map((row) => ({
        schema_version: 1,
        ...row,
        licence: "CC-BY-4.0",
        provenance: ["human:" + row.code],
      })),
      sessions: sessions.results,
    },
    { headers },
  );
}

// Everything a release needs of one session, as the site stores it: what is missing is null.
async function session(env, id) {
  const [room, tracks, segments] = await env.DATASET.batch([
    env.DATASET.prepare(
      `SELECT s.id, a.split, s.speaker_a, s.speaker_b, r.card, r.card_fill, r.clock_zero
       FROM sessions s ${EXPORTABLE.joins} LEFT JOIN rooms r ON r.session=s.id
       WHERE s.id=? AND ${EXPORTABLE.sameSplit}`,
    ).bind(id),
    env.DATASET.prepare(
      `SELECT id, speaker, language, offset, device_class, room_noise FROM tracks
       WHERE session=? ORDER BY id`,
    ).bind(id),
    env.DATASET.prepare(
      `SELECT segment AS id, track, language, start, end, completed_at, no_speech, translation_stale,
              transcript, translation
       FROM current_review_tasks WHERE session=? ORDER BY segment`,
    ).bind(id),
  ]);
  const found = room.results[0];
  if (!found) return nothing();
  return Response.json(
    {
      ...found,
      card_fill: stored(found.card_fill),
      tracks: tracks.results,
      segments: segments.results.map(({ transcript, translation, ...segment }) => ({
        ...segment,
        transcript: stored(transcript),
        translation: stored(translation),
      })),
    },
    { headers },
  );
}

// The normalised track of a session that may be released. The key is built here from the
// database, so no request can name an object of its own, and eligibility is read on each request.
async function audio(env, id, track) {
  const { speaker } =
    (await env.DATASET.prepare(
      `SELECT k.speaker FROM review_tracks k JOIN sessions s ON s.id=k.session ${EXPORTABLE.joins}
       WHERE k.session=? AND k.track=? AND ${EXPORTABLE.sameSplit}`,
    )
      .bind(id, track)
      .first()) ?? {};
  if (!speaker) return nothing();
  const object = await env.AUDIO.get(`tracks/${speaker}/${id}/${track}/normalised.flac`);
  if (!object) return nothing();
  return new Response(object.body, {
    headers: {
      "Content-Type": "audio/flac",
      "Content-Length": String(object.size),
      ...headers,
    },
  });
}

export default {
  async fetch(request, env) {
    if (request.method !== "GET") return nothing();
    const supplied = Buffer.from(request.headers.get("Authorization") || "");
    const expected = Buffer.from("Bearer " + env.EXPORT_TOKEN);
    if (!env.EXPORT_TOKEN || supplied.length !== expected.length || !timingSafeEqual(supplied, expected)) {
      return new Response(null, { status: 403, headers });
    }
    const route = ROUTE.exec(new URL(request.url).pathname);
    if (!route) return nothing();
    const [, id, track] = route;
    if (!id) return index(env);
    return track ? audio(env, id, track) : session(env, id);
  },
};
