import { page } from "./pages.js";
import { discardUpload } from "./upload.js";

async function cleanUp(env, code) {
  const queue = env.DATASET;
  const generation = await queue
    .prepare("UPDATE withdrawals SET attempted_at=unixepoch() WHERE code=? RETURNING cleanup_generation")
    .bind(code)
    .first("cleanup_generation");

  // The code is reserved for life. Keep the private acceptance history under its opaque account ID.
  const number = Number(code.slice(1));
  const owner = "SELECT email FROM accounts WHERE speaker_number=?";
  await env.IDENTITY.batch([
    env.IDENTITY.prepare("DELETE FROM logins WHERE email=(" + owner + ")").bind(number),
    env.IDENTITY.prepare("DELETE FROM magic_links WHERE email=(" + owner + ")").bind(number),
    env.IDENTITY.prepare("UPDATE accounts SET email=NULL WHERE speaker_number=?").bind(number),
  ]);

  // Each pass drains one bounded page. Restarting at the prefix also covers a partial delete.
  // The deletion comes first, so that an open upload storage will not end cannot hold it up.
  const listed = await env.AUDIO.list({ prefix: "tracks/" + code + "/", limit: 500 });
  if (listed.objects.length) await env.AUDIO.delete(listed.objects.map((object) => object.key));

  // A track still uploading is the speaker's audio as well: end its upload and drop its state.
  const pending = await queue
    .prepare("SELECT * FROM tracks WHERE speaker=? AND completed_at IS NULL")
    .bind(code)
    .all();
  for (const row of pending.results) await discardUpload(env, queue, row);

  if (listed.truncated) return false;
  // A late upload can requeue this prefix after the list. Only complete the pass we started.
  const completed = await queue
    .prepare(`UPDATE withdrawals SET completed_at=COALESCE(completed_at, unixepoch())
      WHERE code=? AND cleanup_generation=? RETURNING completed_at`)
    .bind(code, generation)
    .first();
  return completed !== null;
}

async function attempt(env, code) {
  try {
    return await cleanUp(env, code);
  } catch {
    // The durable, uncompleted request stays visible to the next scheduled run.
    console.error("Withdrawal cleanup will be retried");
    return false;
  }
}

export async function withdraw(env, code) {
  await env.DATASET.prepare("INSERT INTO withdrawals(code) VALUES (?) ON CONFLICT DO NOTHING")
    .bind(code)
    .run();
  if (await attempt(env, code)) {
    return page(
      "Withdrawal complete",
      "<p>Your stored tracks have been deleted and your speaker code is excluded from future releases.</p>",
    );
  }
  return page(
    "Withdrawal received",
    "<p>Your speaker code is excluded from future releases. Audio deletion is pending.</p>",
    202,
  );
}

export async function scheduled(_event, env) {
  await env.IDENTITY.batch([
    env.IDENTITY.prepare("DELETE FROM magic_links WHERE sent_at <= unixepoch()-900"),
    env.IDENTITY.prepare("DELETE FROM logins WHERE expires_at <= unixepoch()"),
  ]);
  const pending = await env.DATASET.prepare(
    "SELECT code FROM withdrawals WHERE completed_at IS NULL ORDER BY attempted_at, requested_at, code LIMIT 10",
  ).all();
  for (const { code } of pending.results) await attempt(env, code);
}
