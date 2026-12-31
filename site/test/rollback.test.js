import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { getPlatformProxy } from "wrangler";
import { apply, migrations } from "./migrations.js";

const MIGRATION = "0009_payout.sql";
const DOWN = new URL("../rollback/0009_payout.down.sql", import.meta.url);

test("the payout down-migration restores the schema from before the migration", async () => {
  const platform = await getPlatformProxy({ configPath: "wrangler.contributors.jsonc", persist: false });
  try {
    const db = platform.env.DATASET;
    const statements = async (url) =>
      (await readFile(url, "utf8"))
        .split(";")
        .filter((s) => s.trim())
        .map((s) => db.prepare(s));
    const schema = async () =>
      (await db.prepare("SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name").all()).results;
    const applied = async () =>
      (await db.prepare("SELECT name FROM d1_migrations ORDER BY name").all()).results.map((row) => row.name);

    const files = await migrations("dataset");
    const earlier = files.filter((file) => file < MIGRATION);
    await apply(db, "dataset", earlier);
    // Wrangler's own record of applied migrations.
    await db.prepare("CREATE TABLE d1_migrations (name TEXT UNIQUE)").run();
    await db.batch(earlier.map((file) => db.prepare("INSERT INTO d1_migrations VALUES (?)").bind(file)));
    const before = await schema();

    // Twice, to show that the migration can be applied again after it has been undone.
    for (let round = 0; round < 2; round++) {
      await apply(db, "dataset", [MIGRATION]);
      await db.prepare("INSERT INTO d1_migrations VALUES (?)").bind(MIGRATION).run();
      await db.prepare("INSERT INTO pay_rates VALUES ('recording', '2026-11-01', 1)").run();
      assert.notDeepEqual(await schema(), before);

      await db.batch(await statements(DOWN));
      assert.deepEqual(await schema(), before);
      assert.deepEqual(await applied(), earlier);
    }
  } finally {
    await platform.dispose();
  }
});
