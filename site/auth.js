import { page } from "./pages.js";

const linkSeconds = 15 * 60;
export const sessionSeconds = 7 * 24 * 60 * 60;
export const tokenFormat = /^[a-f0-9]{64}$/;

function hex(bytes) {
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
}

export function randomToken() {
  return hex(crypto.getRandomValues(new Uint8Array(32)));
}

export async function hash(token) {
  const bytes = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(token));
  return hex(new Uint8Array(bytes));
}

export function cookie(request, name) {
  const prefix = "__Host-parley" + name + "=";
  const field = (request.headers.get("Cookie") || "").split(";").find((s) => s.trim().startsWith(prefix));
  return field?.trim().slice(prefix.length) || "";
}

export function setCookie(name, value, seconds) {
  return `__Host-parley${name}=${value}; Path=/; Max-Age=${seconds}; HttpOnly; Secure; SameSite=Lax`;
}

export function redirect(path) {
  return new Response(null, { status: 303, headers: { Location: path, "Cache-Control": "no-store" } });
}

export async function sendLink(request, form, env) {
  const address = (form.get("email") || "").trim();
  const match = /^([A-Za-z0-9.!#$%&'*+/=?^_\x60{|}~-]+)@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)$/.exec(address);
  if (!match || address.length > 254) return page("Enter a valid contact email", "", 400);
  const email = match[1] + "@" + match[2].toLowerCase();
  const { success } = await env.LINK_LIMITER.limit({
    key: request.headers.get("CF-Connecting-IP") || "local",
  });
  if (!success) return page("Try again in a minute", "", 429);

  const token = randomToken();
  const previousIntent = cookie(request, "-intent");
  const intent = tokenFormat.test(previousIntent) ? previousIntent : randomToken();
  const tokenHash = await hash(token);
  const result = await env.IDENTITY.prepare(
    `
    INSERT INTO magic_links(email, token_hash, intent_hash, sent_at)
    SELECT ?, ?, ?, unixepoch() WHERE ? OR EXISTS (SELECT 1 FROM accounts WHERE email=?)
    OR EXISTS (SELECT 1 FROM reviewers WHERE email=? AND active=1)
    ON CONFLICT(email) DO UPDATE SET token_hash=excluded.token_hash,
      intent_hash=excluded.intent_hash, sent_at=excluded.sent_at
    WHERE magic_links.sent_at <= unixepoch()-60
  `,
  )
    .bind(email, tokenHash, await hash(intent), env.CONTRIBUTOR_SIGNUP === "true", email, email)
    .run();
  if (result.meta.changes) {
    try {
      await env.EMAIL.send({
        to: email,
        from: env.EMAIL_FROM,
        subject: "Sign in to Parley",
        text:
          "Open this link in the browser where you requested it within 15 minutes.\n\n" +
          env.SITE_ORIGIN +
          "/verify#" +
          token,
      });
    } catch {
      await env.IDENTITY.prepare("DELETE FROM magic_links WHERE token_hash=?").bind(tokenHash).run();
      return page("Email delivery is unavailable", "<p>Please try again later.</p>", 503);
    }
  }
  return page("Check your email", "<p>If sign-in is available, a link will arrive shortly.</p>", 200, {
    "Set-Cookie": setCookie("-intent", intent, linkSeconds),
  });
}

export async function verifyLink(request, form, env) {
  const token = form.get("token") || "";
  const intent = cookie(request, "-intent");
  const denied = () =>
    page("Sign-in link unavailable", '<p>Request a new link in <a href="/">this browser</a>.</p>', 403);
  if (!tokenFormat.test(token) || !tokenFormat.test(intent)) return denied();
  const tokenHash = await hash(token);
  const intentHash = await hash(intent);
  const session = randomToken();
  const [login] = await env.IDENTITY.batch([
    env.IDENTITY.prepare(
      `
      INSERT INTO logins(session_hash, email, expires_at)
      SELECT ?, email, unixepoch()+? FROM magic_links
      WHERE token_hash=? AND intent_hash=? AND sent_at > unixepoch()-?
    `,
    ).bind(await hash(session), sessionSeconds, tokenHash, intentHash, linkSeconds),
    env.IDENTITY.prepare("DELETE FROM magic_links WHERE token_hash=? AND intent_hash=?").bind(
      tokenHash,
      intentHash,
    ),
  ]);
  if (!login.meta.changes) return denied();
  const response = redirect("/");
  response.headers.append("Set-Cookie", setCookie("", session, sessionSeconds));
  response.headers.append("Set-Cookie", setCookie("-intent", "", 0));
  return response;
}

export async function signedIn(request, env) {
  const token = cookie(request, "");
  if (!tokenFormat.test(token)) return null;
  return env.IDENTITY.prepare(
    `
    SELECT l.session_hash, x.account_id AS id, CASE WHEN x.account_id IS NOT NULL THEN printf('S%04d',x.speaker_number) END AS code,
           CASE WHEN r.active=1 THEN printf('R%04d',r.reviewer_number) END AS reviewer
    FROM logins l LEFT JOIN login_accounts x ON x.session_hash=l.session_hash
    LEFT JOIN reviewers r ON r.email=l.email
    WHERE l.session_hash=? AND l.expires_at > unixepoch()
  `,
  )
    .bind(await hash(token))
    .first();
}
