// edge-lb-live: the live map on config.live.host (platform/README.md "Live map"). Page views seen by
// edge-lb, CrowdSec's bans and AppSec blocks (the LAPI's http_livemap notification, which edge-lb
// checks on its route live.<zone>/ingest/*: feed.mjs) and Cloudflare's WAF blocks (GraphQL, this
// Worker's cron each minute) go to one Durable Object, which keeps 24 hours in SQLite and
// pushes every event to the open pages over hibernating WebSockets. /full/ (Access; its JWT is
// checked here too) sees addresses, hosts and user agents. The public page never sees a reader's
// address or network, and an attacker's address only as its /24 (IPv6 /48).
import config from "./config.mjs";
import page from "./live.html";
import { clean } from "./clean.mjs";
import { stamp } from "./version.mjs";

const DAY = 86_400_000;
const SOCKETS = { public: 300, full: 20 };
const PER_ADDRESS = 4;
const RECENT = 120;
// Viewers get one message per FLUSH_MS; past FLUSH_MAX events the rest go out merged, with counts.
const FLUSH_MS = 250;
const FLUSH_MAX = 300;
// Blocks only: whoever passes a challenge gets through, so a challenge is not a blocked attack.
const ACTIONS = ["block"];
// Crawlers (feed.mjs BOT) still show on the map, but are not readers: no page view, visitor or online count.
const PEOPLE = "json_extract(j, '$.bot') IS NULL";
const WAF_QUERY = `query ($zones: [string!], $since: Time!, $hour: Time!) { viewer { zones(filter: { zoneTag_in: $zones }) {
  firewallEventsAdaptive(filter: { datetime_geq: $since, action_in: ${JSON.stringify(ACTIONS)} }, limit: 500, orderBy: [datetime_ASC]) {
    datetime action source description sampleInterval rayName clientIP clientCountryName clientAsn clientASNDescription clientRequestHTTPHost clientRequestPath userAgent }
  httpRequestsAdaptiveGroups(filter: { datetime_geq: $hour }, limit: 100, orderBy: [datetimeMinute_ASC]) { count dimensions { datetimeMinute } } } } }`;

let accessKeys = { at: 0, keys: new Map() };
let pageHashes;

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.hostname !== config.live.host) return fetch(request);
    return stamp(request, env, await live(request, env, url));
  },

  // Each cron minute: Cloudflare's WAF blocks and request counts, old events out, fresh totals to every page.
  async scheduled(event, env) {
    await hub(env, "/poll", {}).catch(() => {});
  },
};

async function live(request, env, url) {
  const full = url.pathname === "/full" || url.pathname.startsWith("/full/");
  if (full && !(await accessGranted(request))) return new Response("Forbidden", { status: 403 });
  const path = full ? url.pathname.slice(5) || "/" : url.pathname;
  if (path === "/" && request.method === "GET") return pageResponse(url);
  if (path === "/ws") {
    // Only this page may open it: another site's script would otherwise read the stream with the viewer's Access session.
    if (request.headers.get("upgrade") !== "websocket" || request.headers.get("origin") !== url.origin) return new Response("WebSocket from this page only", { status: 400 });
    const ip = request.headers.get("cf-connecting-ip") || "";
    return hubStub(env).fetch(new Request(`https://live/ws?tag=${full ? "full" : "public"}&ip=${encodeURIComponent(ip)}`, request));
  }
  // /ingest/* is edge-lb's route (feed.mjs): a request for it here means that route is missing.
  return new Response("Not Found", { status: 404 });
}

export class Live {
  constructor(state, env) {
    this.state = state;
    this.env = env;
    this.sql = state.storage.sql;
    this.sql.exec("CREATE TABLE IF NOT EXISTS ev (t INTEGER NOT NULL, k TEXT NOT NULL, n INTEGER NOT NULL, cc TEXT, node TEXT, what TEXT, org TEXT, ip TEXT, rid TEXT UNIQUE, j TEXT NOT NULL)");
    this.sql.exec("CREATE INDEX IF NOT EXISTS ev_t ON ev (t)");
    this.sql.exec("CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT NOT NULL)");
    // The page's keepalive is answered without waking the object.
    state.setWebSocketAutoResponse(new WebSocketRequestResponsePair("ping", "pong"));
    this.pending = [];
  }

  async fetch(request) {
    const url = new URL(request.url);
    if (url.pathname === "/ws") return this.join(url.searchParams.get("tag") === "full" ? "full" : "public", url.searchParams.get("ip") || "");
    const body = await request.json();
    if (url.pathname === "/event") this.add(body);
    else if (url.pathname === "/poll") await this.poll();
    return new Response(null, { status: 204 });
  }

  join(tag, ip) {
    if (this.state.getWebSockets(tag).length >= SOCKETS[tag]) return new Response("Too many viewers", { status: 503 });
    if (ip && this.state.getWebSockets(`ip:${ip}`).length >= PER_ADDRESS) return new Response("Too many tabs", { status: 429 });
    const [client, server] = Object.values(new WebSocketPair());
    this.state.acceptWebSocket(server, ip ? [tag, `ip:${ip}`] : [tag]);
    const full = tag === "full";
    const recent = this.sql.exec("SELECT j FROM ev ORDER BY t DESC LIMIT ?", RECENT).toArray().reverse().map((row) => JSON.parse(row.j));
    const nodes = Object.entries(config.nodes).map(([id, node]) => ({ id, loc: node.location, label: full ? node.name : `${id} ${(node.name.split("-")[2] || "").toUpperCase()}` }));
    server.send(JSON.stringify({ hello: { full, nodes }, stats: this.stats(), ev: full ? recent : recent.map(redact) }));
    return new Response(null, { status: 101, webSocket: client });
  }

  // The page never needs to talk; anything but the keepalive closes it.
  webSocketMessage(ws) {
    ws.close(1008, "send-only");
  }

  webSocketClose(ws) {
    try {
      ws.close(1000);
    } catch {
      // already closed
    }
  }

  add(events) {
    const fresh = events.filter((e) => this.sql.exec(
      "INSERT OR IGNORE INTO ev (t, k, n, cc, node, what, org, ip, rid, j) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
      e.t, e.k, e.n ?? 1, e.cc ?? null, e.node ?? null, e.what ?? null, e.org ?? null, e.ip ?? null, e.rid ?? null, JSON.stringify(e),
    ).rowsWritten > 0);
    if (!fresh.length) return;
    this.pending.push(...fresh);
    this.flushing ??= setTimeout(() => this.flush(), FLUSH_MS);
  }

  flush() {
    clearTimeout(this.flushing);
    this.flushing = undefined;
    const ev = squash(this.pending.splice(0));
    if (ev.length) this.broadcast({ ev }, { ev: ev.map(redact) });
  }

  broadcast(full, pub) {
    const [f, p] = [JSON.stringify(full), JSON.stringify(pub)];
    for (const [tag, text] of [["full", f], ["public", p]]) {
      for (const ws of this.state.getWebSockets(tag)) {
        try {
          ws.send(text);
        } catch {
          // closing: its webSocketClose follows
        }
      }
    }
  }

  async poll() {
    const now = Date.now();
    this.sql.exec("DELETE FROM ev WHERE t < ?", now - DAY);
    if (this.env.LIVE_ANALYTICS_TOKEN && this.env.LIVE_ZONES) {
      try {
        await this.waf(now);
      } catch {
        // Analytics down or the token refused: the other sources keep going; the next minute retries.
      }
    }
    this.flush();
    const stats = this.stats();
    this.broadcast({ stats }, { stats });
  }

  // The last 5 minutes every minute (events reach the dataset late); rayName keeps each one once.
  async waf(now) {
    const response = await fetch("https://api.cloudflare.com/client/v4/graphql", {
      method: "POST",
      headers: { authorization: `Bearer ${this.env.LIVE_ANALYTICS_TOKEN}`, "content-type": "application/json" },
      body: JSON.stringify({ query: WAF_QUERY, variables: { zones: JSON.parse(this.env.LIVE_ZONES), since: iso(now - 300_000), hour: iso(now - 3_600_000) } }),
    });
    const { data } = await response.json();
    const zones = data?.viewer?.zones ?? [];
    const events = zones.flatMap((z) => z.firewallEventsAdaptive).map((e) => clean({ t: Date.parse(e.datetime), k: "w", n: e.sampleInterval, rid: e.rayName,
      ip: e.clientIP, cc: e.clientCountryName, asn: e.clientAsn, org: e.clientASNDescription, what: e.description || e.source, act: e.action,
      host: e.clientRequestHTTPHost, path: e.clientRequestPath, ua: e.userAgent }));
    this.add(events.sort((a, b) => a.t - b.t));
    const minutes = new Map();
    for (const z of zones) for (const g of z.httpRequestsAdaptiveGroups) minutes.set(g.dimensions.datetimeMinute, (minutes.get(g.dimensions.datetimeMinute) ?? 0) + g.count);
    if (zones.length) {
      const rpm = [...minutes].sort(([a], [b]) => (a < b ? -1 : 1)).map(([m, n]) => [Date.parse(m), n]);
      this.sql.exec("INSERT OR REPLACE INTO kv (k, v) VALUES ('rpm', ?)", JSON.stringify(rpm));
    }
  }

  stats() {
    const since = Date.now() - DAY;
    const rows = (query, ...binds) => this.sql.exec(query, since, ...binds).toArray();
    const top = (column, where, limit) =>
      rows(`SELECT ${column} AS key, SUM(n) AS n FROM ev WHERE t > ? AND ${column} IS NOT NULL AND ${where} GROUP BY ${column} ORDER BY n DESC LIMIT ${limit}`).map((r) => [r.key, r.n]);
    const uniq = this.sql.exec(`SELECT COUNT(DISTINCT ip) AS day, COUNT(DISTINCT CASE WHEN t > ? THEN ip END) AS now FROM ev WHERE t > ? AND k = 'v' AND ${PEOPLE}`,
      Date.now() - 300_000, since).toArray()[0];
    return {
      day: Object.fromEntries(rows(`SELECT k, SUM(n) AS n FROM ev WHERE t > ? AND ${PEOPLE} GROUP BY k`).map((r) => [r.k, r.n])),
      uniq: { day: uniq?.day ?? 0, now: uniq?.now ?? 0 },
      visitors: top("cc", `k = 'v' AND ${PEOPLE}`, 8),
      attackers: top("cc", "k != 'v'", 8),
      what: top("what", "k != 'v'", 8),
      orgs: top("org", "k != 'v'", 6),
      nodes: rows(`SELECT node, k, SUM(n) AS n FROM ev WHERE t > ? AND node IS NOT NULL AND ${PEOPLE} GROUP BY node, k`).map((r) => [r.node, r.k, r.n]),
      hours: rows(`SELECT t / 3600000 AS h, k, SUM(n) AS n FROM ev WHERE t > ? AND ${PEOPLE} GROUP BY h, k`).map((r) => [r.h, r.k, r.n]),
      rpm: JSON.parse(this.sql.exec("SELECT v FROM kv WHERE k = 'rpm'").toArray()[0]?.v ?? "[]"),
    };
  }
}

// A flush past FLUSH_MAX: the first ones as they are, the rest one event per kind, country, node and
// reason, counting them (n). The page draws and lists by those counts.
function squash(events) {
  if (events.length <= FLUSH_MAX) return events;
  const merged = new Map();
  for (const e of events.slice(FLUSH_MAX / 2)) {
    const key = `${e.k}|${e.cc}|${e.node}|${e.out}|${e.what}|${e.bot}`, same = merged.get(key);
    if (same) same.n += e.n ?? 1;
    else merged.set(key, { ...e, n: e.n ?? 1 });
  }
  return [...events.slice(0, FLUSH_MAX / 2), ...merged.values()];
}

// What the public page may see of an event.
export function redact(event) {
  const { ip, ua, host, asn, org, rid, ...out } = event;
  if (event.k !== "v") Object.assign(out, { asn, org, ip: ip && mask(ip) });
  if (out.la !== undefined) [out.la, out.lo] = [Math.round(out.la * 10) / 10, Math.round(out.lo * 10) / 10];
  return JSON.parse(JSON.stringify(out));
}

function mask(ip) {
  if (ip.includes(".")) return ip.replace(/\.\d+$/, ".0/24");
  const [head, tail = ""] = ip.split("::");
  const [h, t] = [head ? head.split(":") : [], tail ? tail.split(":") : []];
  return `${[...h, ...Array(Math.max(0, 8 - h.length - t.length)).fill("0"), ...t].slice(0, 3).join(":")}::/48`;
}

async function pageResponse(url) {
  pageHashes ??= Promise.all([/<style>([\s\S]*?)<\/style>/, /<script>([\s\S]*?)<\/script>/].map(async (re) =>
    `'sha256-${btoa(String.fromCharCode(...new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(page.match(re)[1])))))}'`));
  const [style, script] = await pageHashes;
  return new Response(page, {
    headers: {
      "content-type": "text/html; charset=utf-8",
      "cache-control": "no-cache",
      "content-security-policy": `default-src 'none'; script-src ${script}; style-src ${style}; connect-src wss://${url.host}; base-uri 'none'; form-action 'none'; frame-ancestors 'none'`,
      "x-content-type-options": "nosniff",
      "referrer-policy": "no-referrer",
      "x-robots-tag": "noindex",
    },
  });
}

// Access already stopped anyone without a session; this refuses /full/ too if the Access app ever
// stops covering it: a valid RS256 JWT from the team, for this app (aud), not expired.
async function accessGranted(request) {
  const { team, aud } = config.live?.access ?? {};
  const [header, claims, signature] = (request.headers.get("cf-access-jwt-assertion") || "").split(".");
  if (!team || !aud || !signature) return false;
  let h, c;
  try {
    [h, c] = [JSON.parse(text64(header)), JSON.parse(text64(claims))];
  } catch {
    return false;
  }
  const now = Date.now() / 1000;
  if (h.alg !== "RS256" || c.iss !== `https://${team}` || !(c.exp > now) || (c.nbf ?? 0) > now + 60 || ![].concat(c.aud).includes(aud)) return false;
  const key = await accessKey(team, h.kid);
  return !!key && crypto.subtle.verify("RSASSA-PKCS1-v1_5", key, bytes64(signature), new TextEncoder().encode(`${header}.${claims}`));
}

// The team's signing keys, refetched at most once a minute for an unknown kid (Access rotates them).
async function accessKey(team, kid) {
  if (!accessKeys.keys.has(kid) && Date.now() - accessKeys.at > 60_000) {
    const at = Date.now();
    const { keys = [] } = await (await fetch(`https://${team}/cdn-cgi/access/certs`)).json();
    const imported = await Promise.all(keys.map(async (k) => [k.kid, await crypto.subtle.importKey("jwk", k, { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" }, false, ["verify"])]));
    accessKeys = { at, keys: new Map(imported) };
  }
  return accessKeys.keys.get(kid);
}

const bytes64 = (s) => Uint8Array.from(atob(s.replace(/-/g, "+").replace(/_/g, "/").padEnd(Math.ceil(s.length / 4) * 4, "=")), (ch) => ch.charCodeAt(0));
const text64 = (s) => new TextDecoder().decode(bytes64(s));
const iso = (ms) => new Date(ms).toISOString().slice(0, 19) + "Z";

const hubStub = (env) => env.LIVE.get(env.LIVE.idFromName("live"));
const hub = (env, path, body) => hubStub(env).fetch(`https://live${path}`, { method: "POST", body: JSON.stringify(body) });
