// A participant's private problem report. It goes by email to the operator and is kept nowhere
// on the site: its text may hold personal details, and the dataset database is one that the
// export Worker can read.
import { page } from "./pages.js";

const SESSION = /^SE\d{4}$/;
const TEXT_CHARS = 2000;
const STATUS_CHARS = 300;

// What the contributor wrote, with line breaks kept. Anything else is refused, not trimmed.
function written(value) {
  const text = String(value ?? "").replace(/\r\n?/g, "\n").trim();
  if (!text || text.length > TEXT_CHARS || /\p{Cc}/u.test(text.replace(/[\n\t]/g, ""))) return null;
  return text;
}

// A line the page or the browser supplies: cut to one paragraph of at most `limit` characters.
const line = (value, limit) =>
  String(value ?? "")
    .replace(/\p{Cc}/gu, " ")
    .trim()
    .slice(0, limit);

// `user` is who signedIn() found. A report needs a speaker code that the session names, not the
// recording authorization, which ends when sign-up is paused: a participant can still report.
export async function report(request, env, form, user) {
  const session = form.get("session") || "";
  const text = written(form.get("text"));
  if (!SESSION.test(session) || !text) {
    return page(
      "Check your report",
      `<p>Name the session and what went wrong, in at most ${TEXT_CHARS} characters.</p>`,
      400,
    );
  }
  const member = await env.DATASET.prepare(
    `
    SELECT CASE WHEN speaker_a=? THEN 'A' ELSE 'B' END AS role FROM sessions
    WHERE id=? AND ? IN (speaker_a, speaker_b)
  `,
  )
    .bind(user.code, session, user.code)
    .first();
  if (!member) {
    return page("Session unavailable", "<p>No recording session of yours has this reference.</p>", 404);
  }
  if (!env.REPORT_TO) {
    return page("Reports are unavailable", "<p>The team has no address for reports yet.</p>", 503);
  }
  const { success } = await env.REPORT_LIMITER.limit({ key: user.code });
  if (!success) return page("Try again in a minute", "", 429);
  const status = line(form.get("status"), STATUS_CHARS);
  try {
    await env.EMAIL.send({
      to: env.REPORT_TO,
      from: env.EMAIL_FROM,
      subject: `Parley report: session ${session}, speaker ${user.code}`,
      text:
        "A contributor reported a problem with their recording session.\n\n" +
        `Session: ${session}\n` +
        `Speaker code: ${user.code} (role ${member.role})\n` +
        `Sent: ${new Date().toISOString()}\n` +
        `Browser: ${line(request.headers.get("User-Agent"), STATUS_CHARS)}\n\n` +
        "Their report:\n" +
        text +
        (status ? "\n\nThe page at the time:\n" + status : ""),
    });
  } catch {
    return page("Report delivery is unavailable", "<p>Please try again later.</p>", 503);
  }
  return page(
    "Report sent",
    `<p>Your report reached the team.</p><p><a href="/room/${session}">Back to your room</a>.</p>`,
  );
}
