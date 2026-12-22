import { Buffer } from "node:buffer";
import { timingSafeEqual } from "node:crypto";

export default {
  async fetch(request, env) {
    const headers = { "Cache-Control": "no-store" };
    if (new URL(request.url).pathname !== "/export" || request.method !== "GET") {
      return new Response(null, { status: 404, headers });
    }
    const supplied = Buffer.from(request.headers.get("Authorization") || "");
    const expected = Buffer.from("Bearer " + env.EXPORT_TOKEN);
    if (!env.EXPORT_TOKEN || supplied.length !== expected.length || !timingSafeEqual(supplied, expected)) {
      return new Response(null, { status: 403, headers });
    }

    // A single read transaction sees the same exclusions for speakers and sessions.
    const [speakers, sessions] = await env.DATASET.batch([
      env.DATASET.prepare(
        "SELECT code, split, first_language, region, age_band FROM exportable_speakers ORDER BY code",
      ),
      env.DATASET.prepare(`
        SELECT s.id, s.speaker_a, s.speaker_b FROM sessions s
        JOIN exportable_speakers a ON a.code=s.speaker_a
        JOIN exportable_speakers b ON b.code=s.speaker_b
        WHERE a.split=b.split ORDER BY s.id
      `),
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
  },
};
