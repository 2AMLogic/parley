// Local operator entry point: node report.js [wrangler-config].
// It reads only the dataset database, so it can name a reviewer by code and never by email.
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { getPlatformProxy } from "wrangler";

const other = { en: "es", es: "en" };
const passes = ["first", "second"];
const types = { no_speech: "no usable speech", second_pass: "second pass" };
const empty = { segments: 0, errors: 0, reference: 0, agreements: 0, disagreements: 0 };

// Unicode NFC, lower case, without punctuation or symbols. Accents stay, so a dropped accent counts.
export function normalise(value) {
  return value
    .normalize("NFC")
    .toLowerCase()
    .replace(/[\p{P}\p{S}]/gu, "")
    .replace(/\s+/g, " ")
    .trim();
}

const add = (a, b) => a.map((n, i) => n + b[i]);
const total = ([substitutions, deletions, insertions]) => substitutions + deletions + insertions;

// Substitutions, deletions and insertions that turn `reference` into `hypothesis`, as
// training/asr/wer.py counts them. Either array may hold words or characters.
export function edits(reference, hypothesis) {
  let previous = Array.from({ length: reference.length + 1 }, (_, j) => [0, j, 0]);
  for (let i = 1; i <= hypothesis.length; i++) {
    const current = [[0, 0, i]];
    for (let j = 1; j <= reference.length; j++)
      current.push(
        hypothesis[i - 1] === reference[j - 1]
          ? previous[j - 1]
          : [
              add(previous[j - 1], [1, 0, 0]),
              add(current[j - 1], [0, 1, 0]),
              add(previous[j], [0, 0, 1]),
            ].reduce((best, counts) => (total(counts) < total(best) ? counts : best)),
      );
    previous = current;
  }
  return previous[reference.length];
}

// The last person in a text's provenance, or the reviewer who accepted a model draft unchanged.
function producer(stored, fallback) {
  return (
    JSON.parse(stored)
      .provenance.findLast((entry) => entry.startsWith("human:"))
      ?.slice(6) ?? fallback
  );
}

// One row per reviewer, pass, task type and language. Errors and lengths are summed over the
// segments, and divided only when printed.
export function score(pairs) {
  const rows = new Map();
  const row = (reviewer, pass, type, language) => {
    const key = [reviewer, pass, type, language].join("|");
    if (!rows.has(key)) rows.set(key, { reviewer, pass, type, language, ...empty });
    return rows.get(key);
  };
  const units = (stored, letters) => {
    const value = normalise(JSON.parse(stored).text);
    return letters ? [...value] : value.split(" ").filter(Boolean);
  };
  for (const { language, first_reviewer, second_reviewer, ...pair } of pairs) {
    const sides = [
      [1, first_reviewer],
      [2, second_reviewer],
    ];
    // There is no text to score. Both passes either agree or disagree that there is none.
    if (pair.first_no_speech || pair.second_no_speech) {
      const field = pair.first_no_speech === pair.second_no_speech ? "agreements" : "disagreements";
      for (const [pass, reviewer] of sides) row(reviewer, pass, "no_speech", language)[field]++;
      continue;
    }
    // The second pass is the reference.
    for (const [type, column, tongue, letters] of [
      ["transcription", "transcript", language, false],
      ["translation", "translation", other[language], true],
    ]) {
      const first = units(pair["first_" + column], letters);
      const second = units(pair["second_" + column], letters);
      const found = edits(second, first);
      for (const [pass, reviewer] of [
        [1, producer(pair["first_" + column], first_reviewer)],
        [2, second_reviewer],
      ]) {
        const counted = row(reviewer, pass, type, tongue);
        counted.segments++;
        counted.errors += total(found);
        counted.reference += letters ? Math.max(first.length, second.length) : second.length;
      }
    }
  }
  return [...rows.values()];
}

const id = (row) => [row.reviewer, row.pass, row.type, row.language].join("|");

export async function report(db) {
  const counts = (
    await db
      .prepare(
        "SELECT reviewer, type, language, count(*) AS tasks FROM review_work GROUP BY reviewer, type, language ORDER BY reviewer, type, language",
      )
      .all()
  ).results;
  // A model draft has no reviewer and no time.
  const time = (
    await db
      .prepare(
        "SELECT reviewer, pass, sum(active_seconds) AS seconds FROM review_versions WHERE reviewer IS NOT NULL GROUP BY reviewer, pass ORDER BY reviewer, pass",
      )
      .all()
  ).results;
  const pairs = (await db.prepare("SELECT * FROM second_pass_pairs ORDER BY session, segment").all()).results;
  const agreement = new Map(score(pairs).map((row) => [id(row), row]));
  // Work that no second pass has compared yet keeps its rows, so it reads as no data.
  for (const { reviewer, type, language } of counts) {
    const pass = type === "second_pass" ? 2 : 1;
    for (const [kind, tongue] of type === "second_pass"
      ? [
          ["transcription", language],
          ["translation", other[language]],
        ]
      : type === "no_speech"
        ? []
        : [[type, language]]) {
      const key = [reviewer, pass, kind, tongue].join("|");
      agreement.set(key, agreement.get(key) ?? { reviewer, pass, type: kind, language: tongue, ...empty });
    }
  }
  const order = (a, b) =>
    a.reviewer.localeCompare(b.reviewer) ||
    a.pass - b.pass ||
    a.type.localeCompare(b.type) ||
    a.language.localeCompare(b.language);
  return { counts, time, agreement: [...agreement.values()].sort(order) };
}

function table(headings, rows) {
  const widths = headings.map((heading, i) => Math.max(heading.length, ...rows.map((row) => row[i].length)));
  const line = (cells) =>
    cells
      .map((cell, i) => cell.padEnd(widths[i]))
      .join("  ")
      .trimEnd();
  return [line(headings), ...rows.map(line)].join("\n");
}

const percent = (part, whole) => ((100 * part) / whole).toFixed(1) + " %";
const plural = (count, noun) => `${count} ${noun}${count === 1 ? "" : "s"}`;
const clock = (seconds) =>
  `${Math.floor(seconds / 3600)}:${String(Math.floor((seconds % 3600) / 60)).padStart(2, "0")}:${String(seconds % 60).padStart(2, "0")}`;

function scored(row) {
  if (row.type === "no_speech")
    return `${plural(row.agreements, "agreement")}, ${plural(row.disagreements, "disagreement")}`;
  if (!row.segments) return "no data";
  if (!row.reference) return "no reference text";
  const share = percent(
    row.type === "transcription" ? row.errors : row.reference - row.errors,
    row.reference,
  );
  return row.type === "transcription"
    ? `word error rate ${share} (${plural(row.errors, "error")} in ${plural(row.reference, "word")})`
    : `character similarity ${share} (${plural(row.errors, "edit")} in ${plural(row.reference, "character")})`;
}

export function render({ counts, time, agreement }) {
  return [
    "Parley review report",
    "",
    "Task counts",
    "One row per kind of work. Each is counted once per segment, at its first finished pass.",
    table(
      ["Reviewer", "Type", "Language", "Tasks"],
      counts.map((row) => [row.reviewer, types[row.type] ?? row.type, row.language, String(row.tasks)]),
    ),
    "",
    "Active time",
    "Seconds claimed on saved versions, by reviewer and pass. Time without a later save is not recorded.",
    table(
      ["Reviewer", "Pass", "Time"],
      time.map((row) => [row.reviewer, passes[row.pass - 1], clock(row.seconds)]),
    ),
    "",
    "Agreement between the first and the second pass",
    "A score compares two people and does not say who was right. See docs/review-quality.md.",
    table(
      ["Reviewer", "Pass", "Type", "Language", "Segments", "Score"],
      agreement
        .filter((row) => row.type !== "no_speech" || row.agreements || row.disagreements)
        .map((row) => [
          row.reviewer,
          passes[row.pass - 1],
          types[row.type] ?? row.type,
          row.language,
          // A segment without text is compared by whether both passes found no usable speech.
          String(row.type === "no_speech" ? row.agreements + row.disagreements : row.segments),
          scored(row),
        ]),
    ),
    "",
  ].join("\n");
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  const [configPath = "wrangler.contributors.jsonc"] = process.argv.slice(2);
  if (process.argv.length > 3) throw Error("Usage: node report.js [wrangler-config]");
  const platform = await getPlatformProxy({ configPath });
  try {
    console.log(render(await report(platform.env.DATASET)));
  } finally {
    await platform.dispose();
  }
}
