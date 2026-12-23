import { escapeHtml, page } from "./pages.js";

const taskPath = /^\/review\/(SE\d{4})\/(SG\d{4})$/;
const denied = () => page("Active reviewer access required", '<p><a href="/">Sign in</a></p>', 403);
const unavailable = () => page("Review task unavailable", "", 404);
const json = (data, status = 200) =>
  Response.json(data, { status, headers: { "Cache-Control": "no-store" } });

function sessionPage(id, tasks) {
  const fields = 'spellcheck="false" autocorrect="off" autocomplete="off" rows="3"';
  const body = `<p><a href="/review">All sessions</a></p>
    <label>Segment <select id="segments" disabled>${tasks
      .map(
        ({ segment, completed_at }) =>
          `<option value="${escapeHtml(segment)}">${escapeHtml(segment)}${completed_at ? " · Done" : ""}</option>`,
      )
      .join("")}</select></label>
    <fieldset id="editor" disabled>
    <legend id="direction">Segment editor</legend>
    <canvas id="wave" width="840" height="100" aria-label="Waveform of this segment"></canvas>
    <div class="controls">
      <button type="button" id="play">Play / pause <kbd>Alt P</kbd></button>
      <button type="button" id="replay">Replay last 2 s <kbd>Alt R</kbd></button>
      <button type="button" id="next">Next <kbd>Alt N</kbd></button>
    </div>
    <p id="bounds"></p>
    <label><span id="source-label">Transcript</span><textarea id="transcript" ${fields}></textarea></label>
    <label><span id="target-label">Translation</span><textarea id="translation" ${fields}></textarea></label>
    <p id="state"></p>
    <div class="controls"><button id="save">Save edits</button><button id="done">Mark done</button>
    <button id="no-speech">No usable speech</button></div>
    <section id="conflict" hidden><h2>Latest saved version</h2><p id="comparison"></p>
    <button id="reconcile">Use this version as my editing base</button></section></fieldset>
    <p role="status" id="notice"></p>
    <p><a href="https://github.com/2AMLogic/parley/blob/main/docs/transcription-guidelines.md" target="_blank" rel="noreferrer">Transcription and translation guidelines</a></p>
    <link rel="stylesheet" href="/review/editor.css"><script type="module" src="/review/editor.js"></script>`;
  return page("Session " + id, body, 200, {
    "Content-Security-Policy":
      "default-src 'none'; connect-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
  });
}

function taskData(row) {
  return {
    ...row,
    version: row.version ?? 0,
    transcript: JSON.parse(row.transcript),
    translation: JSON.parse(row.translation),
  };
}

export async function reviewGet(request, env, path, user) {
  if (!user?.reviewer) return denied();
  if (path === "/review/editor.js" || path === "/review/editor.css") {
    return env.REVIEW_ASSETS.fetch(new Request(request.url));
  }
  const db = env.DATASET;
  if (path === "/review") {
    const { results } = await db
      .prepare(
        `SELECT session, count(*) AS total, count(completed_at) AS done
      FROM current_review_tasks GROUP BY session ORDER BY session`,
      )
      .all();
    const list = results
      .map(
        ({ session, total, done }) =>
          `<li><a href="/review/${escapeHtml(session)}">${escapeHtml(session)}</a> · ${done} of ${total} done</li>`,
      )
      .join("");
    return page(
      "Review sessions",
      (list ? `<ul>${list}</ul>` : "<p>No sessions to review yet.</p>") +
        (user.code ? '<p><a href="/account">Contributor account</a></p>' : ""),
    );
  }
  const match = /^\/review\/(SE\d{4})(?:\/(SG\d{4}|T\d{4}\.flac))?$/.exec(path);
  if (!match) return unavailable();
  const [, session, item] = match;
  if (!item) {
    const { results } = await db
      .prepare(
        `SELECT segment, completed_at FROM current_review_tasks
      WHERE session=? ORDER BY segment`,
      )
      .bind(session)
      .all();
    return results.length ? sessionPage(session, results) : unavailable();
  }
  if (item.endsWith(".flac")) {
    const track = item.slice(0, -5);
    const file = db
      .prepare(
        `SELECT speaker FROM review_tracks JOIN reviewable_sessions ON id=session
      WHERE session=? AND track=?`,
      )
      .bind(session, track);
    const speaker = await file.first("speaker");
    if (!speaker) return unavailable();
    const audio = await env.AUDIO.get(`tracks/${speaker}/${session}/${track}/normalised.flac`);
    if (!audio || !(await file.first())) return unavailable();
    return new Response(audio.body, {
      headers: {
        "Content-Type": "audio/flac",
        "Content-Length": String(audio.size),
        "Cache-Control": "no-store",
      },
    });
  }
  const row = await db
    .prepare("SELECT * FROM current_review_tasks WHERE session=? AND segment=?")
    .bind(session, item)
    .first();
  return row ? json(taskData(row)) : unavailable();
}

function editedText(previous, text, reviewer) {
  if (!text) return null;
  if (text === previous?.text) {
    if (previous.provenance.at(-1).startsWith("model:") && previous.review.status === "unreviewed") {
      return { ...previous, review: { status: "reviewed", by: reviewer } };
    }
    return previous;
  }
  const author = "human:" + reviewer;
  const provenance = (previous?.provenance ?? []).filter((entry) => entry !== author);
  return { text, provenance: [...provenance, author], review: { status: "unreviewed" } };
}

export async function reviewSave(env, path, form, user) {
  if (!user.reviewer) return denied();
  const match = taskPath.exec(path);
  if (!match) return unavailable();
  const [, session, segment] = match;
  const db = env.DATASET;
  const key = form.get("key") || "";
  const base = form.get("version");
  const action = form.get("action");
  if (
    !/^[a-f0-9-]{36}$/i.test(key) ||
    !/^\d{1,10}$/.test(base) ||
    !["save", "done", "no-speech"].includes(action)
  )
    return json({ error: "Invalid save request." }, 400);
  const row = await db
    .prepare("SELECT * FROM current_review_tasks WHERE session=? AND segment=?")
    .bind(session, segment)
    .first();
  if (!row) return unavailable();
  const previous = taskData(row);
  // A retry can arrive after this version, or even a later version, has been committed.
  async function conflictOrReceipt() {
    const receipt = await db
      .prepare(
        `SELECT version, completed_at FROM review_versions
      JOIN reviewable_sessions ON id=session WHERE session=? AND segment=? AND reviewer=? AND save_key=?`,
      )
      .bind(session, segment, user.reviewer, key)
      .first();
    return receipt
      ? json(receipt)
      : json({ error: "Another save changed this segment. Compare the saved version with your edits." }, 409);
  }
  if (previous.version !== Number(base)) return conflictOrReceipt();

  const silent = action === "no-speech";
  const transcript = silent
    ? null
    : editedText(previous.transcript, form.get("transcript")?.trim(), user.reviewer);
  const translation = silent
    ? null
    : editedText(previous.translation, form.get("translation")?.trim(), user.reviewer);
  if (!silent && (!transcript || (action === "done" && !translation))) {
    return json({ error: "Enter a transcript to save and a translation to mark the segment done." }, 400);
  }
  // An existing translation still needs an explicit check against a changed source.
  const sourceChanged = previous.transcript?.text !== transcript?.text;
  const carriedTranslation = translation && previous.translation?.text === translation.text;
  const stale = Boolean(
    carriedTranslation && (sourceChanged || (previous.translation_stale && action !== "done")),
  );
  if (stale && action === "done") {
    return json(
      { error: "Save the corrected transcript, then check its translation before marking done." },
      400,
    );
  }
  if (stale) translation.review = { status: "unreviewed" };
  const complete = action === "done" || silent;
  const insert = await db
    .prepare(
      `INSERT INTO review_versions
    (session,segment,version,reviewer,save_key,transcript,translation,translation_stale,no_speech,completed_at)
    SELECT ?,?,?,?,?,?,?,?,?, CASE WHEN ? THEN COALESCE(?,unixepoch()) END
    FROM current_review_tasks WHERE session=? AND segment=? AND COALESCE(version,0)=?
    ON CONFLICT DO NOTHING RETURNING version,completed_at`,
    )
    .bind(
      session,
      segment,
      previous.version + 1,
      user.reviewer,
      key,
      transcript && JSON.stringify(transcript),
      translation && JSON.stringify(translation),
      stale,
      silent,
      complete,
      previous.no_speech === Number(silent) &&
        !sourceChanged &&
        previous.translation?.text === translation?.text
        ? previous.completed_at
        : null,
      session,
      segment,
      previous.version,
    )
    .first();
  return insert ? json(insert) : conflictOrReceipt();
}
