// What edge-lb (page views, CrowdSec alerts) and edge-lb-live (Cloudflare's WAF blocks) both put in
// a live map event. A change here uploads both Workers.
import config from "./config.mjs";

// Every event goes through here: bounded strings, real coordinates, known nodes.
export function clean(e) {
  const out = { t: e.t, k: e.k };
  const limits = { ip: 45, cc: 2, city: 48, org: 64, node: 8, out: 8, host: 80, path: 160, ua: 200, what: 96, act: 24, dur: 16, rid: 40 };
  for (const [key, max] of Object.entries(limits)) if (typeof e[key] === "string" && e[key]) out[key] = e[key].slice(0, max);
  const [la, lo] = [Number(e.la), Number(e.lo)];
  if (Number.isFinite(la) && Number.isFinite(lo) && Math.abs(la) <= 90 && Math.abs(lo) <= 180 && (la || lo)) [out.la, out.lo] = [la, lo];
  const asn = Number(e.asn);
  if (Number.isSafeInteger(asn) && asn > 0) out.asn = asn;
  const n = Math.floor(Number(e.n));
  if (n > 1) out.n = Math.min(n, 1_000_000);
  if (e.bot) out.bot = 1;
  if (out.cc && !/^[A-Z]{2}$/.test(out.cc)) delete out.cc;
  if (out.ip && !/^[0-9a-fA-F:.]+$/.test(out.ip)) delete out.ip;
  if (out.node && !Object.hasOwn(config.nodes, out.node)) delete out.node;
  return out;
}
