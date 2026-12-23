import { readdir, readFile } from "node:fs/promises";

export async function migrations(name) {
  const dir = new URL("../migrations/" + name + "/", import.meta.url);
  return (await readdir(dir)).filter((file) => file.endsWith(".sql")).sort();
}

export async function apply(db, name, files) {
  const dir = new URL("../migrations/" + name + "/", import.meta.url);
  for (const file of files) {
    const sql = await readFile(new URL(file, dir), "utf8");
    await db.batch(
      sql
        .split(";")
        .filter((s) => s.trim())
        .map((s) => db.prepare(s)),
    );
  }
}

export async function migrate(env) {
  for (const [database, name] of [
    [env.IDENTITY, "identity"],
    [env.DATASET, "dataset"],
  ]) {
    await apply(database, name, await migrations(name));
  }
}
