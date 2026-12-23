import {
  cookie,
  hash,
  randomToken,
  redirect,
  sessionSeconds,
  setCookie,
  tokenFormat,
} from "./auth.js";
import { page } from "./pages.js";

const submissions = "https://api.prolific.com/api/v1/submissions/";
const submissionFormat = /^[a-f0-9]{24}$/;
export const pidFormat = /^[A-Za-z0-9_-]{1,64}$/;

export function verifyEntry(submission, prolificPid, studyId) {
  return (
    submission.status === "ACTIVE" &&
    submission.participant_id === prolificPid &&
    submission.study_id === studyId
  );
}

function normalise(value) {
  return value === null || value === undefined
    ? ""
    : String(value).trim().toUpperCase().replaceAll(" ", "_");
}

async function readSubmission(token, sessionId) {
  if (!token) return { reason: "unavailable" };
  let response;
  try {
    response = await fetch(submissions + sessionId + "/", {
      headers: { Authorization: "Token " + token, Accept: "application/json" },
      redirect: "manual",
      signal: AbortSignal.timeout(10000),
    });
  } catch {
    return { reason: "unavailable" };
  }
  if (response.status === 404) return { reason: "missing" };
  if (response.status !== 200) return { reason: "unavailable" };
  try {
    const data = await response.json();
    return {
      participant_id: data.participant || data.participant_id || "",
      status: normalise(data.status),
      study_id: data.study_id ?? null,
    };
  } catch {
    return { reason: "unavailable" };
  }
}

function notice(title, text, status) {
  return page(title, `<p>${text}</p>`, status, {}, { home: false });
}

function carryOn() {
  const response = redirect("/");
  response.headers.set("Referrer-Policy", "no-referrer");
  return response;
}

export async function enter(request, env, url) {
  const pid = url.searchParams.get("PROLIFIC_PID") || "";
  const studyId = url.searchParams.get("STUDY_ID") || "";
  const sessionId = url.searchParams.get("SESSION_ID") || "";
  const invalid = () =>
    notice(
      "Study link not valid",
      "This link does not match an active Prolific submission. Go back to Prolific and open the study from there again.",
      403,
    );
  if (!submissionFormat.test(sessionId) || !pidFormat.test(pid) || !pidFormat.test(studyId)) {
    return invalid();
  }
  const { success } = await env.ENTRY_LIMITER.limit({
    key: request.headers.get("CF-Connecting-IP") || "local",
  });
  if (!success) {
    return notice(
      "Too many attempts",
      "Parley cannot check more study links from this network right now. Go back to Prolific and open the study from there again in a minute.",
      429,
    );
  }
  if (
    env.CONTRIBUTOR_SIGNUP !== "true" &&
    !(await env.IDENTITY.prepare("SELECT 1 FROM accounts WHERE prolific_pid=?").bind(pid).first())
  ) {
    return notice("Sign-up is paused", "New sign-ups are paused. Go back to Prolific.", 403);
  }

  const read = await readSubmission(env.PROLIFIC_API_TOKEN, sessionId);
  if (read.reason === "unavailable") {
    console.error("Prolific entry check unavailable");
    return notice(
      "Study check unavailable",
      "Parley could not check this study link with Prolific. Go back to Prolific and open the study from there again in a few minutes.",
      503,
    );
  }
  if (read.reason || !verifyEntry(read, pid, studyId)) return invalid();

  const token = randomToken();
  const sessionHash = await hash(token);
  const [, login] = await env.IDENTITY.batch([
    env.IDENTITY.prepare(
      "INSERT INTO entries(session_id, session_hash) VALUES (?, ?) ON CONFLICT DO NOTHING",
    ).bind(sessionId, sessionHash),
    env.IDENTITY.prepare(
      `
      INSERT INTO logins(session_hash, prolific_pid, expires_at)
      SELECT ?, ?, unixepoch()+?
      WHERE EXISTS (SELECT 1 FROM entries WHERE session_id=? AND session_hash=?)
    `,
    ).bind(sessionHash, pid, sessionSeconds, sessionId, sessionHash),
  ]);
  if (login.meta.changes) {
    const response = carryOn();
    response.headers.append("Set-Cookie", setCookie("", token, sessionSeconds));
    return response;
  }

  const prior = cookie(request, "");
  const live = await env.IDENTITY.prepare(
    `
    SELECT e.session_hash FROM entries e JOIN logins l ON l.session_hash=e.session_hash
    WHERE e.session_id=? AND l.expires_at>unixepoch()
  `,
  )
    .bind(sessionId)
    .first("session_hash");
  if (live && tokenFormat.test(prior) && live === (await hash(prior))) return carryOn();
  return live
    ? notice(
        "Study link already used",
        "This study link was opened in another browser. Continue there, or go back to Prolific.",
        403,
      )
    : notice(
        "Study link already used",
        "This study link has already been used and its session has ended. Go back to Prolific.",
        403,
      );
}
