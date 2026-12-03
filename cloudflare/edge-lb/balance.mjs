// What edge-lb (mc-hub, mc-hub-api) and edge-lb-cpa (CLIProxyAPI) both run: node choice, the
// request to a node's tunnel, and the Analytics Engine point. A change here uploads both Workers.
import config from "./config.mjs";

export const RETRY_STATUS = new Set([502, 503, 504, 520, 521, 522, 523, 524, 525, 526, 527, 530]);
export const SAFE = new Set(["GET", "HEAD", "OPTIONS"]);
export const DOWN_MS = 30_000;

// A node that has not sent response headers by then is treated as down and the read races the next
// one (edge-lb keeps waiting for the first too). Origins answer reads in under 0.5 s (p99.9), while
// one Cloudflare location's path to a tunnel can stall a request for 10 s or more (EWR, 2026-11-26).
// The lease (writer, cache version) is re-read from its Durable Object at most leaseMs apart.
// A CLIProxyAPI request every node fails before answering waits holdStepMs and goes round again,
// for up to holdMs after it came (anyNode). Each round asks every node: 5 s apart keeps a client's
// waiting requests under Traefik's 10 requests/s per address and node (public-api-rate-limit).
export const timing = { ttfbMs: 1_000, leaseMs: 30_000, holdMs: 120_000, holdStepMs: 5_000 };

// Isolate-local passive health: a node that just failed is tried last for DOWN_MS.
export const downUntil = new Map();

// Nearest first: a reader is balanced only across the nodes within NEAR_KM of the nearest node that
// is up and weighted (its location: request.cf, from its address); the farther nodes are its
// fallbacks, nearest first. Distance stands in for latency: from Vietnam, Singapore answers in
// ~50 ms and Buffalo in ~220 ms. Without a location (or nodes') every node counts as near.
// Among the near nodes, weighted rendezvous hashing on the client address: a client always lands
// on the same node, so that node's Traefik rate limits and CrowdSec scenarios see all of its
// requests (not a share) and its reads come from one replica; nodes get clients in proportion to
// weight (times the lease's load factor, so a busy node sheds only part of its clients), and a
// node leaving moves only its own clients. Nodes marked down (here, or by the cron's checks) go
// last; weight 0 is a fallback too (retries only).
// Slow start: a node back from down (ramp: since when) takes its clients back over SLOW_START_MS,
// each once its own hash is under the elapsed share; until then it counts as down for that
// client, so a node alone in its region does not get all its readers at once either. With every
// node back at once there is none to spare, and a ramp would only send readers far: none.
const NEAR_KM = 2_000;
export const SLOW_START_MS = 90_000;
export function pickOrder(nodes, client, now = Date.now(), down = [], load = {}, where = null, ramp = {}) {
  if (nodes.every((n) => ramp[n] > 0)) ramp = {};
  const isDown = (n) => downUntil.get(n) > now || down.includes(n) || (ramp[n] > 0 && unit(client + "#" + n) > (now - ramp[n]) / SLOW_START_MS);
  const km = (n) => (where && config.nodes[n].location ? distance(where, config.nodes[n].location) : 0);
  const nearest = Math.min(...nodes.filter((n) => config.nodes[n].weight > 0 && !isDown(n)).map(km));
  const score = (n) => (config.nodes[n].weight > 0 && !(km(n) > nearest + NEAR_KM) ? (-config.nodes[n].weight * (load?.[n] ?? 1)) / Math.log(unit(n + "|" + client)) : 0);
  return nodes
    .map((n) => [n, score(n), isDown(n), km(n)])
    .sort((a, b) => a[2] - b[2] || b[1] - a[1] || a[3] - b[3])
    .map(([n]) => n);
}

// Great-circle distance in km between two [lat, lon] points.
function distance([lat1, lon1], [lat2, lon2]) {
  const r = Math.PI / 180;
  const h = Math.sin(((lat2 - lat1) * r) / 2) ** 2 + Math.cos(lat1 * r) * Math.cos(lat2 * r) * Math.sin(((lon2 - lon1) * r) / 2) ** 2;
  return 12_742 * Math.asin(Math.sqrt(h));
}

// FNV-1a with the murmur3 finalizer, mapped into (0, 1); independent per node.
function unit(text) {
  let h = 0x811c9dc5;
  for (let i = 0; i < text.length; i++) h = Math.imul(h ^ text.charCodeAt(i), 0x01000193);
  h ^= h >>> 16;
  h = Math.imul(h, 0x85ebca6b);
  h ^= h >>> 13;
  h = Math.imul(h, 0xc2b2ae35);
  h ^= h >>> 16;
  return ((h >>> 0) + 0.5) / 4294967296;
}

// signal: the caller's own abort (only without ttfbMs).
export async function send(request, node, site, ttfbMs = 0, cf = {}, signal) {
  const init = { cf: { ...cf, resolveOverride: `${node}-origin.${site.zone}` }, ...(signal && { signal }) };
  if (!ttfbMs) return fetch(request, init);
  // Aborts only while waiting for headers; a streaming body is not cut once they arrive.
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), ttfbMs);
  try {
    return await fetch(request, { ...init, signal: controller.signal });
  } finally {
    clearTimeout(timer);
  }
}

// Alerts and analytics name a node by its host id (n2-oci-sin2-arm-4c24g), which starts with its edge id.
export const named = (n) => config.nodes[n]?.name ?? n;

// Workers Analytics Engine: per node requests, status and time to response headers.
export function metric(env, request, url, meta, status, started) {
  env.METRICS?.writeDataPoint({
    indexes: [meta.node || "edge"],
    blobs: [url.hostname, named(meta.node || "edge"), request.method, meta.outcome],
    doubles: [status, Date.now() - started],
  });
}
