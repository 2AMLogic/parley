import { escapeHtml, page } from "./pages.js";

const taskPath = /^\/review\/(SE\d{4})\/(SG\d{4})$/;
const denied = () => page("Active reviewer access required", '<p><a href="/">Sign in</a></p>', 403);
const unavailable = () => page("Review task unavailable", "", 404);
const json = (data, status = 200) =>
  Response.json(data, { status, headers: { "Cache-Control": "no-store" } });
const misconfigured = (body) =>
  body
    ? json({ error: "SECOND_PASS_RATE must be a number from 0 to 1." }, 500)
    : page("Second pass is not configured", "<p>SECOND_PASS_RATE must be a number from 0 to 1.</p>", 500);
const hour = 3600;
// Segments whose first pass is done and that wait for a second pass this reviewer may take.
const waiting = `c.first_completed_at IS NOT NULL AND (c.test OR c.sample < ?) AND c.second_completed_at IS NULL
  AND NOT EXISTS (SELECT 1 FROM review_versions v WHERE v.session=c.session AND v.segment=c.segment
    AND v.pass=1 AND v.reviewer=?)`;

// The rate is a string in the Worker config. Anything but a number from 0 to 1 is refused.
function secondPassRate(env) {
  const value = env.SECOND_PASS_RATE?.trim();
  if (!value || !Number.isFinite(Number(value)) || Number(value) < 0 || Number(value) > 1) return null;
  return Number(value);
}

function sessionPage(id, tasks) {
  const fields = 'spellcheck="false" autocorrect="off" autocomplete="off" rows="3"';
  const body = `<p><a href="/review">All sessions</a></p>
    <label>Segment <select id="segments" disabled>${tasks
      .map(
        ({ segment, completed_at, second }) =>
          `<option value="${escapeHtml(segment)}">${escapeHtml(segment)}${completed_at ? " · Done" : ""}${
            second ? " · Second pass" : ""
          }</option>`,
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

function taskData(row, blank = false) {
  return {
    ...row,
    version: row.version ?? 0,
    transcript: blank ? null : JSON.parse(row.transcript),
    translation: blank ? null : JSON.parse(row.translation),
  };
}

export async function reviewGet(request, env, path, user) {
  if (!user?.reviewer) return denied();
  if (["/review/editor.js", "/review/editor.css", "/review/active-time.js"].includes(path)) {
    return env.REVIEW_ASSETS.fetch(new Request(request.url));
  }
  const db = env.DATASET;
  const rate = secondPassRate(env);
  if (rate === null) return misconfigured();
  if (path === "/review") {
    const { results } = await db
      .prepare(
        `SELECT c.session, count(*) AS total, count(c.completed_at) AS done, sum(${waiting}) AS second
      FROM current_review_tasks c GROUP BY c.session ORDER BY c.session`,
      )
      .bind(rate, user.reviewer)
      .all();
    const list = results
      .map(
        ({ session, total, done, second }) =>
          `<li><a href="/review/${escapeHtml(session)}">${escapeHtml(session)}</a> · ${done} of ${total} done${
            second ? ` · ${second} for a second pass` : ""
          }</li>`,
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
        `SELECT c.segment, c.completed_at, ${waiting} AS second FROM current_review_tasks c
      WHERE c.session=? ORDER BY c.segment`,
      )
      .bind(rate, user.reviewer, session)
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
  if (!row) return unavailable();
  const access = await passAccess(db, row, user.reviewer, rate);
  return json({
    ...taskData(row, access.blank),
    next_pass: access.pass,
    closed: access.closed,
  });
}

// The pass this reviewer's next save joins, and whether the first pass has closed to them.
// Only a reviewer who saved no first-pass version may take the second pass, and once it has
// started they are the only ones who can still save. A test segment that no person has saved
// is blank: its reference is written from scratch, so a stored model draft is nobody's starting text.
async function passAccess(db, { session, segment, first_completed_at, test, sample }, reviewer, rate) {
  const { first, second, saved } = await db
    .prepare(
      `SELECT EXISTS(SELECT 1 FROM review_versions WHERE session=? AND segment=? AND pass=1 AND reviewer=?) AS first,
      EXISTS(SELECT 1 FROM review_versions WHERE session=? AND segment=? AND pass=2) AS second,
      EXISTS(SELECT 1 FROM review_versions WHERE session=? AND segment=? AND reviewer IS NOT NULL) AS saved`,
    )
    .bind(session, segment, reviewer, session, segment, session, segment)
    .first();
  const selected = first_completed_at !== null && (test || sample < rate);
  return {
    pass: !first && (second || selected) ? 2 : 1,
    closed: Boolean(first && second),
    blank: Boolean(test && !saved),
  };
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
  const rate = secondPassRate(env);
  if (rate === null) return misconfigured(true);
  const [, session, segment] = match;
  const db = env.DATASET;
  const key = form.get("key") || "";
  const base = form.get("version");
  const action = form.get("action");
  const seconds = form.get("seconds") ?? "0";
  if (
    !/^[a-f0-9-]{36}$/i.test(key) ||
    !/^\d{1,10}$/.test(base) ||
    !["save", "done", "no-speech"].includes(action) ||
    !/^\d{1,6}$/.test(seconds)
  )
    return json({ error: "Invalid save request." }, 400);
  const row = await db
    .prepare("SELECT * FROM current_review_tasks WHERE session=? AND segment=?")
    .bind(session, segment)
    .first();
  if (!row) return unavailable();
  const access = await passAccess(db, row, user.reviewer, rate);
  const previous = taskData(row, access.blank);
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
  const { pass, closed } = access;
  // A first-pass reviewer whose save was committed but whose reply was lost has its receipt above.
  if (closed)
    return json({ error: "A second reviewer has taken this segment. Its first pass is closed." }, 409);

  const silent = action === "no-speech";
  let transcript = silent
    ? null
    : editedText(previous.transcript, form.get("transcript")?.trim(), user.reviewer);
  let translation = silent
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
  if (pass === 2 && action === "done") {
    // Two people have now worked on each text, whether or not the second pass changed it.
    const reviewed = (text) => text && { ...text, review: { status: "reviewed", by: user.reviewer } };
    transcript = reviewed(transcript);
    translation = reviewed(translation);
  }
  const complete = action === "done" || silent;
  const { elapsed } = await db
    .prepare("SELECT unixepoch()-max(saved_at) AS elapsed FROM review_versions WHERE reviewer=?")
    .bind(user.reviewer)
    .first();
  // The browser's figure is a claim. It never exceeds the time since this reviewer's previous
  // save anywhere, or one hour, so two open tabs cannot count the same minutes twice.
  const active = Math.max(0, Math.min(Number(seconds), elapsed ?? hour, hour));
  const unchanged =
    previous.pass === pass &&
    previous.no_speech === Number(silent) &&
    !sourceChanged &&
    previous.translation?.text === translation?.text;
  const insert = await db
    .prepare(
      `INSERT INTO review_versions
    (session,segment,version,reviewer,save_key,transcript,translation,translation_stale,no_speech,pass,active_seconds,completed_at)
    SELECT ?,?,?,?,?,?,?,?,?,?,?, CASE WHEN ? THEN COALESCE(?,unixepoch()) END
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
      pass,
      active,
      complete,
      unchanged ? previous.completed_at : null,
      session,
      segment,
      previous.version,
    )
    .first();
  return insert ? json(insert) : conflictOrReceipt();
}
