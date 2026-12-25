import { redirect, sendLink, signedIn, verifyLink } from "./auth.js";
import {
  accountPage,
  adultBands,
  page,
  profilePage,
  signInPage,
  termsPage,
  verifyPage,
  verifyScript,
} from "./pages.js";
import { enter } from "./prolific.js";
import { report } from "./problem.js";
import { recorderScript, recorderWorklet } from "./recorder-client.js";
import { roomClient } from "./room-client.js";
import { Room, room } from "./room.js";
import { scheduled, withdraw, withdrawOnBehalf } from "./withdrawal.js";
import { reviewGet, reviewSave } from "./review.js";
import { track } from "./upload.js";

export { Room };

function currentTerms(env) {
  const version = env.TERMS_VERSION?.trim();
  const text = env.TERMS_TEXT?.trim();
  return version && text && version !== "placeholder" ? { version, text } : null;
}

async function activeProfile(env, code) {
  if (!code) return null;
  return env.DATASET.prepare(
    `
    SELECT age_band, release_enabled FROM speakers WHERE code=?
    AND NOT EXISTS (SELECT 1 FROM withdrawals WHERE code=speakers.code)
  `,
  )
    .bind(code)
    .first();
}

async function eligibleCode(env, user, profile) {
  const terms = currentTerms(env);
  if (
    env.CONTRIBUTOR_SIGNUP !== "true" ||
    !terms ||
    !profile?.release_enabled ||
    !adultBands.includes(profile.age_band)
  ) {
    return null;
  }
  const accepted = await env.IDENTITY.prepare("SELECT 1 FROM acceptances WHERE account_id=? AND version=?")
    .bind(user.id, terms.version)
    .first();
  return accepted ? user.code : null;
}

function share(text) {
  const value = text?.trim();
  if (!value || !Number.isFinite(Number(value)) || Number(value) < 0 || Number(value) > 1) return null;
  return Number(value);
}

function splitShares(env) {
  const test = share(env.TEST_SHARE);
  const dev = share(env.DEV_SHARE);
  return test === null || dev === null || test + dev > 1 ? null : { test, dev };
}

// One draw decides all three: test below TEST_SHARE, then dev for the next DEV_SHARE, then train.
function drawSplit({ test, dev }) {
  const draw = Math.random();
  if (draw < test) return "test";
  return draw < test + dev ? "dev" : "train";
}

const splitUnconfigured = () =>
  page(
    "Speaker split is not configured",
    "<p>TEST_SHARE and DEV_SHARE must each be a number from 0 to 1, and add up to no more than 1.</p>",
    500,
  );

// Call on the server for each recording authorization. The request supplies only the session cookie.
export async function authorizeRecording(request, env) {
  const user = await signedIn(request, env);
  if (!user?.code) return null;
  return eligibleCode(env, user, await activeProfile(env, user.code));
}

async function signUp(env, user, form) {
  const language = (form.get("first_language") || "").trim();
  const region = (form.get("region") || "").trim();
  const age = form.get("age_band");
  if (!adultBands.includes(age)) return page("Contributors must be 18 or older", "", 403);
  if (
    language.length > 63 ||
    !/^[a-z]{2,3}(-[A-Za-z0-9]{2,8})*$/.test(language) ||
    !region ||
    region.length > 100 ||
    /\p{Cc}/u.test(region)
  ) {
    return page("Check your language and region", '<p><a href="/">Return to your profile</a></p>', 400);
  }
  const shares = splitShares(env);
  if (!shares) return splitUnconfigured();

  // Reserve the code privately first. A retry after a D1 failure reuses the same reservation.
  let code = user.code;
  if (!code) {
    const [, account] = await env.IDENTITY.batch([
      env.IDENTITY.prepare(
        `
        INSERT INTO accounts(id, email, prolific_pid)
        SELECT ?, l.email, l.prolific_pid FROM logins l
        WHERE l.session_hash=? AND l.expires_at>unixepoch()
        AND NOT EXISTS (SELECT 1 FROM login_accounts x WHERE x.session_hash=l.session_hash)
        ON CONFLICT DO NOTHING
      `,
      ).bind(crypto.randomUUID(), user.session_hash),
      env.IDENTITY.prepare(
        `
        SELECT printf('S%04d',x.speaker_number) AS code FROM login_accounts x
        WHERE x.session_hash=? AND x.expires_at>unixepoch()
      `,
      ).bind(user.session_hash),
    ]);
    code = account.results[0]?.code;
    if (!code) return page("Sign in to continue", "", 403);
  }
  await env.DATASET.prepare(
    `
    INSERT INTO speakers(code, first_language, region, age_band, split)
    SELECT ?, ?, ?, ?, ? WHERE NOT EXISTS (SELECT 1 FROM withdrawals WHERE code=?)
    ON CONFLICT(code) DO NOTHING
  `,
  )
    .bind(code, language, region, age, drawSplit(shares), code)
    .run();
  return redirect("/terms");
}

async function recordConsent(env, user, form) {
  const terms = currentTerms(env);
  if (!terms || form.get("version") !== terms.version) {
    return page("Current terms required", '<p><a href="/terms">Review the current terms</a></p>', 409);
  }
  const profile = await activeProfile(env, user.code);
  if (!profile || !adultBands.includes(profile.age_band))
    return page("Eligible speaker profile required", "", 403);
  await env.IDENTITY.prepare(
    `
    INSERT INTO acceptances(account_id, version) VALUES (?, ?) ON CONFLICT DO NOTHING
  `,
  )
    .bind(user.id, terms.version)
    .run();
  // A failed second write keeps an initial acceptance out of the release. A repeat POST repairs it.
  await env.DATASET.prepare(
    `
    UPDATE speakers SET release_enabled=1 WHERE code=?
    AND NOT EXISTS (SELECT 1 FROM withdrawals WHERE code=speakers.code)
  `,
  )
    .bind(user.code)
    .run();
  return redirect("/");
}

async function get(request, env, path, url) {
  const script = (source) =>
    new Response(source, {
      headers: { "Content-Type": "text/javascript", "X-Content-Type-Options": "nosniff" },
    });
  if (path === "/enter") return enter(request, env, url);
  if (path === "/verify") return verifyPage();
  if (path === "/verify.js") return script(verifyScript);
  if (path === "/recorder.js") return script(recorderScript);
  if (path === "/recorder-worklet.js") return script(recorderWorklet);
  // The time that both recorders of a session measure themselves against.
  if (path === "/clock") return Response.json({ now: Date.now() }, { headers: { "Cache-Control": "no-store" } });
  if (path === "/room.js") return script(roomClient);
  if (path === "/room" || path.startsWith("/room/")) {
    const [id, ...routes] = path.slice(6).split("/");
    return room(request, env, id, routes, await authorizeRecording(request, env));
  }
  const open = env.CONTRIBUTOR_SIGNUP === "true";
  if (path === "/review" || path.startsWith("/review/")) {
    return reviewGet(request, env, path, await signedIn(request, env));
  }
  if (path !== "/" && path !== "/account" && !(open && path === "/terms")) {
    return page("Page unavailable", "", 404);
  }
  const user = await signedIn(request, env);
  if (!user) return signInPage(open);
  if (path === "/" && user.reviewer) return redirect("/review");
  const profile = await activeProfile(env, user.code);
  if (!profile) {
    if (
      user.code &&
      (await env.DATASET.prepare("SELECT 1 FROM withdrawals WHERE code=?").bind(user.code).first())
    ) {
      return page("Withdrawal received", "<p>Your speaker code is excluded from future releases.</p>");
    }
    return open ? profilePage() : page("Sign-up is paused", "", 403);
  }
  if (path === "/terms") return termsPage(currentTerms(env));
  const eligible = await eligibleCode(env, user, profile);
  // The rooms are offered only to a speaker who may record; the room refuses everyone else.
  const rooms = eligible
    ? await env.DATASET.prepare(
        `
        SELECT s.id AS session FROM sessions s JOIN rooms r ON r.session=s.id
        WHERE ? IN (s.speaker_a, s.speaker_b) ORDER BY s.id
      `,
      )
        .bind(user.code)
        .all()
    : { results: [] };
  return accountPage(user.code, open, eligible, rooms.results);
}

async function post(request, env, path) {
  if (path === "/operator/withdraw") return withdrawOnBehalf(request, env);
  if (request.headers.get("Origin") !== env.SITE_ORIGIN) return page("Request denied", "", 403);
  if (env.CONTRIBUTOR_SIGNUP !== "true" && ["/signup", "/consent"].includes(path)) {
    return page("Sign-up is paused", "", 404);
  }
  if (request.headers.get("Content-Type")?.split(";")[0] !== "application/x-www-form-urlencoded") {
    return page("Form submission required", "", 415);
  }
  const form = await request.formData();
  if (path === "/link") return sendLink(request, form, env);
  if (path === "/verify") return verifyLink(request, form, env);
  const user = await signedIn(request, env);
  if (!user) return page("Sign in to continue", '<p><a href="/">Sign in</a></p>', 403);
  if (path.startsWith("/review/")) return reviewSave(env, path, form, user);
  if (path === "/signup") return signUp(env, user, form);
  if (path === "/consent") return recordConsent(env, user, form);
  if (path === "/withdraw" && user.code) return withdraw(env, user.code);
  // Not among the routes that sign-up pauses: a report is how a participant says what went wrong.
  if (path === "/report") return report(request, env, form, user);
  return page("Page unavailable", "", 404);
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.origin !== env.SITE_ORIGIN) return page("Unknown site", "", 404);
    if (url.pathname.startsWith("/track/")) {
      return track(request, env, url, await authorizeRecording(request, env));
    }
    if (request.method === "GET") return get(request, env, url.pathname, url);
    if (request.method === "POST") return post(request, env, url.pathname);
    return new Response(null, { status: 405, headers: { Allow: "GET, POST" } });
  },
  scheduled,
};
