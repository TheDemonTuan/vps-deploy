// edge-lb-cpa: the Worker in front of CLIProxyAPI's hosts (cpa., cpa-api.; platform/README.md
// "CLIProxyAPI"). config.mjs holds only its sites; it shares node choice with edge-lb (balance.mjs)
// and nothing else: no Durable Object, queue, cron or secret.
import config from "./config.mjs";
import { DOWN_MS, RETRY_STATUS, SAFE, downUntil, metric, pickOrder, send, timing } from "./balance.mjs";
import { stamp } from "./version.mjs";

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const site = config.sites[url.hostname];
    if (!site) return fetch(request);
    const started = Date.now();
    const meta = { node: "", outcome: "origin" };
    let status = 0;
    try {
      const response = await anyNode(request, site, request.headers.get("cf-connecting-ip") || "", meta);
      status = response.status;
      return stamp(request, env, response);
    } finally {
      metric(env, request, url, meta, status, started);
    }
  },
};

// A site where any node takes any request (rules.any_node: CLIProxyAPI, whose Home holds every
// account, key and session binding): a client stays on the node pickOrder gives its key (its
// address only without one: a client on two lines, or a changing one, keeps its node), and moves
// only while that node fails before answering (no connection, a gateway's 502/503/504/52x), its
// body sent again; the account (and the provider's prompt cache) stays Home's choice either way. No
// header deadline: a model may think for minutes. A 524 is never resent: that node took the request.
// Nearest first, as for reads (pickOrder): a stream dies with the node serving it, and only that
// node's clients move, at their next request.
// While every node fails before answering (a PostgreSQL failover leaves both Homes without their
// database for about a minute: CLIProxyAPI then answers 503 with no body, Traefik and the tunnel their own pages),
// the request waits and goes round again: the client sees a slow answer, not an error. An error
// in JSON is CLIProxyAPI's own answer (no account for that model, say): the client gets it at once.
async function anyNode(request, site, client, meta) {
  const body = SAFE.has(request.method) ? null : await request.arrayBuffer();
  const at = [parseFloat(request.cf?.latitude), parseFloat(request.cf?.longitude)];
  const who = request.headers.get("authorization") || request.headers.get("x-api-key") || request.headers.get("x-goog-api-key") || client;
  const until = Date.now() + timing.holdMs;
  for (;;) {
    let failed, answer;
    for (const node of pickOrder(site.nodes, who, Date.now(), [], {}, at.every(Number.isFinite) ? at : null)) {
      if (failed instanceof Response && failed !== answer) await failed.body?.cancel();
      try {
        const response = await send(body === null ? request : new Request(request, { body }), node, site);
        meta.node = node;
        if (!RETRY_STATUS.has(response.status) || response.status === 524) {
          await answer?.body?.cancel();
          return response;
        }
        if (!answer && response.headers.get("content-type")?.includes("json")) answer = response;
        failed = response;
      } catch (error) {
        failed = error;
      }
      downUntil.set(node, Date.now() + DOWN_MS);
    }
    if (answer) {
      if (failed !== answer) await failed?.body?.cancel();
      return answer;
    }
    if (Date.now() + timing.holdStepMs > until || request.signal?.aborted) {
      if (failed instanceof Response) return failed;
      throw failed;
    }
    await failed?.body?.cancel();
    await new Promise((resolve) => setTimeout(resolve, timing.holdStepMs));
  }
}
