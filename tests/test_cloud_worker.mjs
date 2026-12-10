import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { DatabaseSync } from "node:sqlite";
import worker from "../cloud/worker.mjs";

const sqlite = new DatabaseSync(":memory:");
sqlite.exec(await readFile(new URL("../cloud/schema.sql", import.meta.url), "utf8"));
function prepare(query, params = []) {
  return {
    bind: (...args) => prepare(query, args),
    first: async () => sqlite.prepare(query).get(...params),
    all: async () => ({ results: sqlite.prepare(query).all(...params) }),
    run: async () => ({ meta: sqlite.prepare(query).run(...params) }),
  };
}
const DB = { prepare, batch: queries => Promise.all(queries.map(query => query.run())) };
const env = { DB, RUNNER_KEY: "runner-key", DASHBOARD_KEY: "dashboard-key" };
const send = (path, key = "", method = "GET", body) => worker.fetch(new Request(
  "https://bms.example.workers.dev" + path,
  { method, headers: {Authorization: "Bearer " + key}, body: JSON.stringify(body) },
), env);

assert.equal((await send("/api/status")).status, 401);
assert.equal((await send("/internal/checkpoint", env.DASHBOARD_KEY)).status, 401);
const movieSearch = await send("/api/movies/search?q=dune", env.DASHBOARD_KEY);
assert.match((await movieSearch.json()).movies[0].bms_url, /ET00491771$/);
const queued = await send("/api/telegram/test", env.DASHBOARD_KEY, "POST", {telegram_bot_token:"unexpected"});
assert.equal(queued.status, 202);
const {job} = await queued.json();
const checkpoint = await (await send("/internal/checkpoint", env.RUNNER_KEY)).json();
assert.equal(checkpoint.jobs[0].id, job);
assert.deepEqual(JSON.parse(checkpoint.jobs[0].body), {});
const saved = await send("/internal/checkpoint", env.RUNNER_KEY, "PUT", {
  snapshot: "private-checkpoint", dashboard: { watches: [] }, running: true,
  completed: [{id: job, result: {ok:true}, status: 200}],
});
assert.equal(saved.status, 200);
assert.deepEqual(await (await send("/api/jobs/" + job, env.DASHBOARD_KEY)).json(), {ok:true});
assert.deepEqual(await (await send("/api/status", env.DASHBOARD_KEY)).json(), {watches:[], cloud:true});
console.log("Cloud dashboard access, private checkpoints, movie search and queued actions passed.");
