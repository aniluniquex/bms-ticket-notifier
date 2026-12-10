const JOB_LIFETIME_MS = 30 * 60 * 1000;
const MAX_CHECKPOINT_LENGTH = 1_800_000;
import movieLinks from "../bms_notifier/data/hyderabad_movies.json" with { type: "json" };
const CLOUD_ROUTES = new Map([
  ["/api/watches", "POST"],
  ["/api/discover", "POST"],
  ["/api/seat-layout", "POST"],
  ["/api/settings", "POST"],
  ["/api/telegram/test", "POST"],
  ["/api/monitor/start", "POST"],
  ["/api/monitor/stop", "POST"],
  ["/api/monitor/check-now", "POST"],
]);

function json(body, status = 200) {
  return Response.json(body, { status, headers: { "Cache-Control": "no-store" } });
}

async function authorized(request, key) {
  const authorization = request.headers.get("Authorization") || "";
  if (!key || authorization.length !== key.length + 7) return false;
  const encoder = new TextEncoder();
  const digests = await Promise.all([authorization, "Bearer " + key].map(value =>
    crypto.subtle.digest("SHA-256", encoder.encode(value))));
  const left = new Uint8Array(digests[0]);
  const right = new Uint8Array(digests[1]);
  let different = 0;
  for (let i = 0; i < left.length; i++) different |= left[i] ^ right[i];
  return different === 0;
}

function allowedJob(path, method) {
  if (CLOUD_ROUTES.get(path) === method) return true;
  return (method === "DELETE" && /^\/api\/watches\/[a-z0-9]{10}$/i.test(path)) ||
    (method === "POST" && /^\/api\/watches\/[a-z0-9]{10}\/(toggle|check)$/i.test(path));
}

async function runnerRequest(request, db) {
  const cutoff = Date.now() - JOB_LIFETIME_MS;
  if (request.method === "GET") {
    const row = await db.prepare("SELECT * FROM checkpoint WHERE id = 1").first();
    const queue = await db.prepare(
      "SELECT id, path, method, body FROM jobs WHERE status IS NULL AND created_at > ? ORDER BY created_at, rowid LIMIT 8",
    ).bind(cutoff).all();
    return json({
      snapshot: row?.snapshot || "",
      dashboard: row ? JSON.parse(row.dashboard) : {},
      running: row ? Boolean(row.running) : true,
      jobs: queue.results,
    });
  }
  if (request.method !== "PUT") return json({error: "Unsupported method."}, 405);
  const raw = await request.text();
  if (raw.length > MAX_CHECKPOINT_LENGTH) return json({error: "Checkpoint exceeds the free storage size limit."}, 413);
  const body = JSON.parse(raw);
  const writes = [db.prepare(
    "INSERT INTO checkpoint (id, snapshot, dashboard, running) VALUES (1, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET snapshot=excluded.snapshot, dashboard=excluded.dashboard, running=excluded.running",
  ).bind(body.snapshot, JSON.stringify(body.dashboard), Number(body.running))];
  for (const job of body.completed.slice(0, 8)) {
    writes.push(db.prepare("UPDATE jobs SET result = ?, status = ? WHERE id = ? AND status IS NULL")
      .bind(JSON.stringify(job.result), job.status, job.id));
  }
  writes.push(db.prepare("DELETE FROM jobs WHERE created_at <= ?").bind(cutoff));
  await db.batch(writes);
  return json({ok: true});
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const path = url.pathname;
    try {
      if (request.method === "GET" && (path === "/" || path === "/index.html")) {
        return env.ASSETS.fetch(request);
      }
      if (request.method === "GET" && path === "/api/cloud") return json({cloud: true});
      if (path === "/internal/checkpoint") {
        return await authorized(request, env.RUNNER_KEY) ?
          await runnerRequest(request, env.DB) : json({error: "Unauthorized."}, 401);
      }
      if (!await authorized(request, env.DASHBOARD_KEY)) return json({error: "Enter the dashboard access key."}, 401);
      if (request.method === "GET" && path === "/api/cinemas/hyderabad") {
        return env.ASSETS.fetch(new Request(new URL("/hyderabad_cinemas.json", url)));
      }
      if (request.method === "GET" && path === "/api/movies/search") {
        const query = (url.searchParams.get("q") || "").trim().slice(0, 120);
        if (query.length < 2) return json({movies: [], tmdb: false});
        const known = movieLinks.filter(movie => movie.title.toLowerCase().includes(query.toLowerCase()));
        if (!env.TMDB_READ_TOKEN) return json({movies: known, tmdb: false});
        const endpoint = new URL("https://api.themoviedb.org/3/search/movie");
        endpoint.searchParams.set("query", query);
        const response = await fetch(endpoint, {
          headers: { Authorization: "Bearer " + env.TMDB_READ_TOKEN, Accept: "application/json" },
        });
        if (!response.ok) return json({movies: known, tmdb: false, unavailable: true});
        const payload = await response.json();
        const movies = (payload.results || []).slice(0, 10).map(movie => {
          const title = movie.title;
          const year = (movie.release_date || "").slice(0, 4);
          const linked = movieLinks.find(entry => entry.title === title && entry.year === year);
          const poster = typeof movie.poster_path === "string" && /^\/[a-z0-9]+\.(jpg|png)$/i.test(movie.poster_path)
            ? "https://image.tmdb.org/t/p/w185" + movie.poster_path : "";
          return { title, year, poster, bms_url: linked?.bms_url || "" };
        });
        for (const entry of known) {
          if (!movies.some(movie => movie.bms_url === entry.bms_url)) movies.push(entry);
        }
        return json({movies, tmdb: true});
      }
      if (request.method === "GET" && path === "/api/status") {
        const snapshot = await env.DB.prepare("SELECT dashboard FROM checkpoint WHERE id = 1").first();
        if (snapshot) return json({...JSON.parse(snapshot.dashboard), cloud: true});
        return json({
          cloud: true, watches: [], latest_shows: {}, notifications: [], logs: [],
          settings: { check_interval_sec: 300, telegram_chat_id: "1277852757", seat_fetch_mode: "api" },
          monitor: { running: false, last_error: "Waiting for the first GitHub Actions run." },
        });
      }
      const jobId = path.match(/^\/api\/jobs\/([a-f0-9-]+)$/)?.[1];
      if (request.method === "GET" && jobId) {
        const job = await env.DB.prepare("SELECT status, result FROM jobs WHERE id = ? AND created_at > ?")
          .bind(jobId, Date.now() - JOB_LIFETIME_MS).first();
        if (!job) return json({error: "Request expired. Try again."}, 404);
        return job.status === null ? json({job: jobId}, 202) : json(JSON.parse(job.result), job.status);
      }
      if (!allowedJob(path, request.method)) return json({error: "Endpoint not found."}, 404);

      let body = {};
      if (request.method === "POST" && request.headers.get("Content-Length") !== "0") {
        const raw = await request.text();
        if (raw.length > 12_000) return json({error: "Request too large."}, 413);
        if (raw) body = JSON.parse(raw);
      }
      if (!body || typeof body !== "object" || Array.isArray(body)) return json({error: "Invalid request."}, 400);
      if (path === "/api/settings") body = {check_interval_sec: body.check_interval_sec};
      if (path === "/api/telegram/test") body = {};
      if (path === "/api/seat-layout") body.api_only = true;
      const id = crypto.randomUUID();
      const queued = await env.DB.prepare(
        "INSERT INTO jobs (id, path, method, body, created_at) SELECT ?, ?, ?, ?, ? WHERE (SELECT count(*) FROM jobs WHERE status IS NULL AND created_at > ?) < 24",
      ).bind(id, path, request.method, JSON.stringify(body), Date.now(), Date.now() - JOB_LIFETIME_MS).run();
      if (!queued.meta.changes) return json({error: "Request queue is full. Try again after the next check."}, 429);
      return json({job: id}, 202);
    } catch {
      return json({error: "Cloud request failed. Check the free-tier limits and try again."}, 503);
    }
  },
};
