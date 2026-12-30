// Saves the staff pages' fixed results, so they show without waiting for the API.
// node save.mjs https://api.example
import { mkdir, readFile, writeFile } from "node:fs/promises";

const api = process.argv[2];
const demo = JSON.parse(await readFile("data/demo.json", "utf8"));
const questions = JSON.parse(await readFile("data/questions.json", "utf8"));
const post = (path, body) =>
  fetch(api + path, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) });

await mkdir("public/saved", { recursive: true });
async function save(name, reply) {
  if (!reply.ok) throw new Error(`${name}: ${reply.status} ${await reply.text()}`);
  const result = await reply.json();
  delete result.sql;
  delete result.run_id;
  await writeFile(`public/saved/${name}.json`, JSON.stringify(result));
}
for (const s of demo.statements) await save(`statement-${s.statement_id}`, await fetch(`${api}/reconciliations/${s.statement_id}`));
for (const c of demo.cases)
  await save(`case-${c.account_id}`, await post("/agent/investigate", { account_id: c.account_id, until: demo.until, days: demo.days }));
for (const [i, question] of questions.entries()) await save(`answer-${i}`, await post("/agent/ask", { question }));
