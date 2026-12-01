import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { Database } from 'bun:sqlite';
import { afterEach, beforeEach, test } from 'node:test';
import edgeWorker from '../edge-lb/index.mjs';
import worker, { Live, redact } from '../edge-lb/live.mjs';
import { clean } from '../edge-lb/clean.mjs';
import { visit } from '../edge-lb/feed.mjs';
import config from '../edge-lb/config.mjs';

const HOST = config.live.host;
const NODE = Object.keys(config.nodes)[0];
const NODE_IP = config.nodes[NODE].ip;
const liveKey = createHash('sha256').update('live:node-key').digest('hex');
globalThis.WebSocketRequestResponsePair ??= class {};
globalThis.WebSocketPair ??= class {
  constructor() {
    const socket = () => ({ sent: [], send(m) { this.sent.push(JSON.parse(m)); }, close(code) { this.closed = code; } });
    [this[0], this[1]] = [socket(), socket()];
  }
};

// A Durable Object state over bun:sqlite, with WebSocket tags as the runtime keeps them.
function state() {
  const db = new Database(':memory:');
  const sockets = [];
  const exec = (query, ...binds) => {
    const statement = db.query(query);
    if (/^\s*SELECT/i.test(query)) {
      const rows = statement.all(...binds);
      return { toArray: () => rows, rowsWritten: 0 };
    }
    return { toArray: () => [], rowsWritten: statement.run(...binds).changes };
  };
  return {
    storage: { sql: { exec } },
    setWebSocketAutoResponse() {},
    acceptWebSocket(ws, tags) {
      ws.tags = tags;
      sockets.push(ws);
    },
    getWebSockets: (tag) => sockets.filter((ws) => ws.tags.includes(tag)),
  };
}

let env, posted, realFetch, graphql, certs;
beforeEach(() => {
  posted = [];
  graphql = null;
  certs = null;
  realFetch = globalThis.fetch;
  globalThis.fetch = async (url) => {
    if (String(url).endsWith('/cdn-cgi/access/certs')) return Response.json(certs);
    if (String(url).includes('/graphql')) return Response.json(graphql);
    throw new Error(`unexpected fetch ${url}`);
  };
  const object = new Live(state(), { LIVE_ANALYTICS_TOKEN: 'token', LIVE_ZONES: '["z1"]' });
  env = {
    NODE_KEY: 'node-key',
    object,
    LIVE: {
      idFromName: (name) => name,
      get: () => ({
        fetch: async (input, init) => {
          const request = input instanceof Request ? input : new Request(input, init);
          if (request.method === 'POST') posted.push({ path: new URL(request.url).pathname, body: await request.clone().json() });
          return new URL(request.url).pathname === '/ws' ? new Response(new URL(request.url).search) : object.fetch(request);
        },
      }),
    },
  };
});
afterEach(() => {
  globalThis.fetch = realFetch;
});

const ctx = () => {
  const pending = [];
  return { waitUntil: (p) => pending.push(p), settle: () => Promise.all(pending) };
};
const page = (path, headers = {}) => {
  const request = new Request(`https://thedemontuan.dev${path}`, { headers: { 'sec-fetch-dest': 'document', 'cf-connecting-ip': '198.51.100.7', 'user-agent': 'Mozilla/5.0', ...headers } });
  Object.defineProperty(request, 'cf', { value: { country: 'VN', city: 'Hanoi', latitude: '21.0285', longitude: '105.8542', asn: 7552, asOrganization: 'Viettel' } });
  return request;
};
const site = config.sites['thedemontuan.dev'];

test("a reader's page load becomes one visit; assets, redirects, admin pages, sessions and errors do not", async () => {
  const c = ctx();
  visit(page('/posts/gojo/'), new URL('https://thedemontuan.dev/posts/gojo/'), site, env, c, { node: NODE, outcome: 'origin' }, 200);
  visit(page('/_astro/a.js', { 'sec-fetch-dest': 'script' }), new URL('https://thedemontuan.dev/_astro/a.js'), site, env, c, { node: NODE, outcome: 'origin' }, 200);
  visit(page('/admin/posts'), new URL('https://thedemontuan.dev/admin/posts'), site, env, c, { node: NODE, outcome: 'origin' }, 200);
  visit(page('/', { cookie: '__Host-mch_session=x' }), new URL('https://thedemontuan.dev/'), site, env, c, { node: NODE, outcome: 'origin' }, 200);
  visit(page('/posts/gojo'), new URL('https://thedemontuan.dev/posts/gojo'), site, env, c, { node: NODE, outcome: 'origin' }, 301);
  visit(page('/missing'), new URL('https://thedemontuan.dev/missing'), site, env, c, { node: NODE, outcome: 'origin' }, 404);
  visit(page('/', { 'cf-worker': 'example.com' }), new URL('https://thedemontuan.dev/'), site, env, c, { node: NODE, outcome: 'hit' }, 200);
  await c.settle();
  assert.equal(posted.length, 1);
  // Another zone's Worker fetching the page: on the map as a machine, in no reader total.
  assert.equal(posted[0].body[1].bot, 1);
  assert.deepEqual(posted[0].body[0], { t: posted[0].body[0].t, k: 'v', ip: '198.51.100.7', cc: 'VN', city: 'Hanoi', org: 'Viettel', node: NODE, out: 'origin',
    host: 'thedemontuan.dev', path: '/posts/gojo/', ua: 'Mozilla/5.0', la: 21.0285, lo: 105.8542, asn: 7552 });
});

test('a flood of page loads is one request a second per isolate, and every view still counts', async () => {
  const c = ctx();
  for (let i = 0; i < 26; i++) visit(page(`/p${i}/`), new URL(`https://thedemontuan.dev/p${i}/`), site, env, c, { node: NODE, outcome: 'origin' }, 200);
  visit(page('/', { 'user-agent': 'Googlebot' }), new URL('https://thedemontuan.dev/'), site, env, c, { node: NODE, outcome: 'origin' }, 200);
  await c.settle();
  assert.equal(posted.length, 1);
  const sent = posted[0].body;
  // 20 in full, then one counted event per country, node, outcome and crawler or not.
  assert.deepEqual([sent.length, sent.slice(20).map((e) => [e.n ?? 1, e.bot])], [22, [[6, undefined], [1, 1]]]);
});

test('CrowdSec alerts come only from a node with the derived key, and arrive cleaned', async () => {
  // edge-lb (route live.<zone>/ingest/*) holds NODE_KEY and checks the key; edge-lb-live has neither.
  const send = (ip, key, body) => edgeWorker.fetch(new Request(`https://${HOST}/ingest/crowdsec`, {
    method: 'POST', body: JSON.stringify(body), headers: { 'cf-connecting-ip': ip, authorization: `Bearer ${key}` } }), env, ctx());
  const alert = { scenario: 'crowdsecurity/ssh-bf', ip: '203.0.113.5', cc: 'CN', la: 39.9, lo: 116.4, asn: '4134', org: 'Chinanet', machine: NODE, ban: '4h' };
  assert.equal((await send('203.0.113.99', liveKey, [alert])).status, 403);
  assert.equal((await send(NODE_IP, 'node-key', [alert])).status, 403);
  assert.equal((await send(NODE_IP, liveKey, { not: 'a list' })).status, 400);
  const appsec = { scenario: 'crowdsecurity/appsec-vpatch', ip: '<b>', cc: 'zz', la: 0, lo: 0, machine: 'n99', org: 'x'.repeat(500) };
  assert.equal((await send(NODE_IP, liveKey, [alert, appsec, { ip: '1.1.1.1' }])).status, 204);
  const [ban, block] = posted.at(-1).body;
  assert.deepEqual({ ...ban, t: 0 }, { t: 0, k: 'b', ip: '203.0.113.5', cc: 'CN', org: 'Chinanet', node: NODE, what: 'crowdsecurity/ssh-bf', dur: '4h', la: 39.9, lo: 116.4, asn: 4134 });
  // Not an address, not a country, no coordinates (CrowdSec's 0,0), an unknown machine: dropped, the rest kept and bounded.
  assert.deepEqual({ ...block, t: 0 }, { t: 0, k: 'a', org: 'x'.repeat(64), what: 'crowdsecurity/appsec-vpatch' });
  assert.equal(posted.at(-1).body.length, 2);
  // The live Worker never takes alerts: a 404 there (not edge-lb's 403) means the ingest route is missing.
  const direct = await worker.fetch(new Request(`https://${HOST}/ingest/crowdsec`, { method: 'POST', body: '[]', headers: { 'cf-connecting-ip': NODE_IP, authorization: `Bearer ${liveKey}` } }), env, ctx());
  assert.equal(direct.status, 404);
});

test('the live Worker polls its object each cron minute and stamps smoke checks', async () => {
  await worker.scheduled({}, env);
  assert.equal(posted.at(-1).path, '/poll');
  env.VERSION = { id: 'v-live' };
  const html = await worker.fetch(new Request(`https://${HOST}/`, { headers: { 'x-edge-smoke': '1' } }), env, ctx());
  assert.equal(html.headers.get('x-edge-version'), 'v-live');
  assert.equal((await worker.fetch(new Request(`https://${HOST}/`), env, ctx())).headers.get('x-edge-version'), null);
});

test('the public stream hides readers and cuts attackers to their network; the full one keeps everything', () => {
  const { object } = env;
  const pub = object.join('public', '192.0.2.1') && env.object.state.getWebSockets('public')[0];
  const full = object.join('full', '192.0.2.2') && env.object.state.getWebSockets('full')[0];
  const reader = clean({ t: Date.now(), k: 'v', ip: '198.51.100.7', ua: 'Mozilla/5.0', org: 'Viettel', asn: 7552, cc: 'VN', la: 21.0285, lo: 105.8542, host: 'thedemontuan.dev', path: '/' });
  const v6 = clean({ t: Date.now(), k: 'w', ip: '2001:db8::1', host: 'hermes.thedemontuan.dev', path: '/.env', ua: 'zgrab', cc: 'US', what: 'edge-probe-paths', rid: '8f1c2a3b4d5e6f70' });
  object.add([reader, v6]);
  object.flush();
  const seen = pub.sent.at(-1).ev;
  assert.deepEqual(seen[0], { t: reader.t, k: 'v', cc: 'VN', path: '/', la: 21, lo: 105.9 });
  assert.deepEqual(seen[1], { t: v6.t, k: 'w', cc: 'US', path: '/.env', what: 'edge-probe-paths', ip: '2001:db8:0::/48' });
  assert.deepEqual(full.sent.at(-1).ev, [reader, v6]);
  assert.equal(redact(clean({ t: 1, k: 'b', ip: '203.0.113.5' })).ip, '203.0.113.0/24');
  // The snapshot a new public viewer gets is redacted too.
  object.join('public', '192.0.2.3');
  assert.equal(env.object.state.getWebSockets('public').at(-1).sent[0].ev.some((e) => e.ip === '198.51.100.7' || e.ua), false);
});

test('one address gets at most four sockets; a socket that talks is closed', () => {
  for (let i = 0; i < 4; i++) assert.equal(env.object.join('public', '192.0.2.9').status, 101);
  assert.equal(env.object.join('public', '192.0.2.9').status, 429);
  const ws = env.object.state.getWebSockets('public')[0];
  env.object.webSocketMessage(ws, 'hello');
  assert.equal(ws.closed, 1008);
});

test('viewers get one message per flush; past 300 events the rest come merged with their counts', () => {
  const pub = env.object.join('public', '') && env.object.state.getWebSockets('public')[0];
  const before = pub.sent.length;
  env.object.add(Array.from({ length: 1000 }, (_, i) => clean({ t: Date.now(), k: i % 2 ? 'v' : 'w', ip: `198.51.100.${i % 250}`, cc: i % 4 < 2 ? 'VN' : 'US', what: 'Edge IP bans', rid: `r${i}` })));
  env.object.flush();
  assert.equal(pub.sent.length, before + 1);
  const { ev } = pub.sent.at(-1);
  assert.equal(ev.length, 150 + 4);
  assert.equal(ev.reduce((sum, e) => sum + (e.n ?? 1), 0), 1000);
});

test("each minute: Cloudflare's WAF blocks once per ray, request counts, 24 h kept, totals pushed", async () => {
  const now = Date.now();
  const block = (ray, at) => ({ datetime: new Date(at).toISOString(), action: 'block', source: 'firewallCustom', description: 'Edge IP bans', sampleInterval: 3, rayName: ray,
    clientIP: '203.0.113.5', clientCountryName: 'RU', clientAsn: 12389, clientASNDescription: 'Rostelecom', clientRequestHTTPHost: 'thedemontuan.dev', clientRequestPath: '/wp-login.php', userAgent: 'x' });
  graphql = { data: { viewer: { zones: [{ firewallEventsAdaptive: [block('r1', now - 60_000), block('r2', now - 30_000)],
    httpRequestsAdaptiveGroups: [{ count: 300, dimensions: { datetimeMinute: '2026-12-01T08:39:00Z' } }] }] } } };
  env.object.add([clean({ t: now - 25 * 3_600_000, k: 'b', cc: 'CN', what: 'crowdsecurity/ssh-bf' }),
    clean({ t: now, k: 'v', ip: '198.51.100.8', cc: 'VN', node: NODE }), clean({ t: now, k: 'v', ip: '66.249.66.1', cc: 'US', node: NODE, bot: true })]);
  const pub = env.object.join('public', '') && env.object.state.getWebSockets('public')[0];
  await env.object.poll();
  await env.object.poll();
  const { stats } = pub.sent.at(-1);
  // The crawler's visit is on the map but not in any reader total.
  assert.deepEqual(stats.day, { w: 6, v: 1 });
  assert.deepEqual([stats.uniq, stats.visitors], [{ day: 1, now: 1 }, [['VN', 1]]]);
  assert.deepEqual(stats.nodes, [[NODE, 'v', 1]]);
  assert.deepEqual(stats.attackers, [['RU', 6]]);
  assert.deepEqual(stats.what, [['Edge IP bans', 6]]);
  assert.deepEqual(stats.rpm, [[Date.parse('2026-12-01T08:39:00Z'), 300]]);
  assert.equal(pub.sent.filter((m) => m.ev && !m.hello).flatMap((m) => m.ev).filter((e) => e.k === 'w').length, 2);
});

test('/full/ needs a valid Access JWT for this app; sockets only from the page itself', async () => {
  const { privateKey, publicKey } = await crypto.subtle.generateKey({ name: 'RSASSA-PKCS1-v1_5', modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: 'SHA-256' }, true, ['sign', 'verify']);
  certs = { keys: [{ ...(await crypto.subtle.exportKey('jwk', publicKey)), kid: 'k1' }] };
  const b64 = (v) => Buffer.from(typeof v === 'string' ? v : JSON.stringify(v)).toString('base64url');
  const jwt = async (claims) => {
    const body = `${b64({ alg: 'RS256', kid: 'k1' })}.${b64({ iss: `https://${config.live.access.team}`, aud: [config.live.access.aud], exp: Date.now() / 1000 + 60, ...claims })}`;
    return `${body}.${Buffer.from(await crypto.subtle.sign('RSASSA-PKCS1-v1_5', privateKey, new TextEncoder().encode(body))).toString('base64url')}`;
  };
  const ws = (path, headers) => worker.fetch(new Request(`https://${HOST}${path}`, { headers: { upgrade: 'websocket', origin: `https://${HOST}`, 'cf-connecting-ip': '192.0.2.1', ...headers } }), env, ctx());
  assert.equal((await ws('/full/ws', {})).status, 403);
  assert.equal((await ws('/full/ws', { 'cf-access-jwt-assertion': await jwt({ aud: ['another-app'] }) })).status, 403);
  assert.equal((await ws('/full/ws', { 'cf-access-jwt-assertion': await jwt({ exp: Date.now() / 1000 - 1 }) })).status, 403);
  const forged = (await jwt({})).replace(/\.[^.]+$/, '.' + Buffer.from('nope').toString('base64url'));
  assert.equal((await ws('/full/ws', { 'cf-access-jwt-assertion': forged })).status, 403);
  assert.equal(await (await ws('/full/ws', { 'cf-access-jwt-assertion': await jwt({}) })).text(), '?tag=full&ip=192.0.2.1');
  assert.equal(await (await ws('/ws', {})).text(), '?tag=public&ip=192.0.2.1');
  assert.equal((await ws('/ws', { origin: 'https://evil.example' })).status, 400);
  // The page itself: hashed inline code only.
  const html = await worker.fetch(new Request(`https://${HOST}/`), env, ctx());
  assert.match(html.headers.get('content-security-policy'), /script-src 'sha256-[A-Za-z0-9+/]+=*'; style-src 'sha256-/);
  assert.match(await html.text(), /^<!doctype html>/);
});
