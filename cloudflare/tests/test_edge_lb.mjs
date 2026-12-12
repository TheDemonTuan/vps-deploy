import assert from 'node:assert/strict';
import { createHash, createHmac } from 'node:crypto';
import { beforeEach, test } from 'node:test';
import worker, { Lease, _test } from '../edge-lb/index.mjs';
import cpaWorker from '../edge-lb/cpa.mjs';
import { pickOrder } from '../edge-lb/balance.mjs';
import config from '../edge-lb/config.mjs';

// A fixed two-node fleet, whatever hosts/*.yml weigh now: thedemontuan.dev on n1 (primary,
// weight 30) and n2 (weight 70), lease mc-hub-api. index.mjs reads this same object per request.
config.nodes = { n1: { ...config.nodes.n1, weight: 30 }, n2: { ...config.nodes.n2, weight: 70 } };
for (const site of Object.values(config.sites)) site.nodes = site.nodes.filter((n) => n in config.nodes);
let calls, replies, cached, telegrams, queued, points, pending, env, logs;
// The Worker's structured log lines (Workers Logs), parsed.
console.log = (line) => logs.push(JSON.parse(line));
globalThis.caches = {
  default: {
    match: async (request) => cached.get(request.url)?.clone(),
    put: async (request, response) => void cached.set(request.url, new Response(await response.arrayBuffer(), response)),
  },
};
globalThis.fetch = async (request, init = {}) => {
  if (!init.cf) {
    telegrams.push(JSON.parse(init.body).text);
    return new Response('{}');
  }
  const node = init.cf.resolveOverride.split('-origin.')[0];
  calls.push({ node, method: request.method, url: request.url, cf: init.cf, headers: request.headers, cache: request.cache, signal: init.signal });
  let reply = replies[node] ?? 200;
  if (typeof reply === 'function') reply = reply(request, init);
  if (reply instanceof Error) throw reply;
  if (reply instanceof Response || reply instanceof Promise) return reply;
  // A hung origin: no headers until the caller gives up.
  if (reply === 'hang') return new Promise((_, reject) => init.signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError'))));
  return new Response(node, { status: reply });
};
const ctx = { waitUntil: (promise) => pending.push(promise) };
const settle = () => Promise.all(pending.splice(0));
const call = (path, init = {}, client = '203.0.113.9', host = 'thedemontuan.dev') =>
  worker.fetch(new Request(`https://${host}${path}`, { ...init, headers: { 'cf-connecting-ip': client, ...init.headers } }), env, ctx);
const ipAt = (i) => `10.${(i >> 16) & 255}.${(i >> 8) & 255}.${i & 255}`;
const clientOn = (node) => {
  for (let i = 0; ; i++) if (pickOrder(['n1', 'n2'], ipAt(i))[0] === node) return ipAt(i);
};
const leaseCall = (node, body, key = 'node-key') =>
  call('/__edge/lease/mc-hub-api', { method: 'POST', body: JSON.stringify(body), headers: { authorization: `Bearer ${key}` } }, config.nodes[node].ip, 'api.thedemontuan.dev');
const publicJson = (body) => () => new Response(body, { headers: { 'cache-control': 'no-cache', 'content-type': 'application/json' } });

// One Lease per name, as Cloudflare keeps it: the location hint of its first get() (hints), its
// storage and its alarm (a time, or null); alarm() runs it, as Cloudflare would at that time.
function durableObjects() {
  const objects = new Map();
  const hints = new Map();
  return {
    hints,
    idFromName: (name) => name,
    get(id, options) {
      if (!objects.has(id)) {
        hints.set(id, options?.locationHint);
        const data = new Map();
        let alarm = null;
        const storage = {
          get: async (k) => structuredClone(data.get(k)),
          put: async (k, v) => void data.set(k, structuredClone(v)),
          getAlarm: async () => alarm,
          setAlarm: async (at) => void (alarm = at),
        };
        storage.transaction = async (fn) => fn(storage);
        objects.set(id, { lease: new Lease({ storage }, env), storage });
      }
      const { lease, storage } = objects.get(id);
      return { fetch: (url, init) => lease.fetch(new Request(url, init)), alarm: () => lease.alarm(), storage };
    },
  };
}

// One round of health checks from a voter: the cron, or the vantage object of that region.
let voterNow;
const round = (voter) => ((voterNow = voter), voter === 'cron' ? worker.scheduled({}, env) : env.LEASE.get(`vantage:${voter}`).alarm());

beforeEach(() => {
  calls = [];
  replies = {};
  cached = new Map();
  telegrams = [];
  queued = [];
  points = [];
  pending = [];
  logs = [];
  Object.assign(_test.checks ?? {}, { probeMs: 20 });
  Object.assign(_test.budget ?? {}, { tokens: 10 });
  _test.downUntil.clear();
  _test.leases.clear();
  _test.refreshing.clear();
  _test.timing.ttfbMs = 3_000;
  _test.timing.holdMs = 50;
  _test.timing.holdStepMs = 5;
  env = {
    LEASE: durableObjects(),
    WRITES: { send: async (message) => void queued.push(structuredClone(message)) },
    METRICS: { writeDataPoint: (point) => points.push(point) },
    NODE_KEY: 'node-key',
    REPLAY_KEY: 'replay-key',
    TELEGRAM_TOKEN: 'bot',
    TELEGRAM_CHAT_ID: '1',
  };
});

test('a client always gets the same node; clients split by weight; a down node goes last', () => {
  const first = Array.from({ length: 20000 }, (_, i) => pickOrder(['n1', 'n2'], ipAt(i))[0]);
  const share = first.filter((n) => n === 'n2').length / first.length;
  assert.ok(share > 0.68 && share < 0.72, `n2 share ${share}`);
  for (let i = 0; i < 100; i++) assert.equal(pickOrder(['n1', 'n2'], ipAt(i))[0], first[i]);
  const onN2 = clientOn('n2');
  _test.downUntil.set('n2', 10);
  assert.deepEqual(pickOrder(['n1', 'n2'], onN2, 5), ['n1', 'n2']);
  assert.deepEqual(pickOrder(['n1', 'n2'], onN2, 11), ['n2', 'n1']);
});

test('weight 0 drains a node: it is only a fallback', () => {
  config.nodes.n2.weight = 0;
  try {
    for (let i = 0; i < 200; i++) assert.deepEqual(pickOrder(['n1', 'n2'], ipAt(i)), ['n1', 'n2']);
  } finally {
    config.nodes.n2.weight = 70;
  }
});

test('a node back from down ramps in over 90 s: no client at first, about half at 45 s, all by 90 s, none moves back out', () => {
  const t0 = 1_000_000;
  const clients = Array.from({ length: 4000 }, (_, i) => ipAt(i));
  const first = (now, ramp) => clients.map((c) => pickOrder(['n1', 'n2'], c, now, [], {}, null, ramp)[0]);
  const usual = first(t0, {});
  const onN2 = (now) => new Set(first(now, { n2: t0 }).flatMap((n, i) => (n === 'n2' ? [i] : [])));
  const share = usual.filter((n) => n === 'n2').length;
  assert.equal(onN2(t0).size, 0);
  const half = onN2(t0 + 45_000);
  assert.ok(half.size / share > 0.4 && half.size / share < 0.6, `ramped share ${half.size / share}`);
  assert.ok([...half].every((i) => usual[i] === 'n2'));
  const later60 = onN2(t0 + 60_000);
  assert.ok([...half].every((i) => later60.has(i)));
  assert.deepEqual(first(t0 + 90_000, { n2: t0 }), usual);
});

const HANOI = [21.03, 105.85];
const NEW_YORK = [40.71, -74.0];
// n1 in Singapore, n2 in Buffalo for the duration of fn.
async function located(fn) {
  const saved = { n1: config.nodes.n1.location, n2: config.nodes.n2.location, weight: config.nodes.n2.weight };
  config.nodes.n1.location = [1.29, 103.85];
  config.nodes.n2.location = [42.89, -78.88];
  try {
    await fn();
  } finally {
    Object.assign(config.nodes.n1, { location: saved.n1 });
    Object.assign(config.nodes.n2, { location: saved.n2, weight: saved.weight });
  }
}

test('a reader goes to the nodes nearest it; farther ones are fallbacks; drained or down near nodes hand it over', () =>
  located(() => {
    // n2 weighs 70 of 100, yet no reader near Singapore starts there, and none near Buffalo on n1.
    for (let i = 0; i < 200; i++) {
      assert.deepEqual(pickOrder(['n1', 'n2'], ipAt(i), 0, [], {}, HANOI), ['n1', 'n2']);
      assert.deepEqual(pickOrder(['n1', 'n2'], ipAt(i), 0, [], {}, NEW_YORK), ['n2', 'n1']);
    }
    // The near node down: the far one first, the down one last.
    assert.deepEqual(pickOrder(['n1', 'n2'], ipAt(1), 0, ['n2'], {}, NEW_YORK), ['n1', 'n2']);
    // The near node drained (weight 0): it is only a fallback.
    config.nodes.n2.weight = 0;
    assert.deepEqual(pickOrder(['n1', 'n2'], ipAt(1), 0, [], {}, NEW_YORK), ['n1', 'n2']);
  }));

test('a fleet back from down all at once is not ramped: no node is spared, so every reader keeps its usual (nearest) node', () =>
  located(() => {
    const t0 = 1_000_000;
    for (let i = 0; i < 500; i++) {
      for (const where of [null, HANOI, NEW_YORK]) {
        assert.deepEqual(pickOrder(['n1', 'n2'], ipAt(i), t0 + 10_000, [], {}, where, { n1: t0, n2: t0 }),
          pickOrder(['n1', 'n2'], ipAt(i), t0 + 10_000, [], {}, where), `${ipAt(i)} ${where}`);
      }
    }
  }));

test("a read follows the client's location (request.cf) to its nearest node", () =>
  located(async () => {
    const request = new Request('https://thedemontuan.dev/', { headers: { 'cf-connecting-ip': clientOn('n2') } });
    Object.defineProperty(request, 'cf', { value: { latitude: String(HANOI[0]), longitude: String(HANOI[1]) } });
    assert.equal(await (await worker.fetch(request, env, ctx)).text(), 'n1');
  }));

test('writes, admin, sessions and downloads go to the writer; a write sets the sticky cookie', async () => {
  const post = await call('/api/comments', { method: 'POST', body: '{}' });
  assert.match(post.headers.get('set-cookie'), /^__Host-edge-primary=1; Max-Age=15;/);
  await call('/admin/posts');
  await call('/api/dl?f=x');
  await call('/', { headers: { cookie: 'a=1; __Host-mch_session=t' } });
  await call('/', { headers: { cookie: '__Host-edge-primary=1' } });
  assert.deepEqual(calls.map((c) => c.node), ['n1', 'n1', 'n1', 'n1', 'n1']);
  assert.deepEqual(points[0].blobs, ['thedemontuan.dev', 'n1-oci-sin1-arm-4c24g', 'POST', 'origin']);
  assert.equal(points[0].doubles[0], 200);
});

test('a signed-in or sticky read moves to the other node while the writer fails, and back once it is up', async () => {
  replies.n1 = 502;
  const page = await call('/', { headers: { cookie: '__Host-mch_session=t' } }, clientOn('n1'));
  assert.equal(page.status, 200);
  assert.equal(await page.text(), 'n2');
  await call('/', { headers: { cookie: '__Host-edge-primary=1' } });
  // Bound to the writer by its path: still asked first until the cron's checks mark it down.
  await call('/admin/posts', { headers: { cookie: '__Host-edge-primary=1' } });
  assert.deepEqual(calls.map((c) => c.node), ['n1', 'n2', 'n2', 'n1', 'n2']);
  // (the lease's last state, /__edge/lease-state/, is no read)
  assert.deepEqual([...cached.keys()].filter((k) => !k.includes('/__edge/')), []);
  _test.downUntil.clear();
  replies.n1 = 200;
  await call('/', { headers: { cookie: '__Host-mch_session=t' } });
  assert.equal(calls.at(-1).node, 'n1');
});

test('a 204 write (a view count) sets no sticky cookie, so the next read stays balanced', async () => {
  replies.n1 = () => new Response(null, { status: 204 });
  const view = await call('/api/posts/x/views', { method: 'POST', body: '{}' }, clientOn('n2'));
  assert.equal(view.status, 204);
  assert.equal(view.headers.get('set-cookie'), null);
  await call('/', {}, clientOn('n2'));
  assert.deepEqual(calls.map((c) => c.node), ['n1', 'n2']);
});

test('writes over a reader address budget are refused at the edge; reads, nodes, other addresses and a failing limiter pass', async () => {
  const counts = new Map();
  env.WRITE_LIMIT = { limit: async ({ key }) => ({ success: counts.set(key, (counts.get(key) ?? 0) + 1).get(key) <= 2 }) };
  const write = (client) => call('/api/feedback', { method: 'POST', body: '{}' }, client);
  assert.deepEqual([(await write()).status, (await write()).status], [200, 200]);
  const refused = await write();
  assert.equal(refused.status, 429);
  assert.equal(refused.headers.get('retry-after'), '60');
  assert.equal((await refused.json()).error.code, 'RATE_LIMITED');
  assert.equal(calls.length, 2);
  assert.deepEqual(points.at(-1).blobs, ['thedemontuan.dev', 'edge', 'POST', 'limited']);
  assert.equal((await call('/')).status, 200);
  assert.equal((await write('203.0.113.10')).status, 200);
  assert.equal((await write(config.nodes.n2.ip)).status, 200);
  env.WRITE_LIMIT = { limit: async () => { throw new Error('limiter down'); } };
  assert.equal((await write()).status, 200);
  assert.equal(calls.length, 6);
  assert.equal(counts.has(config.nodes.n2.ip), false);
});

test('only a node (or the cron, with the derived pin key) may pin a read; a pinned write still reaches the writer', async () => {
  await call('/healthz', { headers: { 'X-Edge-Node': 'n2' } }, config.nodes.n1.ip);
  await call('/api/comments', { method: 'POST', body: '{}', headers: { 'X-Edge-Node': 'n2' } }, config.nodes.n1.ip);
  await call('/healthz', { headers: { 'X-Edge-Node': 'n2' } }, clientOn('n1'));
  const pin = createHash('sha256').update('pin:node-key').digest('hex');
  await call('/healthz', { headers: { 'X-Edge-Node': 'n2', 'X-Edge-Pin': pin } }, clientOn('n1'));
  await call('/healthz', { headers: { 'X-Edge-Node': 'n2', 'X-Edge-Pin': 'node-key' } }, clientOn('n1'));
  assert.deepEqual(calls.map((c) => c.node), ['n2', 'n1', 'n1', 'n2', 'n1']);
  assert.equal(calls[3].headers.has('x-edge-pin'), false);
  // A pinned read skips Cloudflare's cache, and so does a read the edge cache keeps (/healthz is
  // under its pages: the Worker's copy is the only one); a write does not.
  assert.deepEqual(calls.map((c) => c.cache), ['no-store', 'default', 'no-store', 'no-store', 'no-store']);
  // Its answer names the Cloudflare location that sent it (a check reports where it saw a node),
  // and analytics keep probes apart from readers.
  const probe = new Request('https://api.thedemontuan.dev/healthz', { headers: { 'cf-connecting-ip': clientOn('n1'), 'X-Edge-Node': 'n2', 'X-Edge-Pin': pin } });
  Object.defineProperty(probe, 'cf', { value: { colo: 'SIN' } });
  assert.equal((await worker.fetch(probe, env, ctx)).headers.get('x-edge-colo'), 'SIN');
  assert.equal(points.at(-1).blobs[3], 'pinned');
  assert.equal((await call('/')).headers.get('x-edge-colo'), null);
});

test('a failing node is retried once on the other and then tried last', async () => {
  for (const [first, reply] of [['n1', 502], ['n2', new TypeError('connect')]]) {
    calls = [];
    _test.downUntil.clear();
    replies = { [first]: reply };
    const response = await call('/', {}, clientOn(first));
    assert.equal(response.status, 200);
    assert.deepEqual(calls.map((c) => c.node), [first, first === 'n1' ? 'n2' : 'n1']);
    assert.ok(_test.downUntil.get(first) > Date.now());
  }
});

test('a node that sends no headers in time is abandoned for the other', async () => {
  _test.timing.ttfbMs = 20;
  replies = { n2: 'hang' };
  const response = await call('/', {}, clientOn('n2'));
  assert.equal(await response.text(), 'n1');
  assert.ok(_test.downUntil.get('n2') > Date.now());
});

// Headers after ms (a stalled tunnel), unless the caller gives up first.
const slow = (ms, body = 'slow') => (request, init) => new Promise((resolve, reject) => {
  const timer = setTimeout(() => resolve(new Response(body)), ms);
  init.signal?.addEventListener('abort', () => (clearTimeout(timer), reject(new DOMException('aborted', 'AbortError'))));
});

test('a stalled first node is raced by the next after ttfbMs; the first answer wins, the loser is aborted and nothing is sent twice', async () => {
  _test.timing.ttfbMs = 20;
  replies = { n1: slow(60, 'n1') };
  assert.equal(await (await call('/', {}, clientOn('n1'))).text(), 'n2');
  assert.deepEqual(calls.map((c) => c.node), ['n1', 'n2']);
  assert.equal(calls[0].signal.aborted, true);
  assert.ok(_test.downUntil.get('n1') > Date.now());
  assert.ok(logs.some((l) => l.event === 'hedge' && l.node === 'n2'));
  // A race, not abort-and-retry: the stalled node still wins when it answers first.
  _test.downUntil.clear();
  calls = [];
  replies = { n1: slow(40, 'n1'), n2: slow(40, 'n2') };
  assert.equal(await (await call('/', {}, clientOn('n1'))).text(), 'n1');
  assert.deepEqual(calls.map((c) => c.node), ['n1', 'n2']);
  assert.equal(calls[1].signal.aborted, true);
});

test("aborting the losers leaves the winner's streaming body whole", async () => {
  _test.timing.ttfbMs = 20;
  // n2 streams two parts 30 ms apart, and its body breaks if its own request is aborted.
  replies = {
    n1: 'hang',
    n2: (request, init) => new Response(new ReadableStream({
      start(controller) {
        init.signal?.addEventListener('abort', () => controller.error(new DOMException('aborted', 'AbortError')));
        controller.enqueue(new TextEncoder().encode('first '));
        setTimeout(() => {
          try {
            controller.enqueue(new TextEncoder().encode('second'));
            controller.close();
          } catch {
            // already errored by the abort
          }
        }, 30);
      },
    })),
  };
  const response = await call('/', {}, clientOn('n1'));
  assert.equal(await response.text(), 'first second');
  assert.deepEqual(calls.map((c) => [c.node, c.signal.aborted]), [['n1', true], ['n2', false]]);
});

test('an expired edge copy answers once the last allowed node also ran out of time, and both are aborted', async () => {
  _test.timing.ttfbMs = 20;
  replies = { n1: publicJson('v1'), n2: publicJson('v1') };
  await call('/api/posts?limit=1');
  await settle();
  for (const response of cached.values()) response.headers.set('x-edge-stored', String(Date.now() - 31_000));
  replies = { n1: 'hang', n2: 'hang' };
  calls = [];
  const stale = await call('/api/posts?limit=1');
  assert.equal(stale.headers.get('x-edge-cache'), 'STALE');
  assert.equal(await stale.text(), 'v1');
  assert.deepEqual(calls.map((c) => c.signal.aborted), [true, true]);
});

test('a slow first node that answers before ttfbMs gets no hedge', async () => {
  _test.timing.ttfbMs = 50;
  replies = { n1: slow(10, 'n1') };
  assert.equal(await (await call('/', {}, clientOn('n1'))).text(), 'n1');
  assert.deepEqual(calls.map((c) => c.node), ['n1']);
});

// thedemontuan.dev on four nodes (n3, n4 copies of n1, n2) for the duration of fn.
async function fourNodes(fn) {
  const { nodes } = config;
  const site = config.sites['thedemontuan.dev'];
  const listed = site.nodes;
  config.nodes = { ...nodes, n3: { ...nodes.n1, name: 'n3' }, n4: { ...nodes.n2, name: 'n4' } };
  site.nodes = ['n1', 'n2', 'n3', 'n4'];
  try {
    await fn();
  } finally {
    config.nodes = nodes;
    site.nodes = listed;
  }
}

test('a read tries at most three nodes', () =>
  fourNodes(async () => {
    replies = { n1: 502, n2: 502, n3: 502, n4: 502 };
    assert.equal((await call('/')).status, 503);
    assert.equal(calls.length, 3);
  }));

test("a hashed asset only one node's build has is looked for on every node, without spending the budget; after any other failure three nodes at most", () =>
  fourNodes(async () => {
    const order = pickOrder(['n1', 'n2', 'n3', 'n4'], '203.0.113.9');
    replies = Object.fromEntries(order.map((n, i) => [n, i < 3 ? 404 : 200]));
    const found = await call('/_astro/app.abc.js');
    assert.equal(await found.text(), order[3]);
    assert.deepEqual(calls.map((c) => c.node), order);
    assert.equal(_test.budget.tokens, 10);
    // A gateway's error first: no longer just another build, so three nodes at most.
    let n = 0;
    replies = Object.fromEntries(order.map((node) => [node, () => new Response('', { status: n++ === 0 ? 502 : 404 })]));
    calls = [];
    _test.downUntil.clear();
    assert.equal((await call('/_astro/app.abc.js')).status, 404);
    assert.equal(calls.length, 3);
  }));

test('once the retry budget is spent a read goes to one node only, successes refill it, and a stale copy still answers', async () => {
  _test.budget.tokens = 5;
  replies = { n1: 502 };
  assert.equal((await call('/', {}, clientOn('n1'))).status, 503);
  assert.deepEqual(calls.map((c) => c.node), ['n1']);
  assert.ok(logs.some((l) => l.event === 'budget'));
  replies = {};
  for (let i = 0; i < 5; i++) await call('/', {}, clientOn('n2'));
  _test.downUntil.clear();
  replies = { n1: 502 };
  calls = [];
  assert.equal((await call('/', {}, clientOn('n1'))).status, 200);
  assert.deepEqual(calls.map((c) => c.node), ['n1', 'n2']);
  // Spent again: an expired edge copy answers after the one node failed.
  replies = { n1: publicJson('v1'), n2: publicJson('v1') };
  await call('/api/posts?limit=1');
  await settle();
  for (const response of cached.values()) response.headers.set('x-edge-stored', String(Date.now() - 31_000));
  _test.budget.tokens = 5;
  _test.downUntil.clear();
  replies = { n1: 503, n2: 503 };
  calls = [];
  assert.equal((await call('/api/posts?limit=1')).headers.get('x-edge-cache'), 'STALE');
  assert.equal(calls.length, 1);
});

test('concurrent reads share the budget: two failing reads with one token to spare make one extra attempt', async () => {
  _test.budget.tokens = 6;
  // n2 answers late, so the first read's success cannot refill the budget before the second spends.
  replies = { n1: 502, n2: slow(20, 'n2') };
  const client = clientOn('n1');
  await Promise.all([call('/', {}, client), call('/', {}, client)]);
  assert.equal(calls.length, 3);
});

test('a read with a body (OPTIONS) goes to one node only: its body cannot be sent twice', async () => {
  replies = { n1: 502 };
  await call('/', { method: 'OPTIONS', body: 'x' }, clientOn('n1'));
  assert.deepEqual(calls.map((c) => c.node), ['n1']);
});

test("a loser's answer is cancelled: one that failed before the winner, and one that came after it", async () => {
  _test.timing.ttfbMs = 20;
  const cancelled = [];
  // A body that notes its cancellation (filled only when read); this node ignores aborts (its
  // headers come anyway).
  const answer = (name, status, ms) => () => new Promise((resolve) => setTimeout(() => resolve(new Response(new ReadableStream({
    pull: (controller) => (controller.enqueue(new TextEncoder().encode(name)), controller.close()),
    cancel: () => void cancelled.push(name),
  }, { highWaterMark: 0 }), { status })), ms));
  replies = { n1: answer('n1', 502, 0) };
  assert.equal(await (await call('/', {}, clientOn('n1'))).text(), 'n2');
  _test.downUntil.clear();
  replies = { n1: answer('late', 200, 60) };
  assert.equal(await (await call('/', {}, clientOn('n1'))).text(), 'n2');
  await new Promise((resolve) => setTimeout(resolve, 80));
  assert.deepEqual(cancelled, ['n1', 'late']);
});

// A node that does not route the site yet answers Traefik's 503 (platform/edge/dynamic/zz-unrouted.yml).
test('when every other node fails, the one that only ran out of time for its headers is waited for, not asked twice', async () => {
  _test.timing.ttfbMs = 20;
  replies.n1 = slow(60, 'n1');
  replies.n2 = 503;
  const response = await call('/ads.txt', {}, clientOn('n1'));
  assert.equal(await response.text(), 'n1');
  assert.deepEqual(calls.map((c) => c.node), ['n1', 'n2']);
  // Nothing stalled: the last failure is the answer, nothing is tried twice.
  replies = { n1: 502, n2: 503 };
  calls = [];
  _test.downUntil.clear();
  assert.equal((await call('/ads.txt', {}, clientOn('n1'))).status, 503);
  assert.equal(calls.length, 2);
});

test('a primary_paths read (a download) waits for the writer past the header deadline, even once marked down here; other reads move on', async () => {
  _test.timing.ttfbMs = 20;
  // Headers after 60 ms, unless the caller gives up first.
  replies.n1 = (request, init) => new Promise((resolve, reject) => {
    const timer = setTimeout(() => resolve(new Response('n1')), 60);
    init.signal?.addEventListener('abort', () => (clearTimeout(timer), reject(new DOMException('aborted', 'AbortError'))));
  });
  assert.equal(await (await call('/api/dl?t=x')).text(), 'n1');
  assert.equal(_test.downUntil.has('n1'), false);
  assert.equal(await (await call('/', {}, clientOn('n1'))).text(), 'n2');
  assert.ok(_test.downUntil.get('n1') > Date.now());
  // Only slow, so a replica that refuses downloads is not asked first.
  replies.n2 = 503;
  calls = [];
  assert.equal(await (await call('/api/dl/aclib.js', {}, clientOn('n2'))).text(), 'n1');
  assert.deepEqual(calls.map((c) => c.node), ['n1']);
});

test('public images come from the bucket with the API headers; others fall through', async () => {
  const id = 'a'.repeat(32);
  env.MEDIA = { get: async (key) => (key === `media/${id}.jpg` ? { body: 'jpg', size: 3 } : null) };
  const ok = await call(`/media/${id}.jpg`);
  assert.equal(ok.headers.get('cache-control'), 'public, max-age=31536000, immutable');
  assert.equal(ok.headers.get('etag'), `"${id}"`);
  assert.equal(await ok.text(), 'jpg');
  const fresh = await call(`/media/${id}.jpg`, { headers: { 'If-None-Match': `"${id}"` } });
  assert.equal(fresh.status, 304);
  await call(`/media/${'b'.repeat(32)}.jpg`);
  assert.equal(calls.length, 1);
});

test('a node takes the lease only with its key from its own address, and only once the writer stopped renewing', async () => {
  assert.equal((await leaseCall('n2', { op: 'promote' }, 'guess')).status, 404);
  assert.equal((await call('/__edge/lease/mc-hub-api', { method: 'POST', body: '{"op":"promote"}', headers: { authorization: 'Bearer node-key' } })).status, 404);
  assert.deepEqual(await (await leaseCall('n1', { op: 'beat' })).json(), { writer: 'n1', epoch: 0, version: 0, down: [], load: {}, checked: 0, watch: 'n1', vantages: {}, ramp: {} });
  const refused = await leaseCall('n2', { op: 'promote' });
  assert.equal(refused.status, 409);
  assert.equal((await refused.json()).writer, 'n1');
  assert.equal(telegrams.length, 0);

  const forced = await leaseCall('n2', { op: 'promote', force: true });
  assert.deepEqual(await forced.json(), { writer: 'n2', epoch: 1, version: 1, down: [], load: {}, checked: 0, watch: 'n1', vantages: {}, ramp: {} });
  assert.match(telegrams[0], /n2-oci-sin2-arm-4c24g is now the writer \(was n1-oci-sin1-arm-4c24g, forced\)/);
  _test.leases.clear();
  await call('/api/comments', { method: 'POST', body: '{}' });
  await call('/admin/posts');
  assert.deepEqual(calls.map((c) => c.node), ['n2', 'n2']);
  // The old writer learns it from its next renewal and steps down.
  assert.equal((await (await leaseCall('n1', { op: 'beat' })).json()).writer, 'n2');
});

test("a reader's write is queued while the writer is down and replayed with a signed address", async () => {
  replies = { n1: 530 };
  const views = await call('/api/posts/a-post/views', { method: 'POST', body: '{"visitor":"x"}', headers: { 'content-type': 'application/json', origin: 'https://thedemontuan.dev' } });
  assert.equal(views.status, 202);
  assert.deepEqual(await views.json(), { queued: true });
  assert.equal(queued.length, 1);
  assert.deepEqual(queued[0].headers, { 'content-type': 'application/json' });
  assert.equal(queued[0].ip, '203.0.113.9');
  assert.equal(points[0].blobs[3], 'queued');

  // Not queued: comments and feedback (a captcha token and no dedupe), admin writes (their session
  // would not survive the replay), replays. The reader gets JSON the site shows, and keeps the text.
  for (const [path, headers] of [['/api/posts/a/comments', {}], ['/api/feedback', {}], ['/api/posts/a/comments', { cookie: '__Host-mch_session=t' }],
    ['/api/posts/a/views', { 'x-edge-replay': '1.2.3.4 1 ab' }]]) {
    const refused = await call(path, { method: 'POST', body: '{}', headers });
    assert.equal(refused.status, 503);
    assert.equal(refused.headers.get('retry-after'), '60');
    assert.equal((await refused.json()).error.code, 'WRITER_UNAVAILABLE');
  }
  assert.equal(points.at(-1).blobs[3], 'unavailable');
  // The API's own JSON errors pass (a fenced writer's READ_ONLY, a full push list).
  replies = { n1: () => Response.json({ error: { code: 'QUEUE_FULL' } }, { status: 503 }) };
  assert.equal((await (await call('/api/push/subscribe', { method: 'POST', body: '{}' })).json()).error.code, 'QUEUE_FULL');
  replies = { n1: new TypeError('connect') };
  assert.equal((await call('/api/feedback/7/vote', { method: 'POST', body: '{"vote":true}' })).status, 202);
  assert.equal(queued.length, 2);

  // Replay: still down, then throttled (Traefik counts every replay against the Worker's address),
  // then back.
  const outcomes = [];
  const batch = () => ({
    messages: queued.map((body) => ({ body, attempts: 1, ack: () => outcomes.push('ack'), retry: ({ delaySeconds }) => outcomes.push(delaySeconds) })),
  });
  replies = { n1: 502 };
  await worker.queue(batch(), env);
  replies = { n1: 429 };
  await worker.queue(batch(), env);
  assert.deepEqual(outcomes, [60, 60, 60, 60]);
  calls = [];
  replies = { n1: 201 };
  await worker.queue(batch(), env);
  assert.deepEqual(outcomes.slice(4), ['ack', 'ack']);
  const replay = calls[0];
  assert.equal(replay.url, 'https://thedemontuan.dev/api/posts/a-post/views');
  const [ip, at, mac] = replay.headers.get('x-edge-replay').split(' ');
  assert.equal(ip, '203.0.113.9');
  assert.equal(mac, createHmac('sha256', 'replay-key').update(`${ip} ${at}`).digest('hex'));
});

test('cacheable reads are served from the edge for ttl_seconds, stale when every node fails, and purged after a fanout', async () => {
  replies = { n1: publicJson('v1'), n2: publicJson('v1') };
  assert.equal(await (await call('/api/posts?limit=1')).text(), 'v1');
  await settle();
  const hit = await call('/api/posts?limit=1');
  assert.equal(hit.headers.get('x-edge-cache'), 'HIT');
  assert.equal(hit.headers.get('cache-control'), 'no-cache');
  assert.equal(await hit.text(), 'v1');
  assert.equal(calls.length, 1);

  // Expired: back to the nodes; when both fail, the stored copy.
  for (const response of cached.values()) response.headers.set('x-edge-stored', String(Date.now() - 31_000));
  replies = { n1: 503, n2: new TypeError('connect') };
  const stale = await call('/api/posts?limit=1');
  assert.equal(stale.headers.get('x-edge-cache'), 'STALE');
  assert.equal(await stale.text(), 'v1');

  // The admin's purge: after its fanout the lease's version moves and the old copy is not used.
  const updated = (req) => req.method === 'POST' ? new Response(null, { status: 204 }) : publicJson('v2')();
  replies = { n1: updated, n2: updated };
  _test.downUntil.clear();
  config.rules['mc-hub'].fanout[0].delay_seconds = 0;
  try {
    await call('/admin/revalidate', { method: 'POST', body: '{}', headers: { cookie: '__Host-mch_session=t' } });
    await settle();
  } finally {
    config.rules['mc-hub'].fanout[0].delay_seconds = 8;
  }
  _test.leases.clear();
  assert.equal(await (await call('/api/posts?limit=1')).text(), 'v2');

  // Never stored: no cache headers, private, cookies; never looked up: other paths.
  replies = { n2: () => new Response('x', { headers: { 'cache-control': 'private' } }) };
  await call('/datapack/x/', {}, clientOn('n2'));
  replies = { n2: () => new Response('x') };
  await call('/datapack/y/', {}, clientOn('n2'));
  await settle();
  assert.deepEqual([...cached.keys()].map((k) => new URL(k).pathname).filter((p) => !p.startsWith('/__edge/')), ['/api/posts', '/api/posts']);
});

test("a page's X-Edge-Cache-Control sets its freshness; past it the copy answers at once while one node renews it past Cloudflare's cache", async () => {
  let body = 'v1';
  const page = () => new Response(body, { headers: { 'cache-control': 'public, max-age=0, must-revalidate', 'x-edge-cache-control': 'max-age=120, stale-while-revalidate=600, stale-if-error=86400' } });
  const age = (seconds) => {
    for (const [k, r] of cached) if (!new URL(k).pathname.startsWith('/__edge/')) r.headers.set('x-edge-stored', String(Date.now() - seconds * 1000));
  };
  replies = { n1: page, n2: page };
  assert.equal(await (await call('/datapack/')).text(), 'v1');
  await settle();
  assert.equal(calls[0].cache, 'no-store');
  // Fresh for its max-age (120 s), not ttl_seconds (30 s).
  age(60);
  calls = [];
  assert.equal((await call('/datapack/')).headers.get('x-edge-cache'), 'HIT');
  assert.equal(calls.length, 0);
  // Within stale-while-revalidate: the old copy at once, and one renewal for the readers that
  // come while it runs.
  age(121);
  body = 'v2';
  let release;
  const gate = new Promise((resolve) => (release = resolve));
  replies = { n1: () => gate.then(page), n2: () => gate.then(page) };
  const first = await call('/datapack/');
  const second = await call('/datapack/');
  assert.deepEqual([first.headers.get('x-edge-cache'), await first.text(), await second.text()], ['UPDATING', 'v1', 'v1']);
  assert.equal(points.at(-1).blobs[3], 'updating');
  assert.deepEqual(calls.map((c) => c.cache), ['no-store']);
  release();
  await settle();
  const renewed = await call('/datapack/');
  assert.deepEqual([renewed.headers.get('x-edge-cache'), renewed.headers.get('cache-control'), await renewed.text()], ['HIT', 'public, max-age=0, must-revalidate', 'v2']);
  // A failed renewal keeps the copy, and the next reader tries again.
  age(121);
  replies = { n1: 503, n2: 503 };
  calls = [];
  assert.equal(await (await call('/datapack/')).text(), 'v2');
  await settle();
  assert.equal(await (await call('/datapack/')).text(), 'v2');
  assert.equal(calls.length, 2);
  // Past both: the nodes answer before the reader does.
  age(721);
  body = 'v3';
  replies = { n1: page, n2: page };
  calls = [];
  const fetched = await call('/datapack/');
  assert.deepEqual([fetched.headers.get('x-edge-cache'), await fetched.text(), calls.length], [null, 'v3', 1]);
});

test('a node purges the edge cache from its own address with its key, as mchub-import.sh does after an import', async () => {
  replies = { n1: publicJson('v1'), n2: publicJson('v1') };
  await call('/api/posts?limit=1');
  await settle();
  replies = { n1: publicJson('v2'), n2: publicJson('v2') };
  assert.equal((await leaseCall('n2', { op: 'purge' }, 'wrong-key')).status, 404);
  assert.equal(await (await call('/api/posts?limit=1')).text(), 'v1');
  assert.equal((await leaseCall('n2', { op: 'purge' })).status, 200);
  const fresh = await call('/api/posts?limit=1');
  assert.deepEqual([fresh.headers.get('x-edge-cache'), await fresh.text()], [null, 'v2']);
});

test('hashed assets try the next node on 404 without marking it down, and only successes are cached', async () => {
  replies = { n2: 404 };
  const response = await call('/_astro/app.abc.js', {}, clientOn('n2'));
  assert.equal(await response.text(), 'n1');
  assert.deepEqual(calls.map((c) => c.node), ['n2', 'n1']);
  assert.deepEqual(calls[0].cf.cacheTtlByStatus, { '200-299': 31536000, '300-599': -1 });
  assert.equal(_test.downUntil.has('n2'), false);
  replies = { n1: 404, n2: 404 };
  assert.equal((await call('/_astro/gone.js')).status, 404);
  // Another build is no fault: the next node is asked even with the retry budget spent (a page's
  // dozens of assets during a deploy would spend it at once).
  _test.budget.tokens = 5;
  replies = { n2: 404 };
  assert.equal(await (await call('/_astro/app.abc.js', {}, clientOn('n2'))).text(), 'n1');
  assert.equal(_test.budget.tokens, 5.2);
});

test('the cron checks every node of each leased site and alerts after two failures and on recovery after two good rounds', async () => {
  replies = { n2: 502 };
  await worker.scheduled({}, env);
  assert.equal(telegrams.length, 0);
  await worker.scheduled({}, env);
  // The writer (n1) never renewed the lease here, so that is reported as well.
  assert.equal(telegrams.length, 1);
  assert.match(telegrams[0], /🔴 <b>n2-oci-sin2-arm-4c24g · thedemontuan.dev<\/b>: HTTP 502, seen from cron\. Readers are sent to the other nodes/);
  assert.match(telegrams[0], /🔴 <b>n2-oci-sin2-arm-4c24g · api.thedemontuan.dev<\/b>: HTTP 502/);
  assert.match(telegrams[0], /🔴 <b>Lease<\/b>: writer n1-oci-sin1-arm-4c24g has not renewed the lease/);
  assert.doesNotMatch(telegrams[0], /n1-oci-sin1-arm-4c24g · thedemontuan/);
  replies = {};
  await leaseCall('n1', { op: 'beat' });
  await worker.scheduled({}, env);
  assert.equal(telegrams.length, 1);
  await worker.scheduled({}, env);
  assert.match(telegrams[1], /✅ <b>n2-oci-sin2-arm-4c24g · thedemontuan.dev<\/b>: back to normal, after \d+ min/);
  assert.match(telegrams[1], /✅ <b>Lease<\/b>: back to normal/);
  // Each failing probe is a log line naming its voter.
  assert.ok(logs.some((l) => l.event === 'check' && l.voter === 'cron' && l.node === 'n2' && l.detail === 'HTTP 502'));
});

test('failed invalidation retries only the replica and excludes its stale pages until the next full purge', async () => {
  const rule = config.rules['mc-hub'].fanout[0];
  const delay = rule.delay_seconds;
  const purge = async () => {
    assert.equal((await call('/admin/revalidate', { method: 'POST' })).status, 204);
    await settle();
  };
  const fresh = (r) => r.method === 'POST' ? new Response(null, { status: 204 }) : publicJson('fresh')();
  rule.delay_seconds = 0;
  try {
    replies = { n1: fresh, n2: (r) => r.method === 'POST' ? 503 : publicJson('old')() };
    await purge();
    assert.deepEqual(calls.map((c) => c.node), ['n1', 'n2', 'n2']);
    assert.ok(logs.some((l) => l.event === 'purge-incomplete'));
    assert.equal(await (await call('/explore/', {}, clientOn('n2'))).text(), 'fresh');
    replies.n2 = fresh;
    await purge();
    await call('/explore/', {}, clientOn('n2'));
    assert.equal(calls.at(-1).node, 'n2');
  } finally { rule.delay_seconds = delay; }
});

test('the edge cache key keeps only the query parameters the path reads; the node still gets the full query', async () => {
  replies = { n1: publicJson('v1'), n2: publicJson('v1') };
  await call('/api/posts?limit=1&utm=a');
  await call('/datapack/?x=1');
  await settle();
  calls = [];
  for (const path of ['/api/posts?utm=b&limit=1', '/datapack/?y=2', '/datapack/']) assert.equal((await call(path)).headers.get('x-edge-cache'), 'HIT', path);
  assert.equal(calls.length, 0);
  assert.equal((await call('/api/posts?limit=2&utm=c')).headers.get('x-edge-cache'), null);
  assert.equal(new URL(calls[0].url).search, '?limit=2&utm=c');
});

test('edge keys separate filtered pages and translated posts, but not tracking parameters', async () => {
  const page = (req) => publicJson(new URL(req.url).search)();
  replies = { n1: page, n2: page };
  for (const [path, a, b] of [
    ['/explore/', 'edition=java', 'edition=bedrock'], ['/vi/explore/', 'type=mod', 'v=1.21'],
    ['/pt-BR/community/', 'c=help&sort=top', 'project=demo&page=2'],
    ['/community/showcase/', 'page=1', 'page=2'], ['/api/posts/demo', 'locale=vi', 'locale=en'],
  ]) {
    for (const query of [a, b]) {
      assert.equal(await (await call(`${path}?${query}`)).text(), `?${query}`);
      await settle();
    }
    const hit = await call(`${path}?${a}&utm_source=test`);
    assert.equal(hit.headers.get('x-edge-cache'), 'HIT');
    assert.equal(await hit.text(), `?${a}`);
  }
});

test('an overloaded node (X-Overloaded) hands the read to the next one without being marked down', async () => {
  replies = { n2: () => new Response('busy', { status: 503, headers: { 'x-overloaded': '1', 'retry-after': '1' } }) };
  assert.equal(await (await call('/', {}, clientOn('n2'))).text(), 'n1');
  assert.equal(_test.downUntil.has('n2'), false);
  // n1's gateway page last: the clean 503 (an overloaded node's own shed would pass).
  replies = { n1: 502, n2: () => new Response('busy', { status: 503, headers: { 'x-overloaded': '1' } }) };
  const both = await call('/', {}, clientOn('n2'));
  assert.equal(both.status, 503);
  assert.match(await both.text(), /unavailable for a moment/);
  assert.equal(_test.downUntil.has('n2'), false);
});

test('a busy node sheds part of its readers until its load falls, with an alert each way', async () => {
  const health = (busy) => () => Response.json({ ok: true, busy, active_requests: 1 });
  const factors = async () => (await (await leaseCall('n1', { op: 'beat' })).json()).load;
  await leaseCall('n1', { op: 'beat' });
  replies = { n2: health(2) };
  await worker.scheduled({}, env);
  await worker.scheduled({}, env);
  assert.deepEqual(await factors(), { n2: 0.5 });
  assert.equal(telegrams.length, 1);
  assert.match(telegrams[0], /🟠 <b>n2-oci-sin2-arm-4c24g busy<\/b>: 200% of its capacity in use; it gets 75% of its usual share/);

  // Only n2's clients move, and only some of them.
  const before = Array.from({ length: 4000 }, (_, i) => pickOrder(['n1', 'n2'], ipAt(i))[0]);
  const after = Array.from({ length: 4000 }, (_, i) => pickOrder(['n1', 'n2'], ipAt(i), Date.now(), [], { n2: 0.5 })[0]);
  assert.ok(before.every((n, i) => n === 'n2' || after[i] === 'n1'));
  const share = after.filter((n) => n === 'n2').length / after.length;
  assert.ok(share > 0.5 && share < 0.58, `n2 share ${share}`);
  const moved = ipAt(before.findIndex((n, i) => n === 'n2' && after[i] === 'n1'));
  _test.leases.clear();
  calls = [];
  replies = {};
  await call('/', {}, moved);
  assert.deepEqual(calls.map((c) => c.node), ['n1']);

  replies = { n2: health(0.1) };
  for (let i = 0; i < 12 && Object.keys(await factors()).length; i++) await worker.scheduled({}, env);
  assert.deepEqual(await factors(), {});
  assert.match(telegrams.at(-1), /✅ <b>n2-oci-sin2-arm-4c24g<\/b>: load back to normal/);

  // A node that refuses its check says why (mc-hub-api: disk nearly full).
  replies = { n2: () => Response.json({ ok: false, reason: 'disk: 512 MiB free' }, { status: 503 }) };
  await worker.scheduled({}, env);
  await worker.scheduled({}, env);
  assert.match(telegrams.at(-1), /🔴 <b>n2-oci-sin2-arm-4c24g · api.thedemontuan.dev<\/b>: HTTP 503: disk: 512 MiB free/);
});

test('a read answered 500 is retried on the next node without marking the first one down', async () => {
  replies = { n2: 500 };
  assert.equal(await (await call('/', {}, clientOn('n2'))).text(), 'n1');
  assert.equal(_test.downUntil.has('n2'), false);
  replies = { n1: 500, n2: 500 };
  assert.equal((await call('/')).status, 500);
});

test('clients start on another node while theirs fails its check, return once it ramped back in, and a replica whose follower stopped is read last', () =>
  later(async (clock) => {
    const client = clientOn('n2');
    replies = { n2: 502 };
    await worker.scheduled({}, env);
    await worker.scheduled({}, env);
    replies = {};
    calls = [];
    await call('/', {}, client);
    assert.deepEqual(calls.map((c) => c.node), ['n1']);
    await worker.scheduled({}, env);
    await worker.scheduled({}, env);
    _test.leases.clear();
    calls = [];
    await call('/', {}, client);
    assert.deepEqual(calls.map((c) => c.node), ['n1']);
    // Past SLOW_START_MS every client of n2 is back.
    clock.offset = 90_000;
    _test.leases.clear();
    calls = [];
    await call('/', {}, client);
    assert.deepEqual(calls.map((c) => c.node), ['n2']);
    const now = Math.floor(Date.now() / 1000);
    await leaseCall('n1', { op: 'beat', synced: now });
    assert.deepEqual((await (await leaseCall('n2', { op: 'beat', synced: now - 600 })).json()).down, ['n2']);
    assert.deepEqual((await (await leaseCall('n2', { op: 'beat', synced: now })).json()).down, []);
  }));

test('the lease ramps a node that leaves down, and readers follow the ramp', async () => {
  await beat('n1');
  replies = { n2: failing() };
  await rounds(2);
  const down = await beat('n1');
  assert.deepEqual([down.down, down.ramp], [['n2'], {}]);
  replies = {};
  await rounds(2);
  const state = await beat('n1');
  assert.deepEqual(state.down, []);
  assert.ok(Math.abs(state.ramp.n2 - Date.now()) < 1000);
  // Just back: n2's own clients still read from n1.
  _test.leases.clear();
  calls = [];
  await call('/', {}, clientOn('n2'));
  assert.deepEqual(calls.map((c) => c.node), ['n1']);
});

test('the lease ramps a node whose weight goes from 0 to above 0', async () => {
  await beat('n1');
  config.nodes.n2.weight = 0;
  try {
    await round('cron');
    assert.deepEqual((await beat('n1')).ramp, {});
    config.nodes.n2.weight = 70;
    await round('cron');
    assert.ok(Math.abs((await beat('n1')).ramp.n2 - Date.now()) < 1000);
  } finally {
    config.nodes.n2.weight = 70;
  }
});

test('a renewing writer seen down from one vantage keeps the lease; down by a majority from two vantages for 5 min it hands over to a current replica', () =>
  later(async (clock) => {
    // Both nodes renew every minute and two rounds run per minute; n2 stays current.
    const minute = async (m) => {
      clock.offset = m * 60_000;
      await beat('n1');
      await beat('n2');
      await rounds(2);
    };
    await minute(0);
    const from = (voters) => () => (voters.includes(voterNow) ? failing()() : 200);
    replies = { n1: from(['cron']) };
    for (let m = 1; m <= 8; m++) await minute(m);
    assert.equal((await beat('n2')).writer, 'n1');
    assert.ok(!telegrams.some((t) => t.includes('🔁')));
    // Now three of four see it down (from minute 9): not yet at 4 min, handed over past 5.
    replies = { n1: from(['cron', 'apac', 'enam']) };
    for (let m = 9; m <= 13; m++) await minute(m);
    assert.equal((await beat('n2')).writer, 'n1');
    assert.match(red().find((t) => t.includes('n1-oci-sin1-arm-4c24g · thedemontuan.dev')),
      /is the writer: writes wait, and after 5 min down from two voters at least the edge hands writing to a current replica\./);
    await minute(14);
    const state = await beat('n2');
    assert.deepEqual([state.writer, state.epoch, state.down], ['n2', 1, ['n1']]);
    assert.ok(telegrams.some((t) => /n2-oci-sin2-arm-4c24g is now the writer \(was n1-oci-sin1-arm-4c24g, down for 5 min, seen from cron \(BOM\), apac \(SIN\), enam \(EWR\)\)/.test(t)));
    assert.ok(logs.some((l) => l.event === 'failover' && l.next === 'n2'));
    _test.leases.clear();
    calls = [];
    await call('/api/comments', { method: 'POST', body: '{}' });
    assert.deepEqual(calls.map((c) => c.node), ['n2']);
  }));

test('a writer down from a majority of one voter only (the others silent) keeps the lease', () =>
  later(async (clock) => {
    for (let m = 0; m <= 8; m++) {
      clock.offset = m * 60_000;
      await beat('n1');
      await beat('n2');
      if (m === 1) replies = { n1: failing() };
      await rounds(2, ['cron']);
    }
    const state = await beat('n2');
    assert.deepEqual([state.writer, state.down], ['n1', ['n1']]);
    // The alert says so: one voter alone (the cron while no vantage reports) never moves it.
    assert.match(red().find((t) => t.includes('n1-oci-sin1-arm-4c24g · thedemontuan.dev')),
      /is the writer: writes wait\. Only one voter checks now, and one alone never moves a writer that still renews the lease\./);
  }));

// n1 fails for the given voters only; n2 always answers.
const failingFor = (voters) => () => (voters.includes(voterNow) ? failing()() : 200);

test('a writer two voters see down and two see up keeps the lease, however long', () =>
  later(async (clock) => {
    const minute = async (m) => {
      clock.offset = m * 60_000;
      await beat('n1');
      await beat('n2');
      await rounds(2);
    };
    await minute(0);
    replies = { n1: failingFor(['cron', 'apac', 'enam']) };
    await minute(1);
    // enam sees it up again: two against, two for; the mark stays, but no majority is against it.
    replies = { n1: failingFor(['cron', 'apac']) };
    for (let m = 2; m <= 8; m++) await minute(m);
    const state = await beat('n2');
    assert.deepEqual([state.writer, state.down], ['n1', ['n1']]);
  }));

test('a down mark from before every voter went quiet does not count toward the 5 min: the writer moves 5 min after the checks resume', () =>
  later(async (clock) => {
    const minute = async (m, voters = VOTERS) => {
      clock.offset = m * 60_000;
      await beat('n1');
      await beat('n2');
      await rounds(2, voters);
    };
    await minute(0);
    replies = { n1: failingFor(['cron', 'apac', 'enam']) };
    await minute(1);
    // No check from anyone for 9 min (a rollback in between, or the cron and every vantage stopped).
    for (let m = 2; m <= 10; m++) await minute(m, []);
    for (let m = 11; m <= 15; m++) await minute(m);
    assert.equal((await beat('n2')).writer, 'n1');
    await minute(16);
    assert.equal((await beat('n2')).writer, 'n2');
  }));

test('an old failing round does not count toward two in a row', () =>
  later(async (clock) => {
    await beat('n1');
    replies = { n2: failing() };
    await rounds(1);
    clock.offset = 100_000;
    await beat('n1');
    await rounds(1);
    assert.deepEqual(red(), []);
    assert.deepEqual((await beat('n1')).down, []);
    await rounds(1);
    assert.deepEqual((await beat('n1')).down, ['n2']);
  }));

test('a writer down by a majority for 5 min hands over only to a replica that was current, never to a stale one', () =>
  later(async (clock) => {
    // n2's follower last confirmed it current 20 min ago, until minute 9.
    const minute = async (m, stale) => {
      clock.offset = m * 60_000;
      await beat('n1');
      await beat('n2', stale ? { synced: Math.floor(Date.now() / 1000) - 1200 } : {});
      await rounds(2);
    };
    await minute(0);
    replies = { n1: failingFor(['cron', 'apac', 'enam']) };
    for (let m = 1; m <= 8; m++) await minute(m, true);
    assert.equal((await beat('n2', { synced: Math.floor(Date.now() / 1000) - 1200 })).writer, 'n1');
    assert.ok(telegrams.some((t) => t.includes('Needs a person')));
    await minute(9);
    assert.deepEqual((await beat('n2')).writer, 'n2');
  }));

test('with a floor, a writer down by a majority for 5 min hands over only to a replica holding the floor', () =>
  later(async (clock) => {
    const key = createHash('sha256').update('quorum:node-key').digest('hex');
    const floor = { epoch: 0, txid: '0000000000000042' };
    const below = { epoch: 0, txid: '0000000000000040' };
    replies.n2 = (request) => new URL(request.url).pathname === '/api/_replication'
      ? new Response(null, { status: 204, headers: { 'X-Follower-Epoch': '0', 'X-Follower-Txid': floor.txid } })
      : new Response('{}');
    await beat('n1');
    assert.equal((await leaseCall('n1', { op: 'confirm', ...floor }, key)).status, 204);
    const minute = async (m, position) => {
      clock.offset = m * 60_000;
      await beat('n1');
      await beat('n2', { position });
      await rounds(2);
    };
    await minute(0, below);
    replies.n1 = failingFor(['cron', 'apac', 'enam']);
    for (let m = 1; m <= 8; m++) await minute(m, below);
    assert.equal((await beat('n2', { position: below })).writer, 'n1');
    assert.ok(telegrams.some((t) => /Needs a person.*Even forced promotion requires the last acknowledged position/.test(t)));
    await minute(9, floor);
    const state = await beat('n2', { position: floor });
    assert.deepEqual([state.writer, state.epoch], ['n2', 1]);
  }));

test('a writer that stops renewing hands the lease to the replica holding its data, never to one too far behind', async () => {
  const real = Date.now;
  let offset = 0;
  Date.now = () => real() + offset;
  const beat = async (node, txid) => (await leaseCall(node, { op: 'beat', synced: Math.floor(Date.now() / 1000), txid })).json();
  try {
    await beat('n1', '0000000000000100');
    await beat('n2', '00000000000000f0');
    await worker.scheduled({}, env);
    // n1 still answers its checks but no longer renews (its writer-lease fenced it after 150 s).
    offset = 181_000;
    await beat('n2', '00000000000000f0');
    await worker.scheduled({}, env);
    assert.equal((await beat('n2', '00000000000000f0')).writer, 'n1');
    assert.ok(telegrams.some((t) => /Needs a person<\/b>: writer n1-oci-sin1-arm-4c24g is down \(no lease renewal for 3 min\) and no replica may take over/.test(t)));
    // Within PROMOTE_LAG_TXIDS of what n1 last reported.
    await beat('n2', '00000000000000fc');
    await worker.scheduled({}, env);
    const state = await beat('n2', '00000000000000fc');
    assert.deepEqual([state.writer, state.epoch], ['n2', 1]);
    assert.ok(telegrams.some((t) => /n2-oci-sin2-arm-4c24g is now the writer \(was n1-oci-sin1-arm-4c24g, no lease renewal for 3 min, 4 transactions behind its last report\)/.test(t)));
  } finally {
    Date.now = real;
  }
});

test('only a second durable copy is acknowledged and force cannot elect below that floor', async () => {
  const key = createHash('sha256').update('quorum:node-key').digest('hex');
  const floor = { epoch: 0, txid: '0000000000000042' };
  await leaseCall('n1', { op: 'beat' });
  assert.equal((await leaseCall('n2', { op: 'promote', force: true }, key)).status, 400);
  replies.n2 = (req) => new URL(req.url).pathname === '/api/_replication'
    ? new Response(null, { status: 204, headers: { 'X-Follower-Epoch': '0', 'X-Follower-Txid': floor.txid } })
    : new Response(null, { status: 200 });
  const receipt = await leaseCall('n1', { op: 'confirm', ...floor }, key);
  assert.equal(receipt.status, 204);
  assert.equal((await leaseCall('n1', { op: 'confirm', epoch: 0, txid: '0000000000000040' }, key)).status, 204);
  assert.equal((await call('/api/posts/demo/views', { method: 'POST', body: '{}' })).status, 503);
  assert.equal(queued.length, 0);
  for (const position of [null, { ...floor, txid: '0000000000000040' }, { ...floor, epoch: 1 }]) {
    const refused = await leaseCall('n2', { op: 'promote', force: true, position });
    assert.equal(refused.status, 409);
    assert.deepEqual((await refused.json()).floor, floor);
  }
  const next = await leaseCall('n2', { op: 'promote', force: true, position: floor });
  assert.equal(next.status, 200);
  assert.equal((await next.json()).writer, 'n2');
  assert.equal((await leaseCall('n1', { op: 'confirm', ...floor }, key)).status, 409);
});

test('a current follower confirms without waiting for the other regions; stale answers do not count', async () => {
  const key = createHash('sha256').update('quorum:node-key').digest('hex');
  const floor = { epoch: 0, txid: '0000000000000042' };
  const sites = Object.values(config.sites).filter((s) => s.lease === 'mc-hub-api');
  for (const site of sites) site.nodes.push('n3', 'n4');
  try {
    replies.n2 = 'hang';
    replies.n3 = () => new Response(null, { status: 204, headers: { 'X-Follower-Epoch': '1', 'X-Follower-Txid': floor.txid } });
    let n = 0;
    replies.n4 = () => new Response(null, { status: 204, headers: { 'X-Follower-Epoch': '0', 'X-Follower-Txid': ++n === 1 ? '0000000000000001' : floor.txid } });
    assert.equal((await leaseCall('n1', { op: 'confirm', ...floor }, key)).status, 204);
    assert.equal(n, 2);
    assert.ok(calls.filter((c) => c.node === 'n2').every((c) => c.signal.aborted));
    assert.deepEqual((await beat('n1')).floor, floor);
  } finally {
    for (const site of sites) site.nodes.splice(-2);
  }
});

test('a writer without a durable follower cannot confirm', async () => {
  const key = createHash('sha256').update('quorum:node-key').digest('hex');
  const confirmation = await leaseCall('n1', { op: 'confirm', epoch: 0, txid: '0000000000000042' }, key);
  assert.equal(confirmation.status, 503);
  assert.equal((await (await leaseCall('n1', { op: 'beat' })).json()).floor, undefined);
}, { timeout: 6000 });

// Where each voter's probes left from (their answers' X-Edge-Colo).
const COLO = { cron: 'BOM', apac: 'SIN', enam: 'EWR', weur: 'AMS' };
const VOTERS = ['cron', 'apac', 'enam', 'weur'];
const rounds = async (n, voters = VOTERS) => {
  for (let i = 0; i < n; i++) for (const voter of voters) await round(voter);
};
const beat = async (node, extra = {}) => (await leaseCall(node, { op: 'beat', synced: Math.floor(Date.now() / 1000), ...extra })).json();
const failing = (status = 502) => () => new Response('', { status, headers: { 'x-edge-colo': COLO[voterNow] } });
const red = () => telegrams.filter((t) => t.includes('🔴'));
// Date.now moved by offset ms for the duration of fn.
async function later(fn) {
  const real = Date.now;
  const clock = { offset: 0 };
  Date.now = () => real() + clock.offset;
  try {
    await fn(clock);
  } finally {
    Date.now = real;
  }
}

test('the cron arms one vantage per region, each created with its location hint, and a vantage re-arms itself every round', async () => {
  await worker.scheduled({}, env);
  assert.deepEqual(Object.fromEntries([...env.LEASE.hints].filter(([id]) => id.startsWith('vantage:'))),
    { 'vantage:apac': 'apac', 'vantage:enam': 'enam', 'vantage:weur': 'weur' });
  const apac = env.LEASE.get('vantage:apac');
  assert.ok(Math.abs((await apac.storage.getAlarm()) - Date.now()) < 1000);
  // Armed already: the cron's next call leaves its alarm alone, and writes nothing.
  await apac.storage.setAlarm(42);
  const puts = [];
  const put = apac.storage.put;
  apac.storage.put = async (k, v) => (puts.push(k), put(k, v));
  await worker.scheduled({}, env);
  assert.equal(await apac.storage.getAlarm(), 42);
  assert.deepEqual(puts, []);
  calls = [];
  await round('apac');
  assert.ok(Math.abs((await apac.storage.getAlarm()) - Date.now() - 30_000) < 1000);
  assert.deepEqual(calls.map((c) => `${c.node} ${new URL(c.url).host}${new URL(c.url).pathname} ${c.headers.get('x-edge-node')} ${c.cache}`).sort(), [
    'n1 api.thedemontuan.dev/healthz n1 no-store', 'n1 thedemontuan.dev/healthz n1 no-store',
    'n2 api.thedemontuan.dev/healthz n2 no-store', 'n2 thedemontuan.dev/healthz n2 no-store']);
  // The lease's own object never runs rounds.
  const lease = env.LEASE.get('mc-hub-api');
  await lease.alarm();
  assert.equal(await lease.storage.getAlarm(), null);
});

test('a node stalled from one vantage only stays up for readers and raises no alert (BOM, 2026-12-03)', async () => {
  await beat('n1');
  replies = { n2: () => (voterNow === 'cron' ? 'hang' : 200) };
  await rounds(4);
  assert.deepEqual(red(), []);
  assert.deepEqual((await beat('n1')).down, []);
  _test.leases.clear();
  calls = [];
  assert.equal(await (await call('/', {}, clientOn('n2'))).text(), 'n2');
});

test('a node down from a majority for two rounds goes last for every reader, with one alert naming each vantage and colo; two good rounds bring one ✅', async () => {
  await beat('n1');
  replies = { n2: failing() };
  await rounds(1);
  assert.deepEqual(telegrams, []);
  await rounds(1);
  assert.equal(red().length, 1);
  assert.match(red()[0], /🔴 <b>n2-oci-sin2-arm-4c24g · thedemontuan.dev<\/b>: HTTP 502, seen from cron \(BOM\), apac \(SIN\), enam \(EWR\)\. Readers are sent/);
  assert.match(red()[0], /n2-oci-sin2-arm-4c24g · api.thedemontuan.dev/);
  assert.deepEqual((await beat('n1')).down, ['n2']);
  assert.ok(logs.some((l) => l.event === 'down' && l.check === 'n2 thedemontuan.dev'));
  replies = {};
  await rounds(1);
  assert.equal(telegrams.length, 1);
  await rounds(1);
  assert.equal(telegrams.filter((t) => t.includes('✅')).length, 1);
  assert.match(telegrams.at(-1), /✅ <b>n2-oci-sin2-arm-4c24g · thedemontuan.dev<\/b>: back to normal/);
  assert.deepEqual((await beat('n1')).down, []);
});

test('a flapping node (fails every other round) is never marked down, and once down needs two good rounds in a row', async () => {
  await beat('n1');
  for (let i = 0; i < 6; i++) {
    replies = i % 2 ? {} : { n2: failing() };
    await rounds(1);
  }
  assert.deepEqual(red(), []);
  assert.deepEqual((await beat('n1')).down, []);
  replies = { n2: failing() };
  await rounds(2);
  for (const reply of [{}, { n2: failing() }, {}, { n2: failing() }]) {
    replies = reply;
    await rounds(1);
  }
  assert.deepEqual((await beat('n1')).down, ['n2']);
  assert.equal(telegrams.filter((t) => t.includes('✅')).length, 0);
});

test('a timeout is re-probed at once; an answer the second time counts as up', async () => {
  await beat('n1');
  let first;
  replies = { n2: (request) => (first.has(request.url) ? 200 : (first.add(request.url), 'hang')) };
  for (let i = 0; i < 3; i++) {
    first = new Set();
    calls = [];
    await round('cron');
    assert.equal(calls.filter((c) => c.node === 'n2').length, 4);
  }
  assert.deepEqual((await beat('n1')).down, []);
  assert.deepEqual(red(), []);
});

test('a vantage silent for 3 min is alerted once and stops voting; with no check from anyone for 3 min nothing is down', () =>
  later(async (clock) => {
    await beat('n1');
    await rounds(1);
    clock.offset = 150_000;
    await beat('n1');
    await rounds(1, ['cron', 'apac', 'weur']);
    assert.deepEqual(red(), []);
    clock.offset = 200_000;
    await beat('n1');
    // enam has been silent for 200 s; the other three decide alone.
    replies = { n2: failing() };
    await rounds(2, ['cron', 'apac', 'weur']);
    const silent = red().filter((t) => t.includes('Health checks from enam'));
    assert.equal(silent.length, 1);
    assert.match(silent[0], /🔴 <b>Health checks from enam<\/b>: none for 3 min; the other vantages decide meanwhile/);
    assert.deepEqual((await beat('n1')).down, ['n2']);
    await round('enam');
    assert.ok(telegrams.some((t) => /✅ <b>Health checks from enam<\/b>/.test(t)));
    // Nobody checks for 3 min: n2's mark expires.
    clock.offset = 200_000 + 181_000;
    assert.deepEqual((await beat('n1')).down, []);
  }));

test('every lease answer carries checked, watch and each vantage colo and rtt', async () => {
  await beat('n2');
  await beat('n1');
  replies = { n2: () => new Response('{}', { headers: { 'x-edge-colo': 'BOM' } }) };
  await round('cron');
  const state = await beat('n1');
  assert.ok(Math.abs(state.checked - Date.now()) < 1000);
  assert.equal(state.watch, 'n1');
  assert.equal(state.vantages.cron.colo, 'BOM');
  assert.equal(typeof state.vantages.cron.rtt.n2, 'number');
});

test("only the cron's reports move load factors", async () => {
  const health = (busy) => () => Response.json({ ok: true, busy });
  await beat('n1');
  replies = { n2: health(2) };
  await round('cron');
  await round('cron');
  assert.deepEqual((await beat('n1')).load, { n2: 0.5 });
  await rounds(2, ['apac', 'enam']);
  assert.deepEqual((await beat('n1')).load, { n2: 0.5 });
});

test("a read every node fails with no stale copy gets a clean 503 with Retry-After: JSON on api. and /api/, HTML for pages; the app's own answers pass", async () => {
  replies = { n1: new TypeError('connect'), n2: new TypeError('connect') };
  const page = await call('/');
  assert.deepEqual([page.status, page.headers.get('retry-after'), page.headers.get('cache-control')], [503, '30', 'no-store']);
  assert.match(page.headers.get('content-type'), /^text\/html/);
  assert.equal(points.at(-1).blobs[3], 'unavailable');
  assert.ok(logs.some((l) => l.event === 'unavailable' && l.error === 'TypeError: connect'));
  for (const [path, host] of [['/healthz', 'api.thedemontuan.dev'], ['/api/posts/a', 'thedemontuan.dev']]) {
    const api = await call(path, {}, '203.0.113.9', host);
    assert.equal(api.status, 503);
    assert.equal((await api.json()).error.code, 'UNAVAILABLE');
  }
  // A gateway's error page (the tunnel's, Traefik's) is replaced too.
  replies = { n1: 502, n2: 530 };
  _test.downUntil.clear();
  const gateway = await call('/');
  assert.equal(gateway.status, 503);
  assert.match(await gateway.text(), /unavailable for a moment/);
  assert.match(logs.at(-1).error, /^Error: HTTP 5\d\d$/);
  // The app's own: JSON, a 500, an overloaded node's shed.
  _test.downUntil.clear();
  replies = { n1: () => Response.json({ error: { code: 'READ_ONLY' } }, { status: 503 }), n2: () => Response.json({ error: { code: 'READ_ONLY' } }, { status: 503 }) };
  assert.equal((await (await call('/ads.txt')).json()).error.code, 'READ_ONLY');
});

test("an isolate that cannot reach the Lease uses this location's last known writer, not the registry primary", async () => {
  await leaseCall('n2', { op: 'promote', force: true });
  _test.leases.clear();
  await call('/');
  await settle();
  _test.leases.clear();
  env.LEASE.get = () => {
    throw new Error('unreachable');
  };
  calls = [];
  await call('/api/comments', { method: 'POST', body: '{}' });
  assert.deepEqual(calls.map((c) => c.node), ['n2']);
  // Nothing known at this location: the registry's primary, as before.
  cached.clear();
  _test.leases.clear();
  calls = [];
  await call('/api/comments', { method: 'POST', body: '{}' });
  assert.deepEqual(calls.map((c) => c.node), ['n1']);
});

test('a check no voter reports any more (a host gone from the lease) does not keep its node from counting as up', () =>
  later(async (clock) => {
    const txid = '0000000000000100';
    await beat('n1', { txid });
    await beat('n2', { txid });
    const lease = env.LEASE.get('mc-hub-api');
    const state = await lease.storage.get('lease');
    state.votes = { 'n2 gone.thedemontuan.dev': { cron: { n: -5, at: 0, detail: '' } } };
    await lease.storage.put('lease', state);
    await round('cron');
    // Nor does its old mark put it last for readers.
    state.down = { 'n2 gone.thedemontuan.dev': 1 };
    await lease.storage.put('lease', { ...(await lease.storage.get('lease')), down: state.down });
    assert.deepEqual((await beat('n1', { txid })).down, []);
    // n1 stops renewing; n2 must still qualify.
    clock.offset = 181_000;
    await beat('n2', { txid });
    await round('cron');
    assert.equal((await beat('n2', { txid })).writer, 'n2');
  }));

test("the cron's checks keep fails and failingSince as an older Worker wrote them, so a rollback resumes with true counts", async () => {
  const stored = () => env.LEASE.get('mc-hub-api').storage.get('lease');
  replies = { n2: failing() };
  await rounds(2);
  let state = await stored();
  // The cron's two rounds, not every voter's.
  assert.equal(state.fails['n2 thedemontuan.dev'], 2);
  assert.equal(typeof state.failingSince['n2 thedemontuan.dev'], 'number');
  assert.ok(state.alerted['n2 thedemontuan.dev']);
  replies = {};
  await round('apac');
  assert.equal((await stored()).fails['n2 thedemontuan.dev'], 2);
  await round('cron');
  state = await stored();
  assert.equal(state.fails['n2 thedemontuan.dev'], 0);
  assert.equal(state.failingSince['n2 thedemontuan.dev'], undefined);
});

test('a vote keeps at most 200 characters of what the node said', async () => {
  replies = { n2: () => Response.json({ reason: 'x'.repeat(1000) }, { status: 503 }) };
  await round('cron');
  assert.equal((await env.LEASE.get('mc-hub-api').storage.get('lease')).votes['n2 thedemontuan.dev'].cron.detail.length, 200);
});

const cpa = (path, init = {}, client = '203.0.113.9', host = 'cpa-api.thedemontuan.dev') =>
  cpaWorker.fetch(new Request(`https://${host}${path}`, { ...init, headers: { 'cf-connecting-ip': client, ...init.headers } }), env, ctx);

test('CLIProxyAPI (any node): a client keeps its node for every call, writes included, past any write budget', async () => {
  const client = clientOn('n2');
  env.WRITE_LIMIT = { limit: async () => ({ success: false }) };
  for (let i = 0; i < 5; i++) {
    assert.equal(await (await cpa('/v1/chat/completions', { method: 'POST', body: `{"n":${i}}` }, client)).text(), 'n2');
  }
  assert.equal(await (await cpa('/management.html', {}, client, 'cpa.thedemontuan.dev')).text(), 'n2');
  assert.deepEqual(calls.map((c) => c.node), ['n2', 'n2', 'n2', 'n2', 'n2', 'n2']);
  // Each call is one Analytics Engine point, under its host.
  assert.equal(points.length, 6);
  assert.equal(points.at(-1).blobs[0], 'cpa.thedemontuan.dev');
});

test('CLIProxyAPI: a client keeps its node by its key from any of its addresses', async () => {
  let key = 0;
  while (pickOrder(['n1', 'n2'], `Bearer k${key}`)[0] !== 'n1') key++;
  for (const client of [clientOn('n1'), clientOn('n2')]) {
    const headers = { authorization: `Bearer k${key}` };
    assert.equal(await (await cpa('/v1/messages', { method: 'POST', body: '{}', headers }, client)).text(), 'n1');
  }
  assert.deepEqual(calls.map((c) => c.node), ['n1', 'n1']);
});

test('CLIProxyAPI: a node failing before it answers hands the call, body and all, to the next, and gets its client back once up; a 524 is never resent', async () => {
  const client = clientOn('n1');
  const seen = [];
  replies = { n1: 502, n2: async (request) => (seen.push(await request.text()), new Response('n2')) };
  assert.equal(await (await cpa('/v1/messages', { method: 'POST', body: '{"prompt":"hi"}' }, client)).text(), 'n2');
  assert.deepEqual(seen, ['{"prompt":"hi"}']);
  assert.ok(_test.downUntil.get('n1') > Date.now());
  _test.downUntil.clear();
  replies = {};
  assert.equal(await (await cpa('/v1/messages', { method: 'POST', body: '{}' }, client)).text(), 'n1');
  calls = [];
  replies = { n1: 524 };
  assert.equal((await cpa('/v1/messages', { method: 'POST', body: '{}' }, client)).status, 524);
  assert.deepEqual(calls.map((c) => c.node), ['n1']);
});

test('CLIProxyAPI: a slow answer (a model thinking) is waited for past the header deadline', async () => {
  _test.timing.ttfbMs = 20;
  replies = { n2: () => new Promise((resolve) => setTimeout(() => resolve(new Response('n2')), 60)) };
  assert.equal(await (await cpa('/v1/messages', { method: 'POST', body: '{}' }, clientOn('n2'))).text(), 'n2');
  assert.deepEqual(calls.map((c) => c.node), ['n2']);
});

test("CLIProxyAPI: a client goes to the nodes nearest it, whatever its key's weight elsewhere", () =>
  located(async () => {
    let key = 0;
    while (pickOrder(['n1', 'n2'], `Bearer k${key}`)[0] !== 'n2') key++;
    const request = new Request('https://cpa-api.thedemontuan.dev/v1/messages', { method: 'POST', body: '{}', headers: { authorization: `Bearer k${key}`, 'cf-connecting-ip': clientOn('n2') } });
    Object.defineProperty(request, 'cf', { value: { latitude: String(HANOI[0]), longitude: String(HANOI[1]) } });
    assert.equal(await (await cpaWorker.fetch(request, env, ctx)).text(), 'n1');
  }));

test('CLIProxyAPI: while every node fails before answering (a database failover), the call waits and goes round again, body and all, and the client gets the answer', async () => {
  _test.timing.holdMs = 5_000;
  let round = 0;
  const seen = [];
  replies = {
    n1: async (request) => (seen.push(await request.text()), new Response('down', { status: 503 })),
    n2: async (request) => (seen.push(await request.text()), ++round < 3 ? new Response('down', { status: 503 }) : new Response('n2')),
  };
  const response = await cpa('/v1/messages', { method: 'POST', body: '{"prompt":"hi"}' }, clientOn('n2'));
  assert.equal(response.status, 200);
  assert.equal(await response.text(), 'n2');
  assert.equal(round, 3);
  assert.ok(seen.length >= 5 && seen.every((b) => b === '{"prompt":"hi"}'));
});

test('CLIProxyAPI: a call every node keeps failing gets the last failure once holdMs is up; an answer, even an error, is never held', async () => {
  replies = { n1: 503, n2: new Error('no tunnel') };
  const started = Date.now();
  await assert.rejects(cpa('/v1/messages', { method: 'POST', body: '{}' }, clientOn('n1')), /no tunnel/);
  assert.ok(Date.now() - started >= 45 && calls.length > 4);
  calls = [];
  replies = { n1: 429, n2: 429 };
  assert.equal((await cpa('/v1/messages', { method: 'POST', body: '{}' }, clientOn('n1'))).status, 429);
  assert.equal(calls.length, 1);
  // CLIProxyAPI's own 503 (JSON: no account for the model) still tries the other node, then reaches the client.
  calls = [];
  const own = () => Response.json({ type: 'error', error: { type: 'api_error', message: 'auth_not_found: no auth available' } }, { status: 503 });
  replies = { n1: own, n2: 503 };
  const response = await cpa('/v1/messages', { method: 'POST', body: '{}' }, clientOn('n1'));
  assert.equal(response.status, 503);
  assert.match(await response.text(), /auth_not_found/);
  assert.deepEqual(calls.map((c) => c.node), ['n1', 'n2']);
});

test('a smoke check (X-Edge-Smoke) learns which version answered; other requests carry none', async () => {
  env.VERSION = { id: 'v-test' };
  assert.equal((await call('/', { headers: { 'x-edge-smoke': '1' } })).headers.get('x-edge-version'), 'v-test');
  assert.equal((await call('/')).headers.get('x-edge-version'), null);
  assert.equal((await cpa('/v1/models', { headers: { 'x-edge-smoke': '1' } })).headers.get('x-edge-version'), 'v-test');
  assert.equal((await cpa('/v1/models')).headers.get('x-edge-version'), null);
});
