// Local operator entry point: pair two speakers in a room and fill its card once.
import { execFileSync } from "node:child_process";
import { randomInt } from "node:crypto";
import { existsSync } from "node:fs";
import { resolve } from "node:path";
import { pathToFileURL, fileURLToPath } from "node:url";
import { getPlatformProxy } from "wrangler";

const root = fileURLToPath(new URL("../", import.meta.url));
const speakerFormat = /^S\d{4}$/;

function requireInput(ok, message) {
  if (!ok) throw new Error(message);
}

// One call to the cue-card package fills the card once and shows both roles' halves of that fill.
function session(card, { seed, today, allowUnchecked }) {
  try {
    return JSON.parse(
      execFileSync(
        "python3",
        [
          "-m",
          "scenarios",
          "session",
          existsSync(card) ? resolve(card) : card,
          "--seed",
          String(seed),
          "--today",
          today,
          ...(allowUnchecked ? ["--allow-unchecked"] : []),
        ],
        { cwd: root, encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] },
      ),
    );
  } catch (error) {
    if (error.code === "ENOENT") throw new Error("Python 3 with the scenarios package is needed");
    const unchecked = /^error: card (\S+) is (example|draft):/m.exec(error.stderr ?? "");
    if (unchecked) {
      throw new Error(
        `Card ${unchecked[1]} is ${unchecked[2]}: pair contributors with a production card, or pass --allow-unchecked for a staging session`,
      );
    }
    throw new Error(error.stderr?.trim() || error.message);
  }
}

function language(tag) {
  return tag.split("-")[0].toLowerCase();
}

// Register a session with speaker a as role A and speaker b as role B, and keep the card
// filled for it. Returns the session ID.
export async function pair(env, { a, b, card, seed, today, allowUnchecked = false }) {
  requireInput(
    speakerFormat.test(a ?? "") && speakerFormat.test(b ?? ""),
    "Speaker codes are the letter S followed by four digits",
  );
  requireInput(a !== b, "A session pairs two different speakers");
  requireInput(card, "Name a card: its id, or the path of a card file");
  const filled = session(card, {
    seed: seed ?? randomInt(2 ** 31),
    today: today ?? new Date().toISOString().slice(0, 10),
    allowUnchecked,
  });
  const { results } = await env.DATASET.prepare(
    `
    SELECT s.code, s.first_language, s.split,
           EXISTS (SELECT 1 FROM withdrawals w WHERE w.code=s.code) AS withdrawn
    FROM speakers s WHERE s.code IN (?, ?)
  `,
  )
    .bind(a, b)
    .all();
  const speakers = new Map(results.map((row) => [row.code, row]));
  for (const [code, role] of [
    [a, "A"],
    [b, "B"],
  ]) {
    const speaker = speakers.get(code);
    requireInput(speaker, `Unknown speaker ${code}`);
    requireInput(!speaker.withdrawn, `Speaker ${code} has withdrawn`);
    requireInput(
      language(speaker.first_language) === filled.languages[role],
      `Speaker ${code} speaks ${speaker.first_language}, but role ${role} of card ${filled.card} speaks ${filled.languages[role]}`,
    );
  }
  const [splitA, splitB] = [speakers.get(a).split, speakers.get(b).split];
  requireInput(
    splitA === splitB,
    `The speakers are in different dataset splits (${splitA} and ${splitB}), so their session could never be released`,
  );

  // The session ID is chosen inside its insert, so two pairings cannot take the same one.
  const [registered, room] = (
    await env.DATASET.batch([
      env.DATASET.prepare(
        `
        INSERT INTO sessions(id, speaker_a, speaker_b)
        SELECT (SELECT printf('SE%04d', COALESCE(MAX(CAST(substr(id, 3) AS INTEGER)), 0) + 1) FROM sessions),
               a.code, b.code
        FROM speakers a JOIN speakers b ON a.split=b.split
        WHERE a.code=? AND b.code=? AND a.first_language=? AND b.first_language=?
          AND NOT EXISTS (SELECT 1 FROM withdrawals WHERE code IN (a.code, b.code))
        RETURNING id
      `,
      ).bind(a, b, speakers.get(a).first_language, speakers.get(b).first_language),
      // changes() and last_insert_rowid() refer to the session insert in this batch.
      // A refused pairing must leave older sessions without rooms untouched.
      env.DATASET.prepare(
        `
        INSERT INTO rooms(session, card, card_version, card_fill, half_a, half_b)
        SELECT s.id, ?, ?, ?, ?, ? FROM sessions s
        WHERE changes()=1 AND s.rowid=last_insert_rowid()
        RETURNING session
      `,
      ).bind(
        filled.card,
        filled.version,
        JSON.stringify(filled.fill),
        JSON.stringify(filled.halves.A),
        JSON.stringify(filled.halves.B),
      ),
    ])
  ).map((result) => result.results[0]);
  requireInput(registered, "Speaker eligibility changed before the session could be registered");
  requireInput(room?.session === registered.id, "The room could not be registered");
  return {
    session: registered.id,
    a,
    b,
    card: filled.card,
    version: filled.version,
    status: filled.status,
  };
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  const options = { seed: undefined, today: undefined, allowUnchecked: false };
  const positional = [];
  for (const args = process.argv.slice(2); args.length; ) {
    const arg = args.shift();
    if (arg === "--allow-unchecked") options.allowUnchecked = true;
    else if (arg === "--seed" || arg === "--today") options[arg.slice(2)] = args.shift();
    else positional.push(arg);
  }
  const [a, b, card, configPath = "wrangler.contributors.jsonc"] = positional;
  if (!a || !b || !card || positional.length > 4) {
    throw Error(
      "Usage: node pair.js Snnnn Snnnn <card> [--seed N] [--today YYYY-MM-DD] [--allow-unchecked] [wrangler-config]",
    );
  }
  const platform = await getPlatformProxy({ configPath });
  try {
    const room = await pair(platform.env, { a, b, card, ...options });
    console.log(
      `Room ${room.session}: ${room.a} takes role A and ${room.b} takes role B, with card ${room.card} version ${room.version} (${room.status}).`,
    );
    console.log(
      `Each contributor opens ${platform.env.SITE_ORIGIN ?? ""}/room/${room.session} signed in, with the current terms accepted.`,
    );
  } finally {
    await platform.dispose();
  }
}
