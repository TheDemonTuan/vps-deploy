// What edge-lb feeds the live map (platform/README.md "Live map"), whose Durable Object lives in the
// Worker edge-lb-live (binding LIVE, script_name edge-lb-live): the page views of its sites, and
// CrowdSec's alerts on the route live.<zone>/ingest/*, which stays here because their key derives
// from NODE_KEY and only edge-lb holds that secret.
import config from "./config.mjs";
import { clean } from "./clean.mjs";

// Page views: each isolate posts once a second, the first VISITS_PER_SECOND in full and the rest
// merged into one counted event (n) per country, node and outcome: a flood of page loads stays one
// Durable Object request a second per isolate and every view is still counted.
const VISITS_PER_SECOND = 20;
// Crawlers still show on the map, but are not readers: no page view, visitor or online count.
const BOT = /bot|crawl|spider|slurp|preview|externalhit|headless|lighthouse|curl|wget|python|go-http|java\//i;
const NODE_IPS = new Set(Object.values(config.nodes).map((node) => node.ip));

let visits = null;

// A reader's page load on a balanced site: a document GET that worked (2xx, or 304 from a revalidation;
// a redirect is not a page), not an admin's or a writer-bound page.
export function visit(request, url, site, env, ctx, meta, status) {
  const rules = config.rules[site.rules];
  if (!env.LIVE || request.method !== "GET" || !status || (status >= 300 && status !== 304) || rules.any_node) return;
  const dest = request.headers.get("sec-fetch-dest");
  if (dest ? dest !== "document" : !(request.headers.get("accept") || "").includes("text/html")) return;
  const cookie = request.headers.get("cookie") || "";
  if (url.pathname.startsWith("/api/") || rules.primary_paths.some((p) => new RegExp(p).test(url.pathname)) ||
    rules.primary_cookies.some((name) => cookie.includes(name + "="))) return;
  const cf = request.cf ?? {};
  const ua = request.headers.get("user-agent") || "";
  // A Worker's fetch() (CF-Worker: its zone) is a machine, and its cf.country is the Cloudflare
  // location it ran in, not a reader's.
  const event = clean({ t: Date.now(), k: "v", ip: request.headers.get("cf-connecting-ip"), cc: cf.country, city: cf.city, la: cf.latitude, lo: cf.longitude,
    asn: cf.asn, org: cf.asOrganization, node: meta.node, out: meta.outcome, host: url.hostname, path: url.pathname, ua,
    bot: BOT.test(ua) || !ua || request.headers.has("cf-worker") });
  if (!visits) {
    const batch = (visits = { list: [], merged: new Map() });
    ctx.waitUntil(new Promise((done) => setTimeout(done, 1000)).then(() => {
      visits = null;
      return hub(env, "/event", [...batch.list, ...batch.merged.values()]);
    }).catch(() => {}));
  }
  if (visits.list.length < VISITS_PER_SECOND) return void visits.list.push(event);
  const key = `${event.cc}|${event.node}|${event.out}|${event.bot}`, same = visits.merged.get(key);
  if (same) same.n = (same.n ?? 1) + 1;
  else visits.merged.set(key, event);
}

// The LAPI node's http_livemap notification: a node's own address and the key derived from NODE_KEY.
export async function ingest(request, env) {
  const key = env.NODE_KEY && (await liveKey(env));
  if (!key || !NODE_IPS.has(request.headers.get("cf-connecting-ip")) || !same(request.headers.get("authorization") || "", `Bearer ${key}`)) {
    return new Response("Forbidden", { status: 403 });
  }
  const text = await request.text();
  if (text.length > 262_144) return new Response("Too large", { status: 413 });
  let alerts;
  try {
    alerts = JSON.parse(text);
  } catch {
    alerts = null;
  }
  if (!Array.isArray(alerts)) return new Response("Expected a JSON array of alerts", { status: 400 });
  const now = Date.now();
  const events = alerts.slice(0, 500).filter((a) => a && typeof a.scenario === "string" && a.scenario).map((a) =>
    clean({ t: now, k: a.scenario.startsWith("crowdsecurity/appsec-") ? "a" : "b", ip: a.ip, cc: a.cc, la: a.la, lo: a.lo, asn: a.asn,
      org: a.org, node: a.machine, what: a.scenario, dur: a.ban }));
  if (events.length) await hub(env, "/event", events);
  return new Response(null, { status: 204 });
}

// What the nodes send as Bearer: derived, so NODE_KEY itself (which can take the lease) never sits in CrowdSec's config.
async function liveKey(env) {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(`live:${env.NODE_KEY}`));
  return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, "0")).join("");
}

function same(a, b) {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

const hub = (env, path, body) => env.LIVE.get(env.LIVE.idFromName("live")).fetch(`https://live${path}`, { method: "POST", body: JSON.stringify(body) });
