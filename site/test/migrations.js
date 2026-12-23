import { readFile, readdir } from "node:fs/promises";

export async function migrate(env) {
  for (const [database, name] of [
    [env.IDENTITY, "identity"],
    [env.DATASET, "dataset"],
  ]) {
    const dir = new URL("../migrations/" + name + "/", import.meta.url);
    for (const file of (await readdir(dir)).filter((f) => f.endsWith(".sql")).sort()) {
      const sql = await readFile(new URL(file, dir), "utf8");
      await database.batch(
        sql
          .split(";")
          .filter((s) => s.trim())
          .map((s) => database.prepare(s)),
      );
    }
  }
}
