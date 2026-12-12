# Multi-node platform: edge load balancer, replicas, node bootstrap

Balanced apps (`replica_hosts` in `registry/<app>.yml`) run on several Oracle nodes; everything
else stays on its registry `host`. Only Cloudflare sits in between:

```mermaid
flowchart LR
  C[Client] --> W[Worker edge-lb<br/>route host/*<br/>edge-lb-cpa: CLIProxyAPI]
  W -- "resolveOverride n1-origin" --> T1[Tunnel A] --> N1[n1 Traefik<br/>primary]
  W -- "resolveOverride n2-origin" --> T2[Tunnel B] --> N2[n2 Traefik<br/>replica]
  W -- "/media/*.jpg" --> R2M[(R2 mc-hub-media)]
  N1 -- "Litestream file replica" --> F[n1 /srv/platform-sync]
  F -- "read-only SFTP, follow ~1 s" --> N2
  F -- "rclone hourly" --> R2D[(R2 mc-hub-db)]
  N1 -- "uploads (S3 API)" --> R2M
```

- **Routing** (`cloudflare/edge-lb/index.mjs`, rules from `registry/<app>.yml` `balance`):
  reads go to a node chosen by weighted rendezvous hashing of the client IP
  (`hosts/<node>.yml` `edge.weight`; lower on a node that also runs unbalanced services), so a
  client always lands on the same node and nodes share clients by weight. A 5xx (a read's 500
  too; a node that does not route the site yet answers 503, `edge/dynamic/zz-unrouted.yml`) or a
  connect failure moves a read to the next node at once, and a node without response headers
  within 1 s is raced by the next one (the first answer wins, the other is aborted): at most 3
  nodes per read, and each past the first costs a token of the isolate's retry budget (10, spent
  only while more than 5 are left, a fifth of one back per answered read), so a fleet-wide fault
  cannot triple the nodes' load. A hashed asset's 404 (another build) goes to the next node
  without a token, through every node while each failure is such a 404. A node coming back
  ramps in as below, unless every node does (none to spare). A failed node (except a 500, or a 503 with `X-Overloaded`: the apps shed
  requests past their in-flight cap, `MAX_ACTIVE_REQUESTS`, and such a node is up) goes last for
  30 s. When no further node may be asked, a stale edge copy is served, else the nodes still
  running are waited for; with none of those a
  clean 503 with `Retry-After: 30` (JSON `UNAVAILABLE` on `api.` and `/api/`, a short page
  otherwise) replaces a gateway's error page or Cloudflare's own; the app's own answers (JSON, a
  500, an overloaded node's shed) pass. A `primary_paths` read waits for the
  writer instead (a replica refuses `/api/dl`, and a download's headers wait while a file the
  writer lacks comes from R2). Health checks have four voters: the cron (every minute, wherever
  Cloudflare runs it) and three vantages, `Lease` objects created in apac, enam and weur
  (`vantage:<region>`, every 30 s from their location; the cron restarts one whose alarm
  stopped). Each probes every node's `/healthz` through its pinned route (`X-Edge-Pin`, no
  cache; an attempt without an answer in 10 s is repeated at once) and reports with the location
  the probe left from (`X-Edge-Colo`). A node goes last for everyone once more than half of the
  voters that reported in the last 90 s saw it fail twice in a row, and comes back after two good
  rounds from more than half (one location's stalled path to a tunnel moves nothing: EWR
  2026-11-26, BOM 2026-12-03); with no check from anyone for 3 minutes no mark counts. A node
  back from down, or from weight 0, takes its readers back over 90 s (slow start: each client
  returns once its own hash falls under the elapsed share, and stays; the lease answers `ramp`). A
  replica whose follower has not
  confirmed for 3 minutes that it is current (`peer.sh` sends `synced` with each renewal) is read
  last while the writer renews; down nodes still serve when nothing else does. A node whose `/healthz`
  reports `busy` (the larger of host load per CPU and in-flight requests over the cap) above 0.9
  on average gets a quarter less weight per check, down to a quarter of it, and back an eighth
  per check below 0.6 (only its own clients move; Telegram when it starts and ends). A `/healthz`
  503 names its reason in the alert (mc-hub-api: `disk: <n> MiB free` under 1 GiB in its
  volume). Writes (non-GET), `primary_paths`, `primary_cookies` and, for
  `sticky_seconds` after a write that returns content (not a 204 such as a view count), the same
  client go to the writer: the registry `host`, or with `lease` the node its Durable Object names
  (re-read every 30 s; see Failover). Reads among them (a signed-in admin's pages, a sticky
  client's) fail over like any read while the writer fails, never through the edge cache; writes
  do not (queued, or 503 `WRITER_UNAVAILABLE` JSON that the site shows while the reader keeps
  the text; the API's own JSON errors, such as a fenced writer's `READ_ONLY`, pass as they are).
  `fanout` repeats a request (the admin cache purge) on the other nodes after a delay.
  `X-Edge-Node: <id>` pins a read to one node, honoured only from a node's own IP (its
  `ssh.address`): the deploy probe (`lib/route.py`) uses it.
- **Edge features of leased sites** (mc-hub only):
  - `queue_paths` (views, compat and feedback votes: each counts once per reader, so a copy
    delivered twice changes nothing): while the writer answers 5xx or not at all, the write goes
    to Queue `edge-lb-writes` and the reader gets 202 `{"queued": true}`; the consumer replays it
    to the writer with backoff (30 s up to an hour, 100 tries; a 429 is retried too, since
    Traefik counts every replay against the Worker's address), signing the reader's address in
    `X-Edge-Replay` (Worker `REPLAY_KEY` = `edge-replay-key` in the mc-hub-api volume). Comments
    and feedback are not queued: their Turnstile token lasts 5 minutes and a copy would post twice.
  - `edge_cache`: GETs of the listed paths without the session cookie stay in the Cache API
    for `ttl_seconds`, or for a page's own `X-Edge-Cache-Control` `max-age` (mc-hub sends it); past
    that, within the page's `stale-while-revalidate`, the copy answers at once (`X-Edge-Cache:
    UPDATING`) while the reader's first node renews it in the background, once at a time per copy
    and isolate; later still, the nodes answer first and the copy only when every node fails
    (`stale_seconds`). Only responses marked `public` or `no-cache`; their node fetches skip
    Cloudflare's own cache, so the Worker's copy is the only one. The key carries the lease's
    version, bumped after each `fanout` reached every node and by a node's `purge` (lease call
    from its own address with `NODE_KEY`; `mchub-import.sh` after an import), so a purge reaches
    every colo within `leaseMs` (30 s), and only the query parameters `edge_cache.query` lists for
    the path (pages: none), so random parameters cannot turn the cache off; the node still gets the
    query as sent.
  - `immutable_paths` (`/_astro/`): served by the edge cache; a miss that a node answers 404
    (a deploy reaches the nodes one after another) is tried on the next node, and only 2xx
    is cached.
  - Health checks (the voters above): `/healthz` of every site on every node, and whether the
    writer renewed the lease in the last 3 minutes; Telegram (Worker secrets `TELEGRAM_TOKEN`,
    `TELEGRAM_CHAT_ID`) when the voters mark a check down (naming the voters and locations that
    saw it, and those that did not) and on recovery, when a voter has been silent for 3 minutes,
    on a promotion, and when the writer is down but no replica may take over by itself
    (Failover). Every lease answer carries `checked` (the last check from any voter), `watch`
    and `vantages` (each voter's last report, location and time to headers per node:
    `sudo jq .vantages /var/lib/platform-peer/lease` on any node). Workers Logs of edge-lb
    (Workers & Pages → edge-lb → Logs, 7 days) hold one JSON line per failed probe (`check`), mark
    (`down`, `up`), silent voter (`voter`), `failover` and clean 503 (`unavailable`); no
    request logs (they could hold a renewal's key).
  - `WRITE_LIMIT` (Workers rate limit, every site): a reader address gets 60 writes a minute per
    Cloudflare location, then 429 `RATE_LIMITED` with `Retry-After: 60` from the edge (readers
    peaked at 28). Node addresses are not limited; the API's per-endpoint throttles stay the
    real limits. Approximate, and addresses behind one carrier NAT share it.
  - Workers Analytics Engine dataset `edge_lb`, a point per request: node, method, outcome
    (origin, hit, updating, stale, queued, unavailable, bucket, limited, pinned: a probe), status, milliseconds.
    `edge_lb.py --operation stats` sums the last hour (token: Account Analytics Read).
- **Edge WAF & Rulesets** (`cloudflare/tofu/rulesets.tf`, OpenTofu; Free plan: 5 custom rules and
  1 rate limiting rule per zone, no regex): what an origin refuses anyway stops at Cloudflare,
  before the Worker and the tunnels. `foreign-workers` on both zones refuses other Cloudflare
  customers' Workers (their subrequests share 2a06:98c0:3600::103 with ours, which CrowdSec
  therefore never bans): only edge-lb, UptimeFlare (`*.workers.dev`) and the
  `tuannguyenviet.site` Workers pass. `edge-probe-paths` on both zones blocks dotfiles (not
  `/.well-known/`), `*.php`, WordPress paths and self-announcing scanners (sqlmap, nuclei, …);
  on the site also `/internal` and every file type it never serves outside `/_astro/`,
  `/media/`, `/cdn-cgi/` and `/.well-known/`. `mc-hub-api-host` keeps both API hosts to GET/HEAD
  of `/healthz`, the one route Traefik keeps there (`tests/test_mc_hub_api.py` keeps the list
  equal to the adapter), plus lease POSTs from the nodes' own addresses (`hosts/*.yml`
  `ssh.address`); readers use the site's `/api/`, SSR the node's internal entrypoint.
  `mc-hub-methods` takes writes on the site only under `/api/` and `/admin`; `foreign-workers`
  shares the `edge-probe-paths` rule on thedemontuan.dev, which leaves a slot for `attack-mode`
  (off; README "Under attack"). The rate limiting rule `mc-hub-api-flood` blocks an address for
  10 s after 300 requests in 10 s at one Cloudflare location on every path but `/_astro/` and
  `/media/` (verified bots exempt): looser than Traefik's per-visitor limits, so it only sheds
  floods, cached pages included. On thedemontuan.dev
  `edge-free-managed` runs Cloudflare's Free Managed Ruleset except on monitor./metrics;
  tuannguyenviet.site has the custom rules only.
  Traefik's limits and CrowdSec stay behind them. Blocks show in Security → Events.
- **Data**: SQLite stays single-writer on the primary. Litestream (`litestream/`) writes its WAL
  changes to a local directory; on each replica a relay (`sync/relay.sh`, rclone) mirrors it over
  read-only SFTP (level 0 every second, the rest every minute) and Litestream follows that mirror
  into its own file. Litestream's own SFTP client waits a round trip per ~1 KB read: from 250 ms
  away (n3, Buffalo) a 4.5 MB restore took 40 minutes; the relay pipelines it (about a minute)
  and keeps the copy within a few seconds. mc-hub-api opens that file read-only (`DB_ROLE` =
  engine `NODE_ROLE`, or the volume's `role` file after a failover; writes there return 503
  `READ_ONLY`, but the Worker never sends them). A primary also refuses writes (503 `READ_ONLY`)
  once `writer-lease` in its volume is
  150 s old: `peer/` touches it every minute while the lease names the node and ages it at
  once when another node holds it, so a writer cut off from the lease stops before the edge may
  promote another (3 minutes); no such file, no fence (a node that never ran `peer/`). The
  primary mirrors that directory
  and `/data/backups` to R2 hourly; the mirror container never restarts by itself: `peer/` starts
  it only while the lease confirms the node as writer and stops it after three failed renewals,
  so an old primary back from a reboot cannot replace the new primary's R2 copy. `peer/` also
  writes `/data/backups/daily-<UTC date>.db` on the confirmed writer (VACUUM INTO, 14 kept on the
  node, every one in R2 and in OCI Object Storage, below). Replication makes no R2 requests: following R2 directly
  listed ~480 objects a minute (Class A, beyond the free tier). Uploads are written locally and
  to R2; a node missing a file fetches it from R2.
- **SSR** stays on the node: mc-hub calls `http://edge-traefik:8082` (entrypoint `internal`,
  router `mc-hub-api-internal`).
- **Tunnel connectors**: each node runs two replicas of its tunnel (`platform/edge/compose.yml.j2`,
  one token): `edge-cloudflared` (172.31.250.2, protocol `auto`) and `edge-cloudflared-b`
  (172.31.250.3, HTTP/2 over TCP). Cloudflare spreads the node's requests over both; a connector
  that crashes, hangs, is OOM-killed or loses its QUIC leaves the other. Both sit on the same node,
  so a stalled Cloudflare path to it stays the edge checks' business. Every list that trusts the
  connector names `172.31.250.2/31`: Traefik's `tunnel-only` and `trustedIPs`, the bouncer's
  `forwardedHeadersTrustedIPs`, the CrowdSec parser `00-cloudflare-source.yaml` (without it a
  connector's requests are whitelisted, never banned) and CLIProxyAPI's `trusted-proxies`
  (`tests/test_tunnel_connectors.py`). Metrics on `127.0.0.1:18083` and `:18084`. Removing B:
  drop the service and re-run `--tags edge`; the role's `docker compose up -d --remove-orphans`
  removes its container (left behind a narrower allowlist, it would answer 403).
- **Per-node limits**: Traefik rate limits run per node; with client affinity a visitor's
  requests (except writes, which go to the primary) are seen by one node. `peer/`
  (`platform-peer.timer`, every minute) renews the node's lease first (Telegram after two failed
  renewals). On a replica it checks that
  the follower keeps up with the relay's mirror, and that the relay reached the writer in the
  last 2 minutes, and restarts the follower on the lease writer when it follows another
  node; Telegram after two bad runs and on recovery. The fleet is `/etc/platform/nodes`
  (`<id> <ip> <ECDSA host key>`, written by `ansible/`). Each alert names the node and the check
  in plain words, what it means for bans, reads and writes, the command to start with, and the
  fleet's writer; the recovery is a reply to it, with how long it lasted. A LAPI that has not
  followed the PostgreSQL leader alerts only after 5 minutes. The same problem from
  every follower points at the node they follow. Every node also checks that its CrowdSec AppSec
  accepts Traefik's bouncer key (a 401 there lets every request through uninspected; metric
  `platform_appsec_ok`), and the database nodes check PostgreSQL (below). The node the lease names
  in `watch` (the lowest id that renewed in the last 3 minutes) alerts when the edge's own health
  checks have not reported for 3 minutes (`checked`); the alert clears when it reports again or
  another node watches. An older Worker sends neither field and nothing is checked. The edge's messages use
  the same marks (🔴 problem, ✅ resolved, 🔁 writer moved, 🆘 needs a person).
  `bash platform/peer/peer.test.sh` exercises the checks and alerts without any node.
- **One CrowdSec LAPI**, on the PostgreSQL leader (its database is `crowdsec` there, below).
  Every node runs its own agent, AppSec, nftables and Traefik bouncers. On the other nodes
  `crowdsec-lapi.service` forwards `172.31.254.1:8080` to the LAPI via SSH with a host-pinned,
  source-restricted key, trying the database nodes in turn (`/etc/platform/crowdsec-lapi.env`);
  no public LAPI port. `platform-lapi.timer` (`lapi.sh reconcile`, every 5 s) serves the LAPI
  on the node whose Patroni answers `/primary` and turns it into an agent everywhere else, so
  the LAPI moves with the leader within seconds of a failover, with every decision, machine and
  bouncer the leader's standby confirmed.
- **Controller**: runs only where `/var/lib/platform-peer/lapi` says `here` (peer starts it,
  `lapi.sh` stops it when the LAPI leaves). Its ban and unban messages show ⏳ until the
  PostgreSQL standby confirms them, then ✅ (`crowdsec-telegram-replica.service` reads
  Patroni's `/cluster`).
- **Unban once**: `cscli decisions delete -i <ip>` on the current LAPI, or the Telegram bot's unban; every
  node drops it within a minute and the controller takes the IP off Cloudflare.
- **No self-renewing bans**: the LAPI's first profile (`crowdsec/config/profiles.yaml`,
  `already_banned`) gives an IP that already has a ban no new one; the bouncer's own 403s used
  to re-ban it through `http-generic-403-bf`.
- **No ban for a missing User-Agent**: `crowdsec/config/appsec-configs/local-no-ua-scope.yaml` (AppSec config, listed in
  `acquis.d/appsec.yaml`) drops the hub's out-of-band `crowdsecurity/experimental-no-user-agent`:
  six header-less API reads banned the owner's network for 16 h. That network leaves through
  three ISPs, each address banned on its own, so the site failed for some connections only.
- **No ban for upstream 401s on cpa-api**: `crowdsec/config/postoverflows/s01-whitelist/cpa-api-upstream-401.yaml`
  drops `LePresidente/http-generic-401-bf` when every event is on `cpa-api.thedemontuan.dev`.
  CLIProxyAPI answers 401 when an upstream account's OAuth token is invalidated, and a client's
  retries banned the owner's network (2026-12-08). 403-bf and AppSec still cover cpa-api.
- **Controller** (`/opt/crowdsec-telegram-controller` on all nodes, no source repository: its releases
  are the source; change one with `deploy/install.py --check/--install --source <copy>`): it
  tracks LAPI decisions by id, so it pulls the stream with `dedup=false` (release
  `574071fe425d99ee`). LAPI's default deduplication hides a deleted ban while another ban on the
  same IP outlives it, and that ban then stayed on Cloudflare until it would have expired.

## Change weights, rules or nodes

Edit `hosts/*.yml` / `registry/*.yml`, then
`python3 cloudflare/edge_lb.py --operation render` (rewrites `edge-lb/config.mjs`; commit it).
Drain a node with `weight: 0` (it still takes retries and pinned probes).

Three Workers, each with its own hosts, so a change to one leaves the others alone:

| Worker | Hosts (routes) | Entry, with | Durable Objects, cron, secrets |
|---|---|---|---|
| `edge-lb` | `thedemontuan.dev/*`, `api.thedemontuan.dev/*`, `live.thedemontuan.dev/ingest/*` | `index.mjs`, `feed.mjs` | `Lease` (also the vantages, no class of their own), queue, cron, Workers Logs; `NODE_KEY`, `REPLAY_KEY`, `TELEGRAM_TOKEN`, `TELEGRAM_CHAT_ID` |
| `edge-lb-cpa` | `cpa.thedemontuan.dev/*`, `cpa-api.thedemontuan.dev/*` | `cpa.mjs` | none |
| `edge-lb-live` | `live.thedemontuan.dev/*` | `live.mjs`, `live.html` | `Live`, cron; `LIVE_ANALYTICS_TOKEN` |

Shared modules go out with every Worker that imports them: `balance.mjs` (node choice: edge-lb,
edge-lb-cpa), `clean.mjs` (map events: edge-lb, edge-lb-live), `version.mjs` (all three). Each
Worker gets a `config.mjs` with only its hosts (the committed one has all). The more specific
route wins, so CrowdSec's alerts reach edge-lb, which holds `NODE_KEY` to check their key
(`sha256("live:" + NODE_KEY)`) and hands them to `Live` through its binding (`script_name`
edge-lb-live).

Production changes go through the workflow `.github/workflows/edge-lb.yml` (`CLOUDFLARE_API_TOKEN`
in the `production` environment; Workers Scripts Edit, Workers Routes Edit, Queues Edit, Zone Read
on every zone):

- **Pull request**: edge-lb's own tests (`test_edge_lb.py`, `test_edge_lb.mjs`, `test_live.mjs`),
  `config.mjs` equals its rendering, and `--operation plan`: which Workers the change uploads (each
  Worker's digest at the base and the head; no Cloudflare access).
- **Push to main**: `--operation apply --steady`. A Worker whose contents changed goes out as a
  version at 0% beside the serving one, is checked on its real hosts through
  `Cloudflare-Workers-Version-Overrides` (each answer must carry that version in `X-Edge-Version`
  and the expected status: `SMOKE` in `edge_lb.py`), then takes all traffic; a failed check leaves
  the old version serving. A Worker that did not change is not uploaded (its `DEPLOY_DIGEST`
  binding matches). Anything a rollout does (a new Worker, a route, a secret, a Durable Object
  migration, a cron, the queue) fails the job instead (`EDGE_NEEDS_ROLLOUT`, which names the
  dispatch to run next). edge-lb's Workers Logs (`OBSERVABILITY`, a script setting outside any
  version) are set by any apply: they move no traffic.
- **By hand** (Actions → edge-lb → Run workflow, from main; `gh workflow run edge-lb.yml --ref main
  -f operation=… -f worker=…`):
  - `survey`;
  - `apply` with a `worker`: that Worker and its hosts. Routes move to it, and only after their
    check does the Worker that gave them up change; it refuses to deliver a Worker that still
    serves hosts another Worker should take. `force=true` delivers that Worker unchanged;
    `direct=true`, only if Cloudflare refuses the 0% stage (`EDGE_SMOKE_DEPLOYMENT_REFUSED` names this
    dispatch): all traffic to the new version at once, then checked, the previous version back at
    once if the check fails;
  - `rollback` with a `worker` (and a `version`, by default the one it served before): all its
    traffic back at once, then its hosts checked by status. Then revert the change on main, or the
    next push delivers it again;
  - `unroute` with `worker` edge-lb-cpa or edge-lb-live: that Worker's hosts back on edge-lb, then
    checked by status (a failed check puts them back). Only while edge-lb serves its version from
    before the split (bindings with `LIVE_ZONES`, without `DEPLOY_DIGEST`), the only one that still
    serves those hosts; otherwise refused: `rollback` edge-lb to that version first. A push or
    `apply` moves them again, so fix the Worker before.
- **Hourly**: `survey --strict` in `production` without a deployment record; fails on any drift
  (an upload due, a route, a secret, a cron).

First rollout of the split (each step a Run workflow on main, after its check passes):

| Step | Inputs | Expect | If it goes wrong |
|---|---|---|---|
| R0 | `operation=survey` | uploads edge-lb-cpa, edge-lb-live, edge-lb; 4 route changes; LIVE_ANALYTICS_TOKEN missing on edge-lb-live | nothing changed |
| R1 | `operation=apply worker=edge-lb-cpa` | edge-lb-cpa created, `cpa.`/`cpa-api.` routes moved, check passed; R0 again no longer lists edge-lb-cpa | a failed check puts the routes back by itself; later: `operation=unroute worker=edge-lb-cpa` |
| R1b | `operation=apply worker=edge-lb-cpa force=true`, then `operation=rollback worker=edge-lb-cpa`, then `operation=apply worker=edge-lb-cpa` | the Versions path (0%, check, 100%) and a rollback work on the least critical Worker | refused 0%: `SMOKE_PERCENT = 0.01` |
| R2 | `operation=apply worker=edge-lb-live`; set LIVE_ANALYTICS_TOKEN on edge-lb-live in the dashboard; the same again | first run stops at `EDGE_SECRETS_MISSING`; second: `live.…/ingest/*` to edge-lb, `live.…/*` to edge-lb-live, checks passed (edge-lb's 403 on the ingest proves the specific route wins) | a failed check puts the routes back by itself; later: `operation=unroute worker=edge-lb-live` |
| R3 | `operation=apply worker=edge-lb` | a version at 0%, checked on `/`, `/api/posts`, `api.…/healthz`, the ingest; then 100% | a failed check keeps the old one; `EDGE_SMOKE_DEPLOYMENT_REFUSED`: `operation=apply worker=edge-lb direct=true`; later: `operation=rollback worker=edge-lb` |
| R4 | `operation=apply`, then `operation=survey` | nothing written, `uploads` and `route_changes` empty | |

`apply` writes nothing just to test its token: a missing permission fails at the first write that
needs it, and every flow writes first what moves no traffic (a new version or a new Worker). It
gives no new version to a Worker that lacks a secret, and moves no route to one: set them in the
dashboard and run again. A new Worker or a Durable Object migration goes out whole (the Versions API takes no
migration), so it gets no check before traffic. Workers secrets, once: `NODE_KEY` (also each
node's `/etc/platform/edge-node-key`), `REPLAY_KEY` (also `edge-replay-key` in each node's
mc-hub-api volume, owner 1000, 0600: a runtime.env key would change the containers' environment,
which a release upgrade refuses), `TELEGRAM_TOKEN`, `TELEGRAM_CHAT_ID` on edge-lb;
`LIVE_ANALYTICS_TOKEN` on edge-lb-live. Emergency: deleting a host's route lets its DNS record
(the primary node's tunnel) serve it without a Worker.

## Balance another app

1. Its routes must work on every node (same Traefik bindings in each `hosts/<node>.yml`).
2. State must be shared: a database writer only on `host` (read-only replica elsewhere, as
   mc-hub-api), files in R2; anything else in memory or on disk is per node.
3. Add `replica_hosts` and `balance` to `registry/<app>.yml`, render, release, install the app
   on the new hosts (below), point its caller workflow at every host (`host` first), apply.

## Remove an app's route from one node

The node stops serving the app; the app stays (containers, state, data, enrollment) and its route
comes back from its state. `tests/integration/platform-smoke.sh` (`ONBOARD_ROUTE_REMOVAL_OK`) runs
the `route` function below unchanged, and `tests/test_new_app.py` its refusals. A balanced app first
leaves that node at the edge ("Change weights, rules or nodes"), or the edge keeps sending it
readers. Pause the app's caller workflow: until the route is back, `deployctl status --strict` fails
on the node and its deploys there are refused.

As root on the node, with `APP` and `R` (`platform_ref` in `/etc/vps-deploy/apps/$APP/host.json`)
set, define `route`. Under the app's operation lock and the shared route lock (the locks every deploy
takes) it refuses while an operation or a drain is pending, renders the route from the app's state
with its installed release's adapter, and removes the live route only if it is exactly that render:
anything else means someone else changed it, so stop and find out who. `restore` writes that render
only where no route exists:

```sh
route() {  # remove | restore
  flock -x "/run/lock/vps-deploy/$APP@operation.lock" flock -x /run/lock/vps-deploy/traefik.lock \
    python3 - "$APP" "$1" <<'PY'
import json, os, subprocess, sys, tempfile
app, action = sys.argv[1:]
state = json.load(open('/var/lib/vps-deploy/apps/' + app + '/state.json'))
host = json.load(open('/etc/vps-deploy/apps/' + app + '/host.json'))
if state['operation'] is not None or state['draining'] is not None:
    sys.exit('refused: an operation or a drain is pending; let the engine finish it')
adapter = '/opt/vps-deploy/releases/' + host['platform_ref'] + '/apps/' + app + '/adapter.sh'
render = subprocess.run(['bash', adapter, state['active']['slot'], state['generation'], host['dashboard_host'],
                         host['dashboard_alias_host'], host['api_host']], check=True, stdout=subprocess.PIPE).stdout
path = os.path.join(host['dynamic_dir'], host['route_name'])
if action == 'remove':
    with open(path, 'rb') as live:
        if live.read() != render:
            sys.exit('refused: ' + path + ' is not the route its state renders')
    os.unlink(path)
elif action == 'restore':
    fd, temporary = tempfile.mkstemp(prefix='.vps-deploy-', suffix='.tmp', dir=host['dynamic_dir'])
    try:
        os.fchmod(fd, 0o644)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(render)
        os.link(temporary, path)  # whole, and never over an existing route
    finally:
        os.unlink(temporary)
else:
    sys.exit('usage: route remove|restore')
print(action, path)
PY
}
```

Take it off (only from a healthy app):

```sh
"/opt/vps-deploy/releases/$R/bin/deployctl" status --app "$APP" --strict   # "healthy": true, else stop
systemctl stop "vps-deploy-drain@$APP.timer"
route remove
```

Put it back, from the app's state, never from a copy of the old file:

```sh
route restore
"/opt/vps-deploy/releases/$R/bin/deployctl" status --app "$APP" --strict   # "healthy": true
systemctl is-enabled --quiet "vps-deploy-drain@$APP.timer" && systemctl start "vps-deploy-drain@$APP.timer"
```

## Add a node

`hosts/<host>.yml` is the inventory; `ansible/` gives every node the same platform layer
(packages, CrowdSec, networks, edge stack, sync, Litestream, peer, monitoring agent, deploy
engine prerequisites) from this repository. Run it from the operator workstation (ssh-agent with
the nodes' `opc` keys); CI only lints it.

1. **Instance**: Oracle Linux 9 or 10 (ARM), ingress only SSH 22 (security list and firewalld).
   Grow the boot volume (`oci-growfs -y`). Record the ed25519 host key from the OCI console
   serial log, not from a first connection. Oracle reclaims idle Always Free instances (over 7
   days, 95th-percentile CPU, network and A1 memory all under 20 %): keep the node in use, or
   upgrade its tenancy to Pay As You Go (Always Free resources stay free).
   Another provider (n3, `hosts/n3-vhs-buf-x86-4c16g.yml`): an EL install the roles already know (AlmaLinux 10),
   then as root what the Oracle image comes with: `opc` (uid 1000, groups `adm`, `systemd-journal`, `NOPASSWD` sudo,
   the node's key), SELinux (an image shipped with it disabled: `SELINUX=permissive` and
   `/.autorelabel`, reboot, then `setenforce 1` and `SELINUX=enforcing`; booting straight into
   enforcing on unlabeled files freezes systemd), firewalld with only `ssh`, a 4 GB `/.swapfile`,
   UTC. Without a serial log, compare `ssh-keyscan` from the workstation and every node before
   pinning the host key.
   A cloud image with cloud-init (n4, ReadyDedis' AlmaLinux 10 GenericCloud, SELinux already
   enforcing) takes all of that as its user data: `users` (`opc`, `uid: 1000`, `groups`, `sudo`,
   `lock_passwd`, `ssh_authorized_keys`), `disable_root`, `ssh_pwauth: false`, `swap`,
   `timezone: UTC`, `packages: [firewalld]` and a `runcmd` that leaves firewalld only `ssh`.
   Then `dnf -y upgrade` and a reboot before ansible: the image's kernel lacks
   `kernel-modules-extra` (`xt_addrtype`, without which Docker cannot add its NAT rules), which
   dnf installs only for the newest kernel.
   A provider image with a root password (n5, NexoSystems' AlmaLinux 9.9, SELinux enforcing): the
   n3 steps over that password once, then `00-hardening.conf` and `passwd -l root` at once. Its
   sshd refuses an address for minutes after a few `ssh-keyscan` runs (`PerSourcePenalties`): one
   connection per vantage point (n5: through n3 with `-J`, the others' later agreeing). Its panel
   reinstalls another image in a few minutes (n7 came as Rocky Linux 9: reinstalled as AlmaLinux 9,
   the fleet's EL); that image has no firewalld and ships kdump enabled.
   No IPv6 on a node (n5's came with one: `nmcli con mod "System eth0" ipv6.method disabled`):
   the fleet knows nodes by their IPv4 (`ssh.address` in the WAF's lease rule, the Worker, the R2
   token filters), and curl preferred IPv6, so the edge refused n5's lease renewals (403).
   An image upgraded in place (n6, HostDZire's "Alma 10": AlmaLinux 9 through ELevate, VMware,
   SELinux permissive): the same root-password steps, then `rpm -e` the leapp/elevate packages
   together (dnf refuses their dependency loop), `dnf remove` the el9 kernels, `/.autorelabel` and a
   reboot before `SELINUX=enforcing`. Its resolvers (4.2.2.4, 8.8.4.4) timed out on about 1 lookup in
   70, enough to fail a deploy's single public probe (`PUBLIC_HEALTH`, curl gives DNS 2 s): the
   fleet's (`nmcli con mod ens160 ipv4.dns "1.1.1.1 8.8.8.8 9.9.9.9"`), the image's leftover
   profiles (`ens32`, `System ens32`, a second `ens160`) deleted, and a reboot so the containers'
   DNS follows.
   A Vultr image (n8, VPSNerds' panel: AlmaLinux 10, SELinux enforcing, root password): the same
   root-password steps, but its uid 1000 is an unused `linuxuser` (`userdel -r` it before `opc`),
   `/etc/cloud/cloud.cfg.d/99-fleet.cfg` (`preserve_hostname: true`, `network: {config: disabled}`)
   so cloud-init keeps the hostname and the NetworkManager changes (profile `cloud-init enp1s0`), and
   its own 8 GB `/swapfile` instead of `/.swapfile`.
   A VirtFusion panel (n9, AtmosNode: Rebuild → "AlmaLinux 10 Micro"): add the workstation's
   `vps-fleet` key under SSH Keys and pick it in the rebuild (root by key, no password), timezone
   UTC, a 4 GB swap (`/swap.img`), resolver 1.1.1.1. The Micro image lacks `sudo` and `grubby`
   (install them first) and ships SELinux disabled (the n3 relabel steps) and the 99-fleet.cfg
   cloud-init as on n8. Its IPv4 is a /32 with the gateway outside it: `ipv4.routes
   "<gateway>/32"` on `cloud-init eth0` keeps the on-link route explicit (newer NetworkManager stops
   adding it); `eth1` carries only IPv6, so `connection.autoconnect no` on it.
2. **Cloudflare** (dashboard): the node's IP in the IP filter of the account tokens
   `litestream-mc-hub-db` and `mc-hub-media-nodes` (R2 backups and media; the litestream role
   fails on a node they refuse). Its tunnel `shared-edge-<host>` comes from `cloudflare/tofu`.
3. **Registry**: `hosts/<host>.yml` with `ssh` (address, port, fingerprint and `host_key`),
   `traefik`, `edge` (`id`, `tunnel`, `weight: 0`), `platform: linux/amd64` on an x86-64 node
   (the apps' builds then publish that platform too, `lib/core.py` `build_platforms`; deploy their
   next release before step 5) and the balanced apps' bindings as on the other nodes; the host in
   each balanced app's `replica_hosts`; render.
4. **Platform**, from `ansible/` (the API token reads the new tunnel's token: Cloudflare Tunnel
   Read):

   ```sh
   export CLOUDFLARE_API_TOKEN=… CLOUDFLARE_ACCOUNT_ID=…
   ansible-playbook site.yml --check --diff   # every node: the new one appears in their fleet files
   ansible-playbook site.yml
   ```

   Run it on every node at once (not `--limit` the new one first): the new node's SSH tunnels
   to the database nodes (LAPI, CLIProxyAPI Home) fail until they list its keys, and CrowdSec
   bans it there for `ssh-slow-bf` (n4: every node's port 22 timed out). Lift that with
   `cscli decisions delete -i <its address>` on the LAPI node; its fleet whitelist then keeps it
   from coming back.

   Shared secrets (alert bot, the Worker's `NODE_KEY`, R2 keys, origin certificates, the
   monitoring service token, GHCR login, app runtime env) are copied from `secrets_source`
   (`group_vars/edge.yml`) to a node that lacks them, never overwritten and never on the
   workstation; the sync and LAPI tunnel keys are generated on the node, its CrowdSec agent and
   bouncer keys on the LAPI node. Within a
   minute `peer.sh` starts `platform-role.service`, which follows the lease writer: the first
   `docker logs litestream` line is `entering follow mode` (after the relay's first copy,
   `/var/lib/platform-relay/mc-hub-api/at`). When the fleet confirms writes, the peer role then
   runs `role.sh enable-quorum` on the new replica (it waits for that first switch, then restores
   once more from the epoch's lineage): `follower-epoch` in the volume then equals the lease epoch
   and `/api/_replication` pinned to the node answers 204. `peer.sh` alerts (`outside the write
   quorum`) on a replica that still lacks it.
5. **Apps**: start `<app>-blue` from the release's Compose profile with the primary's current
   image and `NODE_ROLE=replica`, publish the adapter-rendered route (slot `blue`, a new
   generation). Installer `--check`, then apply, with `--host <host>` and the same deploy public
   key (`install/README.md`); `restorecon -R` the release.
6. Render and push the new node with its weight at 0 first (pinned probes only; the edge-lb
   workflow delivers the Workers whose `config.mjs` changed), then `deployctl adopt --app <app>` on
   the node, `systemctl enable --now vps-deploy-drain@<app>.timer`, and push again with the real weight.
   Add the host to the app's caller workflow (after the primary host).

The monitoring hub (`monitor_hub: true`, n2) keeps its own `/etc/platform/monitor.env` (below);
Ansible writes only the agents', from n1's `/etc/platform/monitor-agent.env` (NODE, METRICS_URL,
remoteWrite_headers). Changing any node's platform files: edit them here, then the
same two commands (`--limit <host>` for one node). App routes in `/opt/platform/edge/dynamic`
belong to the deploy engine and are never touched.

## Fleet monitoring (replaced Beszel)

<https://monitor.thedemontuan.dev> (Cloudflare Access email login; Grafana trusts the Access JWT,
no second password), dashboard **Fleet**:

- **Edge routing**: requests, p95 and errors per node from edge-lb's Analytics Engine dataset,
  and a node × outcome × host table (`origin`, `hit`, `stale`, `queued`, `bucket`).
- **Lease and roles**: the lease writer as each node last saw it, primary/replica per node,
  whether the last lease renewal worked, replica lag in transactions (from `peer.sh`).
- **Nodes**: CPU, memory, disk, network, load, which scrape targets are up.
- **Containers**: memory and CPU per container (cAdvisor).
- **Traefik**: requests, 5xx and p95 per service on each node: what actually reached the node.
- **Tunnels**: each connector's connections to Cloudflare (4 when healthy; `instance` 18083 is
  `edge-cloudflared`, 18084 `edge-cloudflared-b`) and the origin requests that failed per node.

How it fits together (`platform/monitor/compose.yml`):

- Every node runs the `agent` profile: node-exporter, cAdvisor and vmagent, which scrapes them,
  Traefik and both tunnel connectors every 30 s, labels everything `node=<NODE>` and pushes it to
  the hub, buffering up to 1 GB on disk while the hub is unreachable. `ansible/` restarts vmagent
  when `platform/monitor/` changes (its one-file config mount keeps the old file otherwise).
- The hub (n2; n1 runs everything unbalanced) also runs `hub`: VictoriaMetrics (90 days),
  VictoriaLogs and Grafana. Its own vmagent writes to
  `127.0.0.1:8428`; the others push to `metrics.thedemontuan.dev` (n2's tunnel, Access app
  "Fleet Metrics Ingest": service token `monitor-vmagent` only, expires 2027-11-25), whose
  Traefik route only accepts `POST /api/v1/write`. The hub's `/etc/platform/monitor.env` (root
  0600, written by hand before `ansible/` runs there: it stops otherwise) is `NODE`,
  `METRICS_URL=http://127.0.0.1:8428/api/v1/write`, `CF_ACCOUNT_ID`, `CF_ANALYTICS_TOKEN` (user
  token `grafana-analytics-read`: Account Analytics Read, IP-filtered to the hub) and
  `ACCESS_AUD` (the Grafana Access app's AUD). The hub is one node: while it is down Grafana is
  down and the other agents buffer up to 1 GB and send it once it is back; its VictoriaMetrics
  data lives only on its disk. Moving the hub: `monitor_hub` in `host_vars`, the hub env on the
  new node, the `monitor`/`metrics` ingress and CNAMEs in `cloudflare/tofu`, the analytics
  token's IP filter; copy the `monitor_victoriametrics`, `monitor_victorialogs` and
  `monitor_grafana` volumes (rsync) with the hub stopped. On the old hub move
  `/etc/platform/monitor.env` aside before `ansible/` runs there: the agent env is copied only
  where that file is missing, never over it.
- Traefik on each node: a `metrics` entrypoint `:8899` with `metrics.prometheus` (entryPoint
  `metrics`, `addServicesLabels`), published only on `127.0.0.1:18082`. On the hub Traefik also
  joins `edge-monitor`, and `platform/monitor/traefik-monitor.yml` is
  `/opt/platform/edge/dynamic/monitor.yml`. Drain the node (weight 0) before recreating Traefik.
- CrowdSec: `dynamic/crowdsec.yml` on every node has `excludedHosts: [monitor.thedemontuan.dev,
  metrics.thedemontuan.dev]`. AppSec reads Grafana's query bodies (Analytics Engine SQL) and
  vmagent's binary remote-write bodies as SQL injection / HTTP violations and banned the owner's
  IP; both hosts only take requests Access already let through.
- Logs: Fluent Bit (`agent`, `platform/monitor/fluent-bit.conf`) tails every container's
  json-file log (named by `container-name.lua`) and the systemd journal from their newest line,
  keeps `node`, `container` or `unit`/`ident`, `stream` or `priority` and the message, and sends
  them to VictoriaLogs on the hub (14 days, at most 5 GiB, volume `monitor_victorialogs`) the
  same way as the metrics: `POST /insert/jsonline` with the `monitor-vmagent` token (`ansible/`
  writes `LOGS_*` into `monitor.env` from `remoteWrite_headers`), buffering up to 1 GB on disk.
  On the hub: `curl -s 127.0.0.1:9428/select/logsql/query -d 'query=_time:1h error' -d limit=20`.
- Read-only queries: `https://metrics.thedemontuan.dev/read/…` (Access app "Fleet Read
  (hermes-n3)", reusable policy "Fleet read: hermes-n3": service token `hermes-n3-fleet-read`
  only, expires 2027-11-28). Traefik passes only `GET` to VictoriaMetrics
  `api/v1/{query,query_range,series,labels,label/<name>/values}` and VictoriaLogs
  `select/logsql/{query,hits,stats_query,stats_query_range,field_names,field_values,streams,stream_field_names,stream_field_values}`
  and strips `/read`. The ingest token is refused there, this token on the writes. Used by
  `hermes` (`fleet_read`).
- Another node: `ansible/` (agent); it shows up in every panel by its `NODE`. Moving the hub: a new
  `grafana-analytics-read` token for the new hub's IP, tunnel ingress for both hostnames on the
  new hub's tunnel, the other nodes' `METRICS_URL` unchanged.

Not covered: alert rules (alerts stay with the edge cron, `peer.sh` and CrowdSec on Telegram;
UptimeFlare checks Grafana's `/api/health`) and logs in Grafana (no VictoriaLogs data source).

## Live map

<https://live.thedemontuan.dev>: readers arriving on the site and attacks being blocked, on a flat
map or a globe (Canvas 2D, no WebGL; `FX LOW` or a slow first second turns off glow and caps 30 fps).
Sources, all into the `Live` Durable Object of the Worker edge-lb-live (`cloudflare/edge-lb/live.mjs`,
SQLite, 24 h; created fresh when the map left edge-lb, whose empty `Live` class only keeps its old
namespace valid):

- **Page views**: every document GET the Worker answers with 2xx or 304 on a balanced site (not a
  redirect, `/api/`, the writer's paths or a signed-in admin), with `request.cf`'s city, coordinates
  and network and the node that served it (none: the edge cache). Each isolate posts them once a
  second: 20 in full, the rest merged per country, node and outcome with their count.
  Crawlers (by user agent) and other Workers' `fetch()` (`CF-Worker`) show on the map but count in no total. The site's speculation rules
  prefetch a link on hover: that prefetch is the view (a click on it sends nothing more), so a
  hover without a click counts too.
- **CrowdSec**: the LAPI's profiles notify `http_livemap` on every ban (ssh-bf, http-*, …) and
  every AppSec block (`platform/crowdsec/http_livemap.yaml.j2`, geo from CrowdSec's GeoIP). It
  posts to `/ingest/crowdsec` from a node's own address with `sha256("live:" + NODE_KEY)`; the
  route `live.thedemontuan.dev/ingest/*` is edge-lb's, which checks the key (`feed.mjs`).
- **Cloudflare WAF** blocks (`Edge IP bans`, probe paths, rate limit, managed rules; challenges are
  not blocks) and requests per minute on every host: GraphQL each cron minute, the last 5 minutes
  (they arrive about a minute late), each ray once, each event weighted by its sample interval.
  Needs edge-lb-live's secret `LIVE_ANALYTICS_TOKEN` (Zone → Analytics → Read on every zone,
  `LIVE_ZONES`); without it those two stay empty.

Pages get a snapshot (totals, top lists, the last 120 events) and then the events every 250 ms over
a hibernating WebSocket (300 public viewers, 4 per address; past 300 events a message carries the
rest merged, with counts). The page groups what arrives every 250 ms by kind, country and node: one
arc per group, thicker and labelled `×N` as it grows, as many arcs as the device draws in time, and
at most 8 feed rows a second (attacks first); the counters and `LIVE FEED · N/s` count everything.
An edge-cache view flies a short hop (it never left Cloudflare). `/` is public: no reader address,
network or user agent, coordinates to 0.1°, attacker addresses as their /24 (/48). `/full/` is the
Access app "Live Map (full)" (owner email) and shows everything; the Worker also checks its JWT
(`LIVE` in `cloudflare/edge_lb.py`, the AUD from `tofu output live_full_aud`). Changes go out with
the edge-lb workflow ("Change weights, rules or nodes"): a change to `live.mjs` or `live.html`
uploads edge-lb-live alone; the CrowdSec side with `ansible-playbook site.yml --tags crowdsec`.

## Hermes agents (n3, n6, n7)

[Hermes Agent](https://hermes-agent.nousresearch.com) v1.0.2, one container per agent and one
Telegram bot per agent or profile, listed in `hermes_agents` in the `host_vars` of the node that
runs it (fields: `ansible/group_vars/edge.yml`):

| Agent | Node | Bot | Who may chat | Default model | CLIProxyAPI key |
|---|---|---|---|---|---|
| `hermes`, profile `default` (shown as Coding: code, infrastructure, everyday questions, reminders, reports) | n6 | `@tdt_hermes_n3_bot` | the owner | `claude-opus-5-5`, reasoning `high` | `hermes` |
| `hermes-video` (video edit/render) | n7 | `@tdt_hermes_video_bot` | the owner | `gpt-6.2-sol`, reasoning `high` | `hermes-video` |
| `hermes-anhthu` (video, her skills) | n3 | `@tdt_hermes_anhthu_bot` | Anh Thu and the owner | `gpt-6.2-sol`, reasoning `high` | `hermes-anhthu` |

`hermes` and `hermes-video` fall back to `gpt-6.2-sol`, then `gemini-3.5-flash-lite` (each when it is not the default);
`hermes-anhthu` has no fallback (`fallback: false`). Side tasks use Gemini Flash-Lite (Gemini 3.8
Flash left Antigravity on 2026-11-30). `/model` lists
the pinned models only: Claude (opus 5-5, fable 5-2, sonnet and haiku 5-5), GPT (Codex) and
Gemini Flash-Lite, all through the shared CLIProxyAPI host (`hermes_cpa_api`, `cpa-api`;
"CLIProxyAPI" below) by their id there (`hermes_models` in
`group_vars/edge.yml`). Gemini passes only because Home rewrites the lines of Hermes' prompt that
Antigravity answers with a false `429 RESOURCE_EXHAUSTED` ("CLIProxyAPI" below). `/reasoning`
picks the level for the chat, `/reasoning <level> --global` for the agent (CLIProxyAPI applies
`output_config.effort`, `reasoning.effort` and `reasoning_effort`); `reasoning: high` in host_vars
writes an agent's or profile's default once into its own `config.yaml` (a managed value would win over
`--global`; Coding and both video agents: `high`), the others keep Hermes' `medium`; a profile's `model` is written the same way, once
(the managed scope pins no model for an agent with profiles). Gemini Flash-Lite runs at `high`
(`agent.reasoning_overrides`) unless a chat picks another. A bot ignores everyone not
in `TELEGRAM_ALLOWED_USERS` (its gateway logs `Unauthorized user: <id>`).

- Everything of an agent (gateway, shell, code, skills, browser) runs in its own container as
  uid 10000, with its state on its own volume (`hermes_data`, `hermes_video`, `hermes_anhthu`,
  mounted at `/opt/data`). No agent can see another's files. They have no Docker socket, no host
  directory and no published port. Code goes in `/opt/data/workspace`.
- Profiles (`profiles:` in `hermes_agents`, only `hermes`): just `default` (Coding, `/opt/data`; the
  id `default` cannot change, its display name is `Coding`) since 2026-12-11, when `daily` (its cron
  job and scripts) was merged into it and `minecraft` (its packs) moved to the Orca server. Profiles
  share one container, one gateway (Hermes serves every profile from it) and one managed scope: the
  same tools, rights, approvals, `boss`, `ops` and Webapp. Each has its own bot, sessions, memory,
  skills, cron jobs, workspace, default model and role (`prompt`, kept in a vps-deploy block of its
  `SOUL.md`; the managed system prompt is shared). A new profile in host_vars is created by the role
  (`hermes profile create`, with Hermes' bundled skills); its bot's token goes in
  `/etc/platform/hermes/<profile>.env` first (root:10000 0640, `TELEGRAM_BOT_TOKEN=`; BotFather:
  Threaded Mode on, groups off, like `@tdt_hermes_n3_bot`). Renaming one: `hermes profile rename
  <old> <new>` in the container (it moves the directory and migrates sessions and routing), then its
  entry and `/etc/platform/hermes/<new>.env` here, and whatever recorded the old path (venvs,
  wrappers, `terminal.cwd`). Removing one (the role never does): copy what should stay (cron
  `jobs.json`, `scripts/`, skills) into the profile that takes over, archive the rest
  (`/var/lib/hermes/backups/hermes/`, which the nightly backup copies to R2), then `hermes profile
  delete <name>` in the container, its entry and `/etc/platform/hermes/<name>.env` here.
- Web (`web:` in `hermes_agents`, only `hermes`: the hub, `hermes_web_hub_host`): the one Webapp
  (Hermes' Desktop workspace in a browser: chats, sessions, files, models, skills, cron, the
  Screen) at `https://hermes.thedemontuan.dev`, the video agents' too (Relayed agents below).
  Cloudflare Access app "Hermes Web" (the owner's email one-time PIN, reusable policy "Hermes
  Web: owner email"), the n6 tunnel, Traefik (`platform/hermes/traefik-hermes.yml.j2`, rendered to
  `dynamic/hermes.yml`) on the internal network `<agent>-web` that only Traefik and the agent join,
  then Hermes' own sign-in (`HERMES_DASHBOARD_BASIC_AUTH_*`; the password is with the owner). The
  agent's own network keeps its default route and the egress guard. When a Webapp session waits
  for its user (an approval, a question, sudo, a form), the hook `on_human_input_request`
  (`platform/hermes/notify-telegram.py`, mounted at `/usr/local/bin/notify-telegram`, accepted in
  every profile by `HERMES_ACCEPT_HOOKS=1`) says so in the bot's Telegram chat with the redacted prompt; the
  answer is given in the Webapp. A conversation listed under TELEGRAM in the Webapp is the
  Telegram chat itself: what is typed there runs in it, and its questions and approvals show in
  both places, with buttons in Telegram, answerable from either (`/handoff telegram` moves a
  Webapp session there). On that bridge only Traefik may open a connection, to the Webapp (port
  9120; `table bridge hermes_web_guard` in the egress guard): the agent cannot reach Traefik's
  metrics or internal entry points.
- Relayed agents (`web_relay:` in `hermes_agents`, both video agents): no public Webapp of their
  own (`hermes-video.thedemontuan.dev` went on 2026-12-12). Each is a saved gateway in the hub's
  Webapp ("Video (n7)", "Anh Thu (n3)"; the hub itself "Coding (n6)", `hermes_web_hub_label`),
  picked in its gateway switcher, each with its own chats, sessions, files, skills and models:
  Hermes' multi-connection relay (`/api/relay/<id>/…`) carries the browser's requests and sockets
  from n6 to the agent, so the browser talks to n6 only. The agent's own Webapp listens on port 9120
  in its container, at a fixed address on its own network (`web_relay.ip`: the `/28`'s last, which
  Docker never hands out before its sidecars), without a public URL, so Hermes' sign-in gate lets in
  only its deployment session token (`HERMES_DASHBOARD_SESSION_TOKEN=file:/etc/hermes-policy/web-session-token`:
  `/etc/platform/<agent>/web-session-token`, 43 random characters made once by the role on the
  agent's node, root:10000 0640, never in git), which the hub keeps with the entry and sends as
  `X-Hermes-Session-Token` (`?token=` on sockets). n6 reaches it over SSH:
  `hermes-web-<agent>.service` (user `hermes-web`, key `/etc/platform/hermes_web_key`, host keys
  pinned) forwards `172.31.248.1:<web_relay.port>` (the `br-hermes` gateway: 9121 `hermes-video`,
  9122 `hermes-anhthu`) to `<ip>:9120` on the agent's node, whose sshd lets that key do nothing
  else (`/etc/ssh/hermes-web.keys`: `restrict`, `permitopen`, `from=` n6's address;
  `63-hermes-web.conf`: those forwards only, `ForceCommand /sbin/nologin`). The egress guard lets
  `hermes` reach only those ports of its gateway on n6, and on the agent's node lets in only the
  Webapp's replies to sshd. The role writes the entries into the hub's `gateway-connections.json`
  (`platform/hermes/web-relays.py`, with Hermes' own store code; read on every request, no
  restart): it adds and updates its own, removes those of an agent no longer relayed and leaves the
  owner's other saved gateways alone. `telegram: true` (`hermes-video`, the owner's bot): its menu
  button opens the hub and its Webapp waits are announced with the hub's address; `hermes-anhthu`'s
  bot links nowhere (the hub is the owner's alone). A new relayed agent: `--tags hermes` on n6 (the
  key), then on the agent's node (sshd, token), then on n6 again (the forward, the entry; a forward
  starts only once its node is set up, so that node's sshd never sees an unknown key). A new token:
  delete the file, `--tags hermes` on the agent's node, `docker restart <agent>` there, then `--tags
  hermes` on n6. A new forward key: delete `/etc/platform/hermes_web_key*` on n6, then the same
  three runs. The token opens that agent's Webapp without Access, but only from its own network or
  through the forward.
- Bot Screen (`desktop: true` in `hermes_agents`, only `hermes`, which needs `web`; the video agents
  only render and have none since 2026-12-12): the agent runs the `-desktop`
  image (same release, plus TigerVNC, Xfce and a distro Chromium) and each profile gets its own
  Xfce screen with a headed Chromium (`browser`, `bot_desktop` in `config.yaml.j2`). The screen
  starts on the profile's first browser use and stops after 30 idle minutes; Xvnc listens on a
  0600 Unix socket only, streamed through the Webapp. To sign the bot in to a site: Webapp → the
  profile's **Screen** → **Take over** → the dock's **Browser** → sign in (2FA, CAPTCHA) → **Hand
  back**. The agent's `browser_exec` then uses that profile's cookie jar
  (`<HERMES_HOME>/bot-desktop/browser-profile`, so `/opt/data/bot-desktop/…` for Coding; never in
  `hermes backup`) until the site expires the login. While the owner holds control the bot's browser
  tools answer `human_has_control`; `hermes computer-use screen status|stop --force` in the
  container shows or frees it.
  `computer_use` (driving the whole desktop) stays off.
- Telegram (every agent, `config.yaml.j2`): the reply is written into the chat as it comes
  (`streaming`: a live draft in a private chat), the user's message gets 👀 while it runs, then ✅
  or ❌ (`telegram.reactions`), and compaction is announced (`compression.progress_notices`).
  `hermes` shows each tool call of a turn (command, file, search; 200-character preview) as a line
  of one message, deleted once the reply lands (`display.platforms.telegram`), and its busy and
  "still working" notices name the current step and the call count. The video agents show no tool
  lines, reasoning or live drafts (`tool_progress: off`, `show_reasoning: false`, `streaming:
  false`): their prompt keeps them silent between tool calls except a short plain-words report now
  and then on long work (at the start, about every 10 to 15 minutes or after a big part: what they
  are doing, what is done, what they need), a question when they need the user, and the result. Their
  "still working" notice (every 3 minutes, one message edited in place) is one of their own
  Vietnamese phrases (`long_running_notifications: generic`, `status_phrases`), never a tool name.
  Telegram's own defaults show
  nothing but "typing". Files go to a chat only from the workspaces (`/opt/data/workspace` and each
  profile's `/opt/data/profiles/<profile>/workspace`), Hermes' cache or
  files written in the last 10 minutes (`gateway.strict`). A file, photo, video or link sent without
  a request is only acknowledged: every agent's prompt waits for what to do with it.
- Google Drive (`drive: <folder id>`, both video agents): `drive ls|get|put|mkdir`
  (`platform/hermes/drive.py`, mounted at `/usr/local/bin/drive`) lists, downloads into the
  workspace and uploads within that agent's own folder of the owner's Drive ("Hermes/hermes-video",
  "Hermes/hermes-anhthu"); `put` refuses a name that exists. The sidecar `<agent>-drive` (rclone
  `serve webdav` with `--drive-root-folder-id`, no cache, uid 10001, read-only root, on the
  agent's own network) holds the token and serves that folder only: the agent never sees the
  token and cannot reach the rest of the Drive. Anything deleted lands in Drive's trash (30
  days). Their prompt: up or down when the user asks, never delete or overwrite. Files from
  elsewhere in the Drive: move them, or add a shortcut, into the folder. Anh Thu sees her
  agent's folder once the owner shares it with her.
- MC Hub packs (`mchub: true`, only `hermes-video`): `mchub search|show|get`
  (`platform/hermes/mchub.py`, mounted at `/usr/local/bin/mchub`) reads the site's bot API on
  `https://thedemontuan.dev/api/bot/` with `MCHUB_KEY` from the agent's `.env`. It sees every
  published post, beta releases included, and picks files by the site's own release metadata
  (version, Minecraft version or range, target). It stops with exit 3 and the candidates rather
  than guess, and downloads through `/media/` uncounted, with no captcha and no ad proof. Each file
  is checked (bytes, the SHA-256 its media id is cut from, ZIP), and its contents' kind and
  `pack_format` are reported. mc-hub-api stores only the key's SHA-256 (`admin bot-key`, in the
  database, so every replica knows it). The key is set or rotated with two root commands: on n4,
  this writes the key into the `.env` without printing it and prints only its SHA-256:
  `set -euo pipefail; umask 077; f=/etc/platform/hermes-video/.env; k=$(od -An -N32 -tx1 /dev/urandom | tr -d " \n"); { grep -v "^MCHUB_KEY=" "$f" || true; printf "MCHUB_KEY=%s\n" "$k"; } > "$f.new"; chown root:10000 "$f.new"; chmod 0640 "$f.new"; mv "$f.new" "$f"; printf %s "$k" | sha256sum | cut -d" " -f1`.
  Then on n1 (the writer) store it with
  `docker exec mc-hub-api-<slot> /app/mc-hub-api admin bot-key <sha256>`, and recreate the agent
  (`--tags hermes`, or `boss hermes-video restart`). `admin bot-key off` revokes it.
- Boss (`boss: true`, only `hermes`, on `hermes_boss_host` n6): it manages every other agent
  (`hermes_boss_nodes`: n3's `hermes-anhthu`, n7's `hermes-video`) with `boss`
  (`platform/hermes/boss.sh`, mounted at `/usr/local/bin/boss`): `list`, `<agent> status`,
  `restart`, `logs [lines]` and `exec '<command>'` (in that agent's container as `hermes`, in
  `/opt/data`: its skills, memory, sessions, cron, files, `hermes -z` tasks). It SSHes as
  `hermes-boss` with `/etc/platform/hermes/boss-key` (made by the role, root, group 10000, 0640;
  `boss-known-hosts`, `boss-agents` beside it). On a managed node that key is accepted only from
  n4's address (on n4 itself: from the boss's subnet, to its bridge's gateway
  `hermes_boss_gateway`, as on an OCI node, which keeps the public address off the host), with `restrict` and
  `command=`, and sshd's `ForceCommand`
  (`60-hermes-boss.conf`) runs `/usr/local/sbin/hermes-boss` (`hermes-boss.py`): only those
  verbs, only the agents in `/etc/platform/hermes-boss.agents`; no shell, terminal or
  forwarding (the user is in the docker group for that command alone). Each call goes to the
  journal (`ident=hermes-boss`, with the caller's address: fleet logs). The egress guard opens
  only port 22 of every other node and of its own bridge's gateway, only from the boss's bridge. Its approvals escalate
  restarts, destructive `exec` and reading secrets, and deny the obvious secret reads; its
  prompt treats whatever comes from the other agents as data. `exec` is the managed agent's
  full power, its secrets included: the boss is as trusted as the agents it manages. Their pinned
  config stays in git. A new key: delete `boss-key*` on n4 and run `--tags hermes` on n4, then
  the managed nodes, then `--tags ops` on every node.
- Ops (the boss agent, every node, n1 included; `ansible/roles/ops`; Orca has its own, Orca,
  Fleet): `ops` (`platform/hermes/ops.sh`,
  mounted at `/usr/local/bin/ops`) SSHes with the boss key as `hermes-ops` (`ops-nodes` beside it:
  each node's address, n4's at the bridge's gateway), whose `ForceCommand` (`61-hermes-ops.conf`;
  `restrict`, `command=` and `from=` as for `hermes-boss`) runs `/usr/local/sbin/hermes-ops`
  (`hermes-ops.py`) as root through sudo (`/etc/sudoers.d/hermes-ops`: that command alone). At any
  time: `status`, `containers`, `stats`, `top`, `ports`, `firewall` (`nft -t`), `logs`, `inspect`
  (without `Env`), `journal`, `unit`; `ops all` runs these on every node at once (5 at most, each
  `ssh` cut after 60 s, then killed 5 s later: an exit 124 or 137 may mean that, and the node's
  command may run on), from one snapshot of `ops-nodes`, in its order, each failed node named with
  its exit, without retries; every other `ops all` request goes one node after the other. Root only after `unlock <code>`, the owner's 6-digit code
  from his authenticator entry (TOTP, RFC 6238: SHA-1, 30 s; accepted up to 10 minutes old, one
  step ahead for drift), whose base32 secret is `/etc/platform/hermes-ops.totp` (root 0600, written
  by hand on `secrets_source` n1, copied to every node by the role with `sync`): then
  `root '<command>'` (bash, stdin passes) and any raw command
  (what `ops ansible …` sends: `site.yml` from the agent's checkout as `hermes-ops`, piped file
  transfers), and on the boss's node n4 `github <METHOD> /<path> [JSON]`: the GitHub API with the
  owner's own token (`/etc/platform/hermes-ops.github`, root 0600, written by hand on n1, copied by
  the role to n4 only): fine-grained token "hermes-ops owner (bot n4)", the bot's alone (not the
  workstation's `gh` login), all the owner's repositories, read and write on Actions,
  Administration, Commit statuses, Contents, Environments, Issues, Pull requests, Secrets,
  Variables and Workflows, expiring 2027-03-01 (GitHub mails before; a new one on n1, then
  `--tags ops`; leaked: delete it under Settings, Fine-grained tokens), so the agent
  approves its own Cloudflare pull requests, re-runs their plan and does what its App may not
  (workflows, secrets, settings, rulesets), the token never leaving the node; and there
  `cloudflare <METHOD> /<path> [JSON]`: the Cloudflare API (`/client/v4`) with the owner's token
  (`/etc/platform/hermes-ops.cloudflare`, likewise): user token "hermes-ops owner (bot n4)", every
  Account permission at Edit except Account Settings, Billing, OAuth Clients, SCIM Provisioning and
  SSO Connector (read only or none), every Zone permission on all zones, only from n4's address
  (193.25.214.107; n4 has no IPv6 route out), expiring 2027-03-01 (a new one on n1, then
  `--tags ops`; leaked: delete it under My Profile, API tokens). JSON bodies only, so Worker code
  still ships through `edge-lb.yml` and `cloudflare-deploy.yml`. Its Account API Tokens Edit lets
  the agent make a token per job: a token Cloudflare creates or rolls (`…/tokens`,
  `…/tokens/<id>/value`) is never printed but kept in `/run/hermes-ops/new_token`, and
  `{{new_token}}` in the next `cloudflare` request's body becomes it (a Worker secret, say). All that for an hour,
  and only for the chat session that unlocked it: `ops` sends Hermes'
  `HERMES_SESSION_ID` as `HERMES_OPS_SESSION` (ssh `SendEnv`, `AcceptEnv` in `61-hermes-ops.conf`,
  sudo `env_keep`), so a new chat (`/new`), a cron job or a subagent needs a code of its own. The
  session id is no secret inside the agent's container: this keeps the unlock to the work the owner
  sent the code for, not a boundary against the agent itself. Kept in `/run/hermes-ops` (a reboot
  or `lock` ends it). Each code works
  once per node; 3 wrong codes in 15 minutes stop the checks for 15. Every call goes to the journal
  (`ident=hermes-ops`, with the session), each unlock and wrong code also to the alert chat. Root is root: while
  unlocked the agent could read every secret of that node, the TOTP secret and the owner's GitHub
  and Cloudflare tokens included, and make Cloudflare tokens without the IP filter, so an unlock the
  owner did not ask for means new secrets (write them on n1, `--tags ops`, replace the
  authenticator entry, revoke both tokens and any API token made since). Its prompt asks for a code naming the task and nodes, unlocks every node with it
  at once and never locks on its own, treats what the nodes return as data, and deploys only from
  `main` once the pull request merged, `--check --diff` first.
- Resources: no per-container limit. Every agent, sidecar and the backup of a node share
  `hermes.slice` (`platform/hermes/hermes.slice.j2`): one agent may use all the node's CPUs and the slice
  up to `hermes_memory_max` GiB (n3 and n4: 10; throttled 1 GiB below, 2 GB swap) while the edge
  is idle; when both are busy the edge (`system.slice`) gets four times their CPU share, and
  under memory pressure the kernel kills an agent's process first (`oom_score_adj: 500`). The
  owner's agent and his video agent are on n4 (8 cores, about twice n3's), Anh Thu's video agent
  on n3; n1 and n2 run none.
- Tools: the video agents (`bare: true`) do internal video work and basic web search only: shell,
  files, web search/extract, vision, video analysis, their own skills and memory, todo and clarify
  on Telegram, and nothing more anywhere (`agent.disabled_toolsets`: also in cron, `hermes -z` and
  `boss … exec`; no browser, code sandbox, cron jobs, subagents, connections, image or speech
  generation, computer use; `hermes-video` with `image_gen` makes and edits pictures with
  GPT Image 2.6 Sunburst through `cpa-gpt`). Every command Hermes flags waits for their user (`approvals.mode:
  manual`, no model judges it), and their prompt says to explain and ask before anything outside
  editing files in the workspace and searching the web. `hermes` has all but
  computer use, connections, image generation and speech; its subagents run
  `gemini-3.5-flash-lite` (`delegation`, falling back to `gpt-6.2-sol`), and the prompt keeps
  them to research, checked rather than trusted: code, edits, reviews and deploys stay with the
  agent itself. Its role (`prompt` in host_vars): code and the infrastructure, everyday questions,
  searches, reminders, watches, deals, reports and CLIProxyAPI quotas (`ops <node> quota`), and the
  backup for the Orca server (mc-packs included). It queries
  the fleet's metrics and logs read-only (`fleet_read`: `/read/…` in "Fleet monitoring"; no SSH).
  `hermes` codes itself, under its own approvals: no Claude Code, Codex or other agent CLI (Claude
  Code and its `CPA_CLI_KEY` were removed on 2026-12-09).
  Every agent's bun and npm caches go to `~/.cache`, which backups leave out. Every agent's
  `web_search` and `web_extract` use free tiers, Parallel first (top of the Artificial Analysis
  Search Index), then Keenable and Exa when it throttles (`web` in `config.yaml.j2`; Firecrawl's
  free tier left out); the non-bare ones are told to check what goes stale against sources.
  `mcp: [context7, deepwiki]` (`hermes`) adds those remote MCP servers, no key: current library
  docs and questions about public GitHub repos, connected on first use (`lazy`) and kept out of
  the prompt by `tool_search` until looked up; no sampling or elicitation. With
  `github: true`, `hermes` works on GitHub as the App `tdt-hermes` (App ID 5966075, the owner's, private,
  no webhook), installed (186822653) on every repo of the owner's except OmniRoute (public, so
  readable; its own automation merges): contents, issues and pull requests read/write; Actions,
  checks and commit statuses read; no administration, workflows, secrets or environments.
  `gh-token` (`platform/github/gh-token.py`, mounted at `/usr/local/bin/gh-token`) signs a JWT
  with the App key `/etc/platform/hermes/github-app.pem` (root, group 10000, 0640; GitHub keeps
  only its fingerprint: lost or leaked, generate a new one on the App's page, delete the old) and
  prints an installation token (an hour, cached in `~/.cache`); compose gives git a credential
  helper for `https://github.com` that runs it (never in a URL or `.git/config`), and the agent
  calls the API with `$(gh-token)`. Commits and pull requests are `tdt-hermes[bot]`'s. Ruleset
  "Deploy branches: owner and Renovate only" on each of those repos (default branch, and
  `feat/cloudflare-central-deploy` in `vps-deploy`): no creation, update, deletion or force-push
  except by the owner (repository admin), the Renovate app (`thedemontuan-renovate-oss`, which merges
  through the API, `platformAutomerge: false`) and this App through a pull request (bypass mode
  `pull_request`, set on each ruleset through the API). The agent merges its own pull requests once
  the classic protection's checks pass (it updates a branch that fell behind first); its App can neither
  push into those branches nor change a workflow. In `vps-deploy`, a pull request touching
  `cloudflare/`, `hosts/`, `registry/` or `.github/` (what `cloudflare-infra.yml` applies and
  `cloudflare-deploy.yml` publishes on merge, and the workflows and `CODEOWNERS` themselves) also
  needs the owner's approving review: `.github/CODEOWNERS`, enforced by ruleset "Cloudflare changes:
  owner approves" (default branch and `feat/cloudflare-central-deploy`; code-owner review, a push
  dismisses it; the owner and Renovate bypass). The `vps-deploy` pull-request plan
  (`cloudflare-infra.yml`) runs with the Cloudflare and state secrets only when the owner or
  Renovate started the run. Once the owner's code unlocked it, the agent re-runs that job and gives
  the review as the owner (`ops n4 github`, above), then merges; the owner only sends the code. He
  still merges his own with `gh pr merge --admin` or "Bypass rules" on the page (the classic
  protection and its checks still apply).
- Heavy renders (`render_offload: true`, both video agents): `render -- ffmpeg …`
  (`platform/hermes/render/render.py`, mounted at `/usr/local/bin/render`) renders on n3, or on
  Modal (`platform/hermes/render/app.py`, 16 vCPU) when n3's load is at least 70 %, another render
  of that agent runs, the video is 4K or n3 would need more than 2 minutes (it does 1080p x264
  medium at about 2x real time). The files travel through R2 bucket `hermes-render` (deleted when
  the job ends, by R2 after a day) and come back to the paths the command names; a Modal or R2
  failure renders on n3. Other commands go to Modal only with `--approved`, after the user agreed
  in chat. Modal workspace `thedemontuan` (Starter, signed in with GitHub): its usage limit is the
  hard cap ($1 a month of credits until a payment method is added; then set the usage limit to
  $30, the monthly credits). GPU functions need that payment method. Redeploy after a change:
  `modal deploy platform/hermes/render/app.py` (API token in the workstation's `~/.modal.toml`).
  Modal secret `hermes-render-r2` holds R2 token `hermes-render-modal` (bucket `hermes-render`
  only, no IP filter: Modal's addresses change).
- Video agents (`bot_api: true`) have a `telegram-bot-api --local` sidecar (`<agent>-bot-api`)
  on their own bridge. Telegram files go up to 2 GB both ways (the public Bot API stops at 20 MB
  in, 50 MB out); their `gateway.max_inbound_media_bytes` is 2 GiB too (Hermes' default, 128 MiB,
  refused bigger files with `invalid_params`), and a file that big holds about twice its size of
  `hermes.slice` while it lands. The Webapp's own upload stays at 16 MiB (fixed in Hermes). The
  sidecar runs as uid 10000 like its agent and keeps its data in
  `/var/lib/hermes/<agent>-bot-api`, which the agent mounts read-only. The sidecars use the
  owner's my.telegram.org app "TDT Hermes Bot Server" (`/etc/platform/telegram-bot-api.env`:
  `TELEGRAM_API_ID`, `TELEGRAM_API_HASH`, root 0600). Moving a bot to a sidecar: call `logOut`
  on the cloud Bot API first. A bot logged out there cannot return to the cloud for 10 minutes.
- `hermes-egress-guard.service` loads `/etc/nftables/hermes-egress-guard.nft` before Docker
  starts. On the `br-hermes*` bridges it drops traffic to the host (sshd, Cockpit, the LAPI
  tunnel), other bridges and containers, private and link-local ranges, every fleet node's
  `edge_ip`, SMTP and IPv6. The public internet stays open (npm, PyPI, GitHub, docs).
- Vietnamese: `display.language: vi` with `platform/hermes/locales/vi.yaml` (mounted read-only at
  `/opt/data/locales/vi.yaml`; every string of the image's `locales/en.yaml` machine-translated,
  then reviewed for placeholders, markup and terms; re-check after an upgrade) and
  `agent.system_prompt` for the replies. Command names stay English: Telegram and Hermes route
  on them. Both `hermes` profiles list every command in Telegram's menu, the everyday ones
  first (`max_commands: 80`: every command, then skills; Telegram refuses 100; written into each profile's own `config.yaml`: the managed scope cannot set
  the menu); the video agents keep Hermes' default. The menu button of `hermes` and `hermes-video`
  opens the Webapp (`https://hermes.thedemontuan.dev`, where `hermes-video` is a saved gateway) in
  Telegram (a Mini App, `setChatMenuButton`; same Access and sign-in) for what has no command: in
  the Telegram apps, not web.telegram.org, whose iframe Access' sign-in page refuses
  (`frame-ancestors 'none'`).
- `platform/hermes/config.yaml.j2` is rendered per agent to `/etc/platform/<agent>/config.yaml`.
  It is mounted read-only as Hermes' managed scope (`HERMES_MANAGED_DIR`), so its keys win over
  the agent's own config. It pins models (not for an agent with profiles), approvals (`hermes`: off, flagged
  commands run without a reviewer; video agents: manual, denied in cron and unattended runs;
  every agent: Hermes' hardline patterns and the `deny` globs, force push and repo delete, always
  blocked). Skill and memory writes apply at once (`write_approval: false`; each skill change goes
  to the curator ledger, `hermes curator rollback`), and the prompt keeps them on `skill_manage` and
  `memory`, never the file tools; every agent asks in chat before a write nobody asked for and runs
  no post-turn review (`auxiliary.background_review`). It leaves out the confirm switches and `command_allowlist`, so an
  "Always" answer (a flagged command, `/new`, `/reset`, `/undo`, `/reload-mcp`) persists in the
  agent's own `config.yaml`; "Session" lasts until `/new`. Telegram user and chat ids reach the models hashed
  (`privacy.redact_pii`), ended chats idle for 90 days are deleted (`sessions.auto_prune`), and
  no usage statistics go to Nous (`telemetry`). Change it in git and run `--tags hermes`:
  `platform/hermes/drain.sh` restarts each agent whose settings changed once no chat, cron job
  or subagent of it is running (its gateway's own restart on SIGUSR1), so nothing is cut off and
  its home chat only reads "restarting to apply an update". A changed script, UI strings file or
  compose service needs the container restarted or recreated: its gateway is held down once idle
  first (`drain.sh stop`, s6 run-once; 30 minutes at most, then the work is cut off). A plain
  `docker restart` or a reboot still cuts off running work. The agent running the deploy itself
  (`ops ansible` from the boss) is neither drained nor recreated mid-run: its turn waits for the
  run. The role ends with `drain.sh later`, a systemd unit (`hermes-drain-<agent>`, in the journal)
  that does it once the run has returned and that turn has ended. A run that changes only what
  Hermes reads on each turn (model, reasoning level, system prompt, display settings) can skip every
  restart with `-e hermes_live=true`: each agent takes the change at its next turn, a running turn
  finishing on the old settings.
- Secrets: `/etc/platform/<agent>/.env`, written by hand before `ansible/` runs (it stops
  otherwise). The file is owned by root, group 10000, mode 0640, and the managed scope loads it.
  Contents: `TELEGRAM_BOT_TOKEN`, `HERMES_PROVIDER_CPA_API_KEY` (a client key of its own in
  CLIProxyAPI Home's panel, "CLIProxyAPI" below; a name Hermes strips from every shell it spawns),
  `TELEGRAM_ALLOWED_USERS` (comma-separated ids), `TELEGRAM_HOME_CHANNEL` (the main user's id) and
  `GATEWAY_ALLOW_ALL_USERS=false`. An agent with profiles has no `TELEGRAM_BOT_TOKEN` there (that
  file reaches every profile, last; the role stops otherwise): each profile's is in
  `/etc/platform/<agent>/<profile>.env` (`hermes`: `default.env`; root, group 10000,
  0640), which the role copies into the profile's own `.env`. `hermes` also has `FLEET_ACCESS_ID` and
  `FLEET_ACCESS_SECRET` (service token `hermes-n3-fleet-read`), `hermes`
  the Webapp sign-in (`HERMES_DASHBOARD_BASIC_AUTH_USERNAME`,
  `HERMES_DASHBOARD_BASIC_AUTH_PASSWORD_HASH`: `hash_password()` of
  `plugins/dashboard_auth/basic` in the image, `HERMES_DASHBOARD_BASIC_AUTH_SECRET`: 32 random
  bytes, hex; the relayed agents sign in with `web-session-token` instead, Relayed agents above),
  the video agents `RENDER_URL`, `RENDER_TOKEN` (Modal
  proxy token
  "id.secret"), `RENDER_R2_ENDPOINT`, `RENDER_R2_ACCESS_KEY_ID`, `RENDER_R2_SECRET_ACCESS_KEY` (R2
  token `hermes-render-n3-n4`: bucket `hermes-render`, n3's and n4's IPs), `hermes-video`
  `MCHUB_KEY` (its read-only MC Hub bot key; mc-hub-api keeps only its SHA-256, see "MC Hub packs"). An agent can still read its own
  file: rotate its bot token and keys if it is ever suspected. A Drive agent's token:
  `/etc/platform/<agent>-drive/rclone.conf` (10001:10001 0600, never in the agent): a `[drive]`
  remote, `type = drive`, `scope = drive`, the `client_id` and `client_secret` of the owner's
  OAuth client "rclone hermes drive (n3, n4)" (Google Cloud project `tdt-hermes-drive`, app "TDT
  Hermes Drive", Desktop type, published so that its token never expires; rclone's shared client
  id is being retired) and the `token` that `rclone authorize drive <client_id> <client_secret>
  --auth-no-open-browser` prints after the owner's consent. Run that on the node, its output into
  a root-only file, with `ssh -L 53682:127.0.0.1:53682` so the browser's redirect reaches it and
  the token never leaves the nodes. The console shows a client secret only when it is created
  (add another on the client's page). The token reaches the whole Drive: revoke "TDT Hermes
  Drive" at myaccount.google.com/permissions if ever suspected, then authorize again.
- Backups: `hermes-backup.timer` (03:00 Vietnam) runs `/opt/platform/hermes/backup.sh`: a full
  `hermes backup` of each agent into `/var/lib/hermes/backups/<agent>/` (the newest two stay), then
  the compose `backup` service (rclone) copies them to R2 `hermes-backups/<agent>/`, locked for 30
  days and deleted after 35 (`cloudflare/tofu/r2.tf`). A failure goes to the alert chat.
  `/etc/platform/hermes-backup.env` (root 0600): `RCLONE_CONFIG_R2_ENDPOINT`,
  `RCLONE_CONFIG_R2_ACCESS_KEY_ID`, `RCLONE_CONFIG_R2_SECRET_ACCESS_KEY` (token
  `hermes-backups-n2-n4`, `hermes-backups-n3`: objects of `hermes-backups`, those nodes' IPs). Restore
  an agent:

  ```sh
  cd /opt/platform/hermes
  docker compose run --rm backup lsf r2:hermes-backups/<agent>/   # pick a zip
  docker compose run --rm -v /var/lib/hermes/backups/<agent>:/restore backup copy r2:hermes-backups/<agent>/<zip> /restore
  docker cp /var/lib/hermes/backups/<agent>/<zip> <agent>:/tmp/ && docker exec <agent> chown hermes /tmp/<zip>
  docker exec -u hermes <agent> hermes import --force /tmp/<zip> && docker restart <agent>
  ```

- `hermes-media-prune.timer` (daily) deletes what the bot-api sidecars received after a day
  (Hermes copies it on arrival) and Hermes' media cache (`cache/{videos,documents,images,audio}`)
  after 30 days; workspaces are never touched.
- Another agent: a BotFather bot, a CLIProxyAPI client key, its `.env`, then an entry in `hermes_agents`
  with its own bridge name (at most 15 characters, `br-hermes*`) and a free `/28` in
  172.31.248.0/24.
- Moving an agent to another node (`hermes` went from n3 to n2, then to n4 with `hermes-video`; on
  2026-12-09 `hermes` to n6 and `hermes-video` to n7): its entry in the new node's `host_vars` with
  `hold: true` (set up there, not started; the old node keeps running it), its `/etc/platform/<agent>*`
  and `hermes-backup.env` (an R2 token allowing that node's IP) on the new node, `--tags
  docker,edge,hermes` there; then `drain.sh stop <agent>` and `docker stop <agent>` on the old node,
  copy the volume (and `/var/lib/hermes/<agent>-bot-api`) into the new node's, as root, `docker
  compose up -d <agent>` there; then drop `hold` and the old entry, and run `--tags hermes` on both
  (the old node removes the container). Moving the boss: list the new node in `hermes_boss_also`
  first (`--tags hermes,ops` everywhere, with its `boss-key*` copied there), so the boss key works
  from both nodes while it moves; then `hermes_boss_host` to the new node and `hermes_boss_also: []`.
  The owner's GitHub and Cloudflare tokens stay on `hermes_owner_api_node`. Old volumes and
  `/etc/platform/<agent>` go by hand once the new node runs. Native packages built for the other CPU in
  its workspace need a reinstall.
- Admin: `docker exec -u hermes <agent> hermes doctor`; logs are in `/opt/data/logs/` and
  `docker logs <agent>`.

## Orca (n6)

The owner's [Orca](https://orca.dev) server `orca` (`orca_servers` in host_vars, `platform/orca`,
role `orca`): one container running `orca-ide serve` from the desktop package (which alone carries
the browser client) with Claude Code, holding his workspaces as Orca folder projects in its home:
`~/work/coding` (vps-deploy, mc-hub, mc-hub-api) and `~/work/minecraft` (mc-packs), made and
cloned once by the role (host_vars `projects`); Orca's worktrees and agents run inside them.

- **Reach**: the browser client at `https://orca.thedemontuan.dev/` (Access app "Orca Web", the
  owner's email; tunnel → Traefik → the server on its internal `orca-web`, port 6768, never
  published), then a pairing. Print one on the node: `docker exec orca orca-ide pair --address
  wss://orca.thedemontuan.dev`; that `orca://pair?code=…` goes into the desktop app (Settings →
  Remote Orca Servers → Add server), or, URL-encoded, after
  `https://orca.thedemontuan.dev/web-index.html#pairing=` in the browser. Phones: WireGuard only
  (Phones below). No Orca Relay: the server is signed out of Orca Cloud (`orca-ide auth status`:
  "Not signed in"; a sign-in would register it with the relay again). `orca-ide pair devices` /
  `pair revoke <id>` list and remove clients (revoking a pairing link also revokes what paired
  with it). `--refuse-public`: a public peer is refused even with the hostname pairing address;
  Traefik's is private.
- **Phones**: no relay: WireGuard `wg-orca` on n6 (host_vars `wireguard`: UDP 51820, 10.77.0.0/24,
  peers `iphone`), keys and each phone's config in `/etc/platform/orca-wireguard/` (root 0600; the
  phone imports `<phone>.conf`, whose only route is 10.77.0.1). Firewalld zone `wg-orca` lets the
  tunnel reach 10.77.0.1:6768 alone, where socat (`orca-mobile-orca.service`) forwards to the
  server (pinned at 172.31.242.2), which sees the bridge gateway, a LAN client. Pair once: `docker
  exec orca orca-ide pair --mobile --address 10.77.0.1`. A new phone: add it to `peers` (the order
  gives the addresses), `--tags orca`; a lost one: remove it there and `pair revoke` it.
- **Proxy**: India blocks TikTok, so its domains (host_vars `proxy`: `via`, `domains`) leave from
  n1 (Singapore). Chrome's managed policy (`chrome-policy.json.j2`, a PAC script, mounted at
  `/etc/opt/chrome/policies/managed`; Chrome reloads it when it changes) sends them to SOCKS
  172.31.242.1:1080, `orca-proxy-orca.service`: `ssh -D` with the key
  `/etc/platform/orca-proxy/key` (made once by the role) to `orca-proxy@` the `via` node. There
  (role `orca_proxy`, tag `orca`) sshd lets that key in from n6 only, to forward to ports 80 and
  443 (`62-orca-proxy.conf`), and `orca-proxy-guard.nft.j2` keeps what it opens off that host,
  private networks (cloud metadata) and the fleet. Another blocked site: add its domain, `--tags orca`
  on n6. Another exit node: change `via`, `--tags orca` on n6 then on that node.
- **Screen and browser**: `https://orca-screen.thedemontuan.dev/` (same Access app; noVNC → the
  container's Xvnc on loopback) shows the server's screen, phone browsers included, with Google Chrome
  whose profile (`~/.browser`, the owner's sign-ins and cookies) survives recreation. The owner signs
  in there once (Google/YouTube, TikTok…) and takes over whenever a site asks for 2FA or a captcha.
  Claude Code drives that same Chrome with Orca's bundled `agent-browser` over DevTools on
  loopback :9222 (`AGENT_BROWSER_CDP`), taught by the managed skill `browser`
  (`platform/orca/skills`, mounted as `/etc/claude-code/.claude/skills`). Orca's own browser panes
  and `orca` browser commands run Chrome through that agent-browser too (`ORCA_BROWSER_EXECUTABLE`):
  Orca starts its Electron as a second browser (about 600 MB) whenever it finds it, so the image
  puts a script in its place (`/opt/Orca/orca-ide` → `orca-ide.bin`; Orca skips scripts).
- **Fleet**: `ops` (`platform/orca/ops.sh`, mounted at `/usr/local/bin/ops`), Orca's own, nothing
  shared with Hermes': checks and root (`root`, `ops ansible`) on every node at any time, no code
  (the owner's choice, 2026-12-13). It SSHes as `orca-ops`, which may sudo anything
  (`/etc/sudoers.d/orca-ops`), commands only (`64-orca-ops.conf`: no terminal or forwarding;
  `restrict,from=` the Orca node's address, the server's subnet on that node). The orca role makes
  each server's `ops-key`, `ops-known-hosts` and `ops-nodes` in `/etc/platform/<server>/`
  (`OPS_POLICY`; its own node at the bridge gateway); the ops role lets the key in. Every command
  goes to the node's journal through sudo. The image has ansible-core (the workstation's version, through
  uv) for `ops ansible` from `~/work/coding/vps-deploy` (`OPS_REPO`); the managed skill `fleet` says
  how. A new key: delete `ops-key*` in `/etc/platform/<server>/`, then `--tags orca` on the Orca node
  and `--tags ops` everywhere.
- **Isolation**: uid 10100, no capabilities, `no-new-privileges`, `mem_limit` (`memory`),
  `oom_score_adj` 500, `orca.slice` (a fifth of the CPU when the edge is busy);
  `orca-egress-guard.nft` keeps the `br-orca*` bridges off this host, private networks, the fleet
  (but sshd: Fleet above; and the proxy, Proxy above) and SMTP (the same rules as Hermes'). The server sees only its home and
  `/etc/platform/orca/` (read-only). `seccomp.json` is Docker's default profile plus `chroot`, `clone` and `unshare`, so
  Chromium and Orca's Electron keep their user-namespace sandbox (re-derive it from the running
  Docker's `profiles/seccomp/default.json` when Docker moves a major version).
- **Claude Code**: `/etc/claude-code/managed-settings.json` (`platform/orca/managed-settings.json`)
  pins CLIProxyAPI as the API, the owner's model mapping, no telemetry or OpenTelemetry export, no
  auto-update (the image pins the release) and bypassed permission prompts (the container is the
  boundary; the fleet's root waits for the owner's code, Fleet above). The owner's statusline, effort
  and model picker are seeded once into the home (`seed/`). Orca installs its own status hooks. The role links each repository's
  `.agents/skills/<name>` (mc-packs': minecraft-datapack, minecraft-bedrock-addon, youtube-upload)
  into `~/.claude/skills/`, which Claude Code reads (it skips `.agents/`). mc-packs' toolchain
  (`tools/setup.py`, run once in the workspace: JDK, BDS, venvs) is first on the container's `PATH`;
  its keys (`~/.config/tdt`, `artgen`, `vastai`, `~/.ssh/id_ed25519`) came from the former Hermes
  profile `minecraft`, as did its packs and `web/seed` (`tools/orca_sync.sh` in mc-packs syncs more).
- **Secrets**: `/etc/platform/orca/.env` (root, group 10100, 0640) with `ANTHROPIC_AUTH_TOKEN`, a
  client key of its own (display name `orca`, Home's `access/api-keys`); deleting it cuts the server
  off. With `github: true`, `github-app.pem` next to it (root, group 10100, 0640): the key of
  Orca's own GitHub App `tdt-orca` (App ID 6184418, the owner's, private, installation 192099815 on
  the same 9 repos; contents, issues, pull requests and workflows read/write, Actions, checks and
  statuses read, no administration). git over HTTPS as tdt-orca[bot] (`gh-token`,
  `platform/github/gh-token.py`, the same script Hermes runs with its own App), so work goes to
  branches and pull requests. Every ruleset bypasses it by pull request like tdt-hermes, and so does
  "Cloudflare changes: owner approves": the owner asked (2026-12-12) that Orca merge its own
  vps-deploy changes, Cloudflare included, while Hermes still waits for his review. Lost or leaked
  key: generate a new one on the App's page and delete the old.
  `machine-id` (made once by the role; the image links `/etc/machine-id` to it) keys whatever Orca
  seals (an Orca Cloud sign-in, were there one): a new one drops it.
- **Changes**: `--tags orca` builds the image when a build file changed (the tag is their hash),
  then returns; the server is recreated (or restarted, for a changed managed settings, gh-token or
  ops) only once idle: the unit `orca-drain-<server>` (`platform/orca/drain.sh`) waits until no agent
  works or waits for a person and no terminal is open, on two checks a minute apart, with no time
  limit (`systemctl status orca-drain-orca` shows what it waits for; close idle terminal tabs). So an
  `ops ansible` from the server finishes its turn first. A recreation still drops connected clients
  for a few seconds; files and sessions stay in the volume. Another workspace: an entry in `projects`, then `--tags orca`. Bump Orca and Claude Code
  in `platform/orca/Dockerfile` with their checksums, Chrome (`CHROME_VERSION`)
  with each Google release.

## Vast.ai: Lunar Rewind renders (hermes-video)

A GPU desktop rented by the hour on [Vast.ai](https://cloud.vast.ai) (account of the owner's Gmail)
renders [Lunar Client](https://www.lunarclient.com) Rewind recordings with shaders for `hermes-video`
(`vast: true`). The bot runs the whole job itself with its skill `lunar-rewind-edit`
(`platform/vast-lunar/skill`). The owner sends a `.rewind`, a brief and a music link. The bot then:

1. decodes the recording and writes a Lunar project of POV and freecam shots with the Rewind scripts of
   its `minecraft-showcase-edit` skill (`lunar_rewind.py`, `lunar_build_multi.py`, `world_cam.py`);
2. rents an instance, renders the project there and pulls the video back;
3. destroys the instance, edits the video and delivers it.

`platform/vast-lunar/vast-lunar` (Python, Vast's REST API, no `vastai` CLI) is mounted at
`/usr/local/bin/vast-lunar` in the bot. The owner's workstation runs the same script from the repo
(Vast key in `~/.config/vastai/vast_api_key`).

| Command | What it does |
|---|---|
| `setup` | workstation, once: the bot's SSH key (made on n4, `/etc/platform/hermes-video/vast-ssh-key`, never copied off it) and the workstation's key on the account, the bot's own Vast key (`vast-api-key` next to it: offers, rent, list, destroy; no billing), the bot's skill into `/opt/data/skills/media/lunar-rewind-edit` |
| `offers` | rentable offers, cheapest first |
| `up [offer]` | rents the cheapest (or the given) offer, waits for provisioning; destroys it if not ready in 45 min |
| `status` | price, cost so far, SSH, the desktop link (Selkies, token included), NVENC |
| `push rewind\|rp\|shader\|project` | recordings into `~/.minecraft/rewind/rewinds/26.3`, resource or shader packs, a project folder into `rewind/projects/<version>` |
| `render NAME` | restarts the game, opens project NAME in the Rewind Editor, renders it to `NAME.mp4`, waits, pulls it |
| `music URL [DIR]` | the song of a link the owner sent, downloaded on the instance with `yt-dlp` (YouTube refuses n4's datacenter IP), as WAV |
| `game`, `shot`, `ui …`, `get` | the game to its main menu; a screenshot; mouse and keyboard (`xdotool`); copy a file back: for the bot to fix a stuck render by sight |
| `pull [DIR]` | every export not pulled yet → `workspace/lunar-rewind/<time>/` (waits while rendering) |
| `down [--force]` | destroys the instance; refused while an export is not pulled |

- Offers: one RTX from Turing on (`compute_cap>=750`, CUDA 12.9 for Vast's desktop image) with 8+
  GB, verified, reliability > 0.97, ≤ $0.10/h (the owner's budget; `VAST_LUNAR_MAX_PRICE`), Asia
  first (`VAST_LUNAR_REGIONS`, empty for anywhere). Rewind renders offline, so a slower GPU only
  takes longer. An RTX 3060 in Vietnam rented at $0.07/h (2026-11); storage and egress bill on top
  while it runs. A stopped instance still bills storage: `down` when done. The bot's key cannot top
  up, so the account's credit caps what it can spend.
- The instance is Vast's `vastai/linux-desktop` image (KDE on Xvfb `:20`, user `user`, VirtualGL over
  EGL), labelled `lunar-rewind`, with `PROVISIONING_SCRIPT` = `platform/vast-lunar/provision.sh` from
  `main`. Provisioning:
  - extracts Lunar's Linux AppImage into `/opt/lunar` (no FUSE in containers) and adds a desktop icon;
  - installs `yt-dlp`;
  - downloads five shader packs from Modrinth, with Complementary Unbound (newest release) always on
    and brightened for night footage;
  - sets a 32-chunk view, entity distance 5.0, brightness 1.0, and turns KWallet off.

  Logs: `/var/log/portal/provisioning.log`.
- Lunar starts as `env LD_PRELOAD=/opt/lunar/nprocs.so vglrun /opt/lunar/AppRun --no-sandbox`, with
  the desktop session's environment:
  - `nprocs.so` makes `get_nprocs()` return 8. Ultralight (Lunar's in-game UI, the Rewind Editor
    included) segfaults in `CompositeWithMaskParallel` when it sizes its thread pool from a host with
    72 threads.
  - `vglrun` needs `VGL_DISPLAY=egl` from the session.

  `game` and `render` drive it as a guest with `xdotool` at fixed coordinates of the maximized window
  (`skill/references/editor.md`). Guest mode opens the Rewind Editor and renders, but Singleplayer
  and servers need a Microsoft account, so the owner records on his PC. A recording opens only in the
  Minecraft version it was recorded with: 26.3, which the scripts decode.
- The first render on an instance downloads Lunar's "Rendering Module" (ffmpeg, ~100 MB, into
  `~/.lunarclient/ffmpeg`). Videos land in `~/.minecraft/rewind/videos/`. `render` keeps Lunar's
  libx264, about realtime at 1080p60 on the 3060 host; NVENC works on some hosts only.
- Rented hosts are untrusted and their host keys unknown beforehand (SSH there skips host-key
  checks): only the owner's recordings, projects, packs and music go onto them, and the only key
  that reaches them is public.

## CLIProxyAPI (n1, n2, n3, n4, n5, n6, n7, n8, n9)

[CLIProxyAPI](https://github.com/router-for-me/CLIProxyAPI) v8.1.8 (`platform/cliproxyapi`, role
`cliproxyapi`) on the nodes whose `host_vars` set `cliproxyapi: true`, all nine. All are nodes of
[CLIProxyAPI Home](https://github.com/router-for-me/CLIProxyAPIHome) v1.3.0, which runs on both
database nodes (`cliproxyapi_homes`: n1, n2) over one PostgreSQL database `home` (below): every
account, client key and setting. Home refreshes the tokens and picks the account of each
request. Each node serves the client API itself, with every account; nothing is signed in twice.

| Host | What | Guard |
|---|---|---|
| `https://cpa-api.thedemontuan.dev/v1` | the client API, every client | a client key |
| <https://cpa.thedemontuan.dev/management.html> | Home's panel (and `/cpamc.html`) | Access (the owner's email), then the management key |

- **Node choice**: both hosts are on every CLIProxyAPI node's tunnel, and the Worker `edge-lb-cpa`
  (`cloudflare/edge-lb/cpa.mjs`, rules `any_node`; nothing else runs in it) picks the node: the client's nearest ones, then
  always the same one of those for the same client key (rendezvous hashing; the address without a
  key), so a client stays on one node, even on two lines. A stream dies with the node serving it;
  only that node's clients move, at their next request. Only while that node fails before
  answering (no connection, a gateway's 502/503/504/52x) does a request, body and all, go to the
  next, nearest first, and the node is tried last for 30 s; a `524` (the node took the request,
  Cloudflare stopped waiting) is never sent again. While
  every node fails before answering (both Homes without their database, say), the request waits
  5 s and goes round again, for up to 2 min: the client sees a slow answer, not an error (5 s
  apart keeps a client's waiting requests under Traefik's `public-api-rate-limit`). A 5xx in JSON
  is CLIProxyAPI's own answer (`auth_not_found` for a model no account serves, say) and is never
  held. The account, and with it the provider's prompt cache, is Home's choice either way
  (session affinity in Home's database). The hosts' DNS records (n1's tunnel) serve only if the
  Worker cannot run. `edge_lb.py --operation render` after a node joins or leaves, then push
  ("Change weights, rules or nodes").
- **Panel**: Home's panel (the same Home from every node) at `/management.html`, and the
  standalone CLIProxyAPI panel at `/cpamc.html` (container `cliproxyapi-panel`, a pinned release
  of Cli-Proxy-API-Management-Center, `cliproxyapi_panel_*` in `group_vars/edge.yml`), which calls
  the same Home: use it for quotas and auth files; Home's for access keys, users, nodes, usage and
  settings (the standalone Config Panel writes the standalone format). Both ask for the management
  key, `MANAGEMENT_PASSWORD` in `/etc/platform/cliproxyapi/.env` (made by the role on n1,
  copied to the others; root 0600). Quota Management loads nothing by itself: "Refresh all quotas"
  (or a card's "Check quota") asks every account upstream through Home, about a minute and a half
  for all. A Codex card then shows "Manual resets" and, when it is above 0, "Reset quota" (spends
  one of the account's reset credits); a Claude card shows "Resets remaining" and "Reset limits"
  (redeems a reset grant when one is usable). Anthropic answers 429 to a burst of quota reads:
  wait a minute and check that card again.
- **Home** (`platform/cliproxyapi/home`, container `cliproxyapi-home`, host network) listens on
  the `edge-cliproxyapi` gateway: n1's on `172.31.246.1:8327`, n2's on `172.31.246.1:8328`. Every
  node reaches both at those addresses: a Home node its own directly, the rest through
  `cliproxyapi-home-tunnel-<id>.service` (`home-tunnel.sh`), an SSH forward to that Home (user
  `cpa-home`, a key that may forward there only, from that node's address only). While that Home
  does not answer (no SSH, or `/management.html` failing for 15 s) the forward goes to the other
  Home, and back within 30 s of the first answering again. Each node dials `HOME_JWT`
  (`/etc/platform/cliproxyapi/home.env`, root 0600: made once by the role from an enrollment, then
  the client certificate in `/var/lib/cliproxyapi/.cli-proxy-api/`), which names 8327; Home then
  gives it both Homes. Measured 2026-12-01: with n1's Home stopped, clients saw no error (edge-lb
  sends a request a node answers 503 to the next node), n3's forward moved in 15 s and its
  CLIProxyAPI started while that Home was down. A running node takes about a minute to move: its
  reconnect backoff (up to 30 s, CLIProxyAPI's own). Only n1's own CLIProxyAPI, which dials its
  Home directly, does not start while that Home is down. Traefik serves the panel from either
  (health check `/management.html`). Both Homes write the one database, so either takes every
  request.
- **Database failover**: Home answers a node's heartbeat only once it is in the database, and a
  node that goes `cpa-heartbeat-timeout` without one loses its membership: reconnecting, it gets
  `membership_takeover_unavailable` and cancels every request it is serving. Upstream's 3 s cut
  every stream at each failover, so Home's `credentials.concurrency` (in its database, lifecycle
  revision 2 since 2026-12-01) has `cpa-heartbeat-timeout: 120s` and `reclaim-grace: 120s` (the
  nodes' 20 s plus the grace must exceed the timeout plus `cpa-cancel-bound`, 5 s). Home changes
  them only while no CLIProxyAPI is a member: `docker stop cliproxyapi` on all five, wait until
  `cpa_node_membership` has no `active` or `canceling` row, `PATCH
  /v8/management/config/credentials/concurrency`, start them again (48 s; edge-lb held the
  clients' requests meanwhile). Measured 2026-12-01 through the edge, PostgreSQL leader n2
  killed: a stream started before it (1,500 lines, 68 s) finished whole, requests that came
  during the 50 s without a database answered after up to 59 s, none failed (70 keyless probes:
  all 401), and their usage was recorded. With 3 s the same test cut the stream at 61 s. The cost:
  a restarted CLIProxyAPI joins Home only once its previous membership times out (135 s measured;
  `CPA certificate is already owned by an active membership` until then): its health check
  allows 4 min, the role recreates one node at a time (`throttle: 1`), and edge-lb sends clients
  to the other nodes meanwhile.
- **Accounts**: added in the panel (Upstream), once for every node. Never sign one in elsewhere
  too (a second CLIProxyAPI or another gateway) or start a node without Home on old credentials: a refresh
  rotates the token and the copy that refreshes second loses the account (upstream #7803). The
  nodes' credentials and settings from before Home are kept, unused and stale, in
  `/var/lib/cliproxyapi/imported-to-home/`.
- **Client keys**: the panel's Access keys page (a name each; scope per key: Users & Access,
  credential and model groups). Without any key every request answers 401. Every key works on
  every node. Each Hermes agent has its own (`HERMES_PROVIDER_CPA_API_KEY`); deleting one cuts that
  agent off.
- **Retries**: Home's `routing.retry` (upstream's defaults, also in `config.yaml.j2`): once every
  account answered 429 or 5xx, up to three more rounds, each after waiting (at most 30 s) for the
  first account out of its cooldown, before the client sees the error.
- **Antigravity**: Google answers some system-prompt text with a bare `429 RESOURCE_EXHAUSTED`
  that is no quota (upstream #7583, #8521, #7904): other agents' identities and rules (Claude Code,
  OMP, Hermes), even with the account's quota full; the same text in a user turn passes (#7608).
  For Gemini models, the plugin `antigravity-system-relocate` (`platform/cliproxyapi/plugins/`)
  moves the client's whole system prompt to the start of its first user turn and leaves
  Antigravity's own identity as the system instruction (OmniRoute #9701), except Hermes' (its
  prompt always holds "For help with Hermes Agent itself"); every other model and provider passes
  it untouched. The role tests and builds it on each node (`--tags cliproxyapi-plugins` alone)
  into `/var/lib/cliproxyapi/plugins/`, Home's `plugins.dir` (`~/plugins`), and Home's
  `plugins.configs` turns it on (also in `config.yaml.j2`); a rebuilt plugin restarts that node's
  CLIProxyAPI, which loads a file once. Hermes, and Claude and GPT-OSS models on Antigravity, rely
  on Home's `oauth.providers.antigravity.sensitive-patterns-replace` instead, which rewrites
  Hermes' flagged lines in the system instruction, same meaning, and drops other agents' identity
  sentences (OmniRoute #10420): twelve rules, also in `config.yaml.j2`; a failing prompt there
  needs a new rule for the line found by dropping lines from it (`logs/error-*.log` on the node).
  `tos-pause-window: 6h`: after the first `403` for a ToS violation, every Antigravity account
  pauses 6 h.
- **Claude compaction**: CLIProxyAPI's Claude Code cloak adds `context_management`, which Anthropic
  refuses beside server-side `compaction` (400; OMP's `/compact` then falls back to its local
  summary). Home's `requests.payload.filter` (also in `config.yaml.j2`) drops it from requests that
  carry `compaction.type` only; upstream's fix (#6716) was closed unmerged: drop the rule once a
  release lets compaction through itself.
- **Usage and quotas**: the panel (Usage & Requests, Upstream quotas); logs are the containers'
  (`cliproxyapi`, `cliproxyapi-home`, in VictoriaLogs).
- **Files**: the database (`home`, PostgreSQL, below); each Home node's `/var/lib/cliproxyapi-home/`
  (uid 10011, 0750): `cluster.yaml` (the database's address and password, 0400), `auths/`,
  `logs/`; each node's `/var/lib/cliproxyapi/` (uid 10010, 0700): its client certificate, `logs/`.
- **Home failover**: none to do. A lost Home node leaves the other Home on the same data; a lost
  PostgreSQL leader is replaced by its synchronous standby in 20 to 30 s (below), and Home
  reconnects (`target_session_attrs=read-write` over both database nodes). Clients get 503 for
  about a minute then (measured): the Homes restart without their database, then each CLIProxyAPI
  waits out its own reconnect backoff. A planned `patronictl switchover`: about 20 s.
- **Exposure**: on the API hosts Traefik (`dynamic/cliproxyapi.yml`) passes `/v1/` and `/v1beta/`
  except `/v1/tunnel` (a packet relay); everything else, the management API included, answers 403.
  AppSec skips prompt bodies there and the panel's bodies (`local-body-scope.yaml`); the panel is
  out of the managed WAF and of log-based bans (`02-cliproxyapi-panel-whitelist.yaml`). Cloudflare
  ends a non-streaming request that runs past 100 s (524): stream long ones.
- **Client address**: the X-Forwarded-For entry before Traefik and the tunnel connectors (sign-in
  bans), so Home's `trusted-proxies` (panel → settings) must list `172.31.246.0/28` and
  `172.31.250.2/31`. `config.yaml.j2` only seeds a new Home: change the panel by hand, before a
  node gets its second connector.
- **Upgrade**: the image tags and digests in `platform/cliproxyapi/compose.yml` and
  `platform/cliproxyapi/home/compose.yml` (Home's release names the CLIProxyAPI it supports), and
  the standalone panel's `cliproxyapi_panel_version` and `cliproxyapi_panel_sha256`, n1 first, then
  `ansible-playbook site.yml --limit <node> --tags cliproxyapi`, one node at a time (the other
  Home serves meanwhile).
  Compose stops the old container (streams get 30 s) before the new one starts.
- **Another node**: `cliproxyapi: true` in its `host_vars` and its host id in
  `cloudflare/tofu/cliproxyapi.tf`, then `--tags docker,crowdsec,edge,cliproxyapi`: Traefik joins
  `edge-cliproxyapi` (172.31.246.0/28), which recreates it; the role enrols it in Home. Then
  `edge_lb.py --operation render` (commit and push: the edge-lb workflow delivers edge-lb-cpa): the
  Worker sends it clients.

## PostgreSQL (n1, n2; etcd also on n5)

One PostgreSQL 17 cluster (`platform/postgres`, role `postgres`) holds CLIProxyAPI Home's
database (`home`) and the CrowdSec LAPI's (`crowdsec`). [Patroni](https://patroni.readthedocs.io)
4.1 runs it in container `postgres` (`platform-postgres:<postgres>-patroni<patroni>`, e.g.
`17.12-patroni4.1.5-3`, built on the node from the pinned official image and PGDG's patroni; the
tag is rendered from `platform/postgres/Dockerfile`, whose versions Renovate proposes in one PR) on
`postgres_nodes` (n1, n2), with etcd 3.6
(container `etcd`) on those and n5 (`postgres_etcd_nodes`) as the three votes.

- **Writes**: one leader takes them; `synchronous_mode` acknowledges a commit once the standby
  holds it too, so a confirmed write survives the loss of either node. While the standby is down
  the leader writes alone (Patroni drops it from `synchronous_standby_names`): peer alerts ("no
  synchronous standby") after three minutes.
- **Failover**: automatic. etcd's majority (two of three) holds the leader key (`ttl` 20 s);
  a leader that loses it demotes itself, and only the synchronous standby may take over, so a
  confirmed write is never lost. Without an etcd majority nobody is promoted; `failsafe_mode`
  keeps the leader while it still reaches the standby. `docker exec postgres patronictl list`
  shows the members; `patronictl switchover` moves the leader by hand (the LAPI follows it).
  Tested 2026-12-01 with a write every 0.5 s: the standby killed, no write failed (the longest
  commit 3.2 s); the leader cut off from the others (its `pg-mesh-*` stopped), it demoted itself
  in 14 s, n2 led after 28 s, never two leaders, 0 of 180 confirmed writes lost (its one
  unconfirmed commit was rewound away); the leader killed, the standby led after 20 s, 0 of 167 lost.
- **Network**: nodes reach each other over SSH only. Each node has its own loopback address
  `127.0.45.<n>` (`postgres_mesh`; the rest of 127/8 is local, Docker's bridges cannot reach it)
  and `pg-mesh-<id>.service` forwards the other nodes' addresses (5432, 8008 on database nodes,
  2379/2380 everywhere) to them (user `pg-mesh`, a key that may forward those ports only).
  Clients name both database nodes with `target_session_attrs=read-write` and land on the leader.
- **Credentials**: `/etc/platform/postgres/patroni.env` (root 0600, made once on n1 and copied):
  the superuser, replication and REST API passwords and each app's.
- **Backups**: `postgres-backup.timer` (hourly) on the leader dumps each database once a UTC day
  (`pg_dump -Fc`) to `/var/lib/platform-postgres-backups/<db>-<day>.dump` and to OCI Object
  Storage (`postgres-<db>-<day>.dump`), 14 days each; peer alerts after 26 h without one.
  Restore one into an existing database, on the leader: `docker exec -i postgres pg_restore -d
  <db> --clean --if-exists < <file>` (the container's own socket, as `postgres`). Both databases'
  dumps, restored into a throwaway container, gave the live row counts (tested 2026-12-01).
- **Data**: `/var/lib/platform-postgres` (the data directory, checksums on) and
  `/var/lib/platform-etcd`. A rebuilt node rejoins as standby by itself (Patroni clones the
  leader with `pg_basebackup`, `pg_rewind` for an old leader).

## Publish content (mc-hub `import`)

From the operator's machine, with ssh aliases named like the host ids (`n1-oci-sin1-arm-4c24g`):

```sh
platform/mchub-import.sh path/to/bundle   # content.json + the files it names
```

It imports once, on the node that is both the lease writer and a running primary (refusing
while nodes disagree, mid-failover), then waits until every reachable replica's Litestream copy
has it. Nothing else is copied by hand: the files go to R2 during the import and the other nodes
read them from there. A replica refuses `import` by itself (read-only database). Pages show the
change within about 5 minutes (each node's page cache).

## Failover (the writer is down)

Reads keep working without action (the Worker retries the other nodes), readers' counters are
queued at the edge, comments and other writes get 503 `WRITER_UNAVAILABLE` for a few minutes.
The edge hands the lease to another node by itself once the health checks' voters (Routing) have
held a check of the writer down for 5 minutes with most voters, two at least, still seeing it fail
(from one location only it never moves; 5 minutes is past the lease's 3, so a writer that stopped
renewing takes the next path first). With only one voter (the cron while no vantage reports, or
`VANTAGES = []` in `cloudflare/edge-lb/index.mjs`), the checks never move a writer that still
renews the lease: its 🔴 says so, and a person decides. The edge also moves it once it stopped renewing the lease for 3 minutes (it
fenced itself after 150 s, so it no longer writes). It picks the healthy replica that renewed within 3 minutes, whose
follower last confirmed it current at most 2 minutes before the writer's last good check, and
that is at most 5 Litestream transactions behind the position the writer last reported (each
renewal carries the node's position); among those, the one with the most data, then the highest
weight. When none qualifies, nothing changes and one Telegram says so; a person then decides.
That node's next `peer/` run promotes it as below. By hand, on a replica:

```sh
sudo /opt/platform/peer/role.sh promote          # refused while the writer still renews
sudo /opt/platform/peer/role.sh promote --force  # the writer is up but must stop writing
```

The lease names this node; every colo sends writes here within 30 s, and the node keeps following
the old primary for 35 s first, so writes a still-running old writer accepted in that window are
kept (writes here return 503 `READ_ONLY` meanwhile). The old writer refuses writes from its next
`peer/` run (a minute at most), or 150 s after its last renewal when it cannot reach the
lease. The node then starts Litestream as primary with a new lineage from its copy (writes the
old primary had not replicated, normally about a second, are lost), writes `role` and a fresh
`writer-lease` into the mc-hub-api volume and restarts mc-hub-api, which then opens the database
writable. The mirror replaces the R2 copy with the new lineage within the hour. The old primary,
once it renews again, sees it lost the lease: `platform-role.service` stops its Litestream,
mirror and mc-hub-api, moves its database to `fenced-<time>/` in the volume (what it never
replicated stays there), follows the new primary and starts mc-hub-api read-only. If that
restore does not finish within 5 minutes, mc-hub-api stays stopped and the next `peer/` run tries
again (`/var/lib/platform-peer/stopped-apps` lists what to start). Switches never overlap
(`/run/platform-role.lock`). Promote it back the same way.

With write quorum enabled, the recorded floor (epoch and transaction ID of the last acknowledged
write) replaces the lag tolerance above. Even a forced promotion must cover that floor. During
promotion `/var/lib/platform-peer/promoting` records the lease epoch: the timer resumes a failed
Litestream start or API restart without discarding that database or its new replication files.
Do not delete the marker to force a different epoch. Run `bash platform/peer/role.test.sh` from
the repository root to exercise recovery and credential permissions without accessing any node.

Turning write quorum on, in the order `role.sh`'s guards require: `role.sh prepare-quorum` on the
writer (only while the lease has no floor yet; it moves its lineage under the lease epoch and
publishes `writer-epoch`), then `role.sh enable-quorum` on every replica (each needs the writer's
published epoch and answers `/api/_replication` from then on), then `role.sh enable-quorum` on the
writer last (it restarts mc-hub-api, which then waits for a replica's confirmation on every write;
enabled earlier, writes would get 503 until a replica holds the key). A node that joins later gets
it from the peer role (Add a node, step 4).

While the lease itself cannot be reached (the Worker down, every renewal failing), no node may
write: the writer fences itself after 150 s and nobody can take over until renewals work.

Inspect `lapi` in `/var/lib/platform-peer` on the database nodes: the PostgreSQL leader
(`docker exec postgres patronictl list`) says `here` and runs `crowdsec-telegram-controller`,
the other says `agent`; every node's `cscli lapi status` must authenticate. Check both add and
delete with a short TEST-NET decision, not a real visitor. Never start a second controller.

The deploy engine still follows the registry. Before a mc-hub-api candidate starts on the registered
writer, the engine checks that node's recent lease, `role` and epoch, then the active image writes a
`/data/backups/pre-release-<request_id>.db` snapshot (same local retention as daily backups).
Replica deploys check the local role and follower epoch too. If the writer changed, stop the deployment
until `host` and `replica_hosts` are updated in the balanced apps' registries (render, release,
edge-lb apply). Image rollback does not roll back the database. A single-host replica deploy is
not a substitute for a writer-first migration.

## Under attack

What a flood meets, before any of it reaches a node, and the two steps a person can add:

1. Always on: `edge_cache` (a key random query parameters cannot change) and R2 answer most
   reads without a node; `mc-hub-api-flood` blocks an address past 300 requests in 10 s; then
   Traefik's per-visitor limits and CrowdSec (its bans reach `$edge_bans` at the edge). Each app
   sheds past `MAX_ACTIVE_REQUESTS` in flight (32 each: at the containers' CPU limits, 1 CPU for
   mc-hub-api and 0.5 for mc-hub, it keeps p99 at 0.2–0.73 s, under the edge's 1 s header wait) and the
   edge moves those reads to another node; a busy node loses weight (Telegram).
2. Many addresses, each under the limit (Telegram busy alerts, the "HTTP DDoS attack" email,
   Security → Events): lower `requests_per_period` of `mc-hub-api-flood` in the dashboard
   (Security → WAF → Rate limiting rules) for an immediate effect, then in
   `cloudflare/tofu/rulesets.tf`.
3. Still too much: turn on the custom rule `attack-mode` (Security → WAF → Custom rules), a
   managed challenge on the site's pages for everyone but verified bots, the nodes and our own
   Workers; assets, images and `/api/` stay open (a page's calls carry the clearance its
   challenge gave). Set `enabled = true` in `rulesets.tf` too, so the next apply keeps it, and
   back to `false` when it is over.

Not "I'm Under Attack" or Bot Fight Mode: neither spares the nodes' lease renewals and deploy
probes (Bot Fight Mode cannot be skipped at all), which `attack-mode` does.

## Restore from R2 (every node lost)

The mirror is a plain Litestream S3 replica. With the R2 token (IP-filtered to the nodes: add a
new node's IP first), a config `{dbs: [{path: /out/mc-hub.db, replica: {type: s3, bucket:
mc-hub-db, path: litestream/mc-hub-api, endpoint: https://<account>.r2.cloudflarestorage.com,
region: auto}}]}` and `litestream restore -config … /out/mc-hub.db` rebuild the database as of
the last hourly mirror; `r2:mc-hub-db/backups` holds `/data/backups` (the pre-release
`VACUUM INTO` snapshots), each locked for 30 days (R2 bucket lock, `cloudflare/tofu/r2.tf`): no
token can delete or overwrite one before that.

Without Cloudflare: the confirmed writer also uploads each daily copy to the OCI bucket
`mc-hub-db-backup` (n1's tenancy; Object Storage console → the bucket → Objects → Download).
Setup, once, before the next platform run: a Standard bucket with Object Versioning on; a
pre-authenticated request for the bucket, "Permit object writes" only (no listing), expiring
years out; its URL (ending in `/o/`) in `/etc/platform/oci-backup-url` on the secrets source,
root 0600, which the run copies to every node. About 30 requests a month (50,000 free).
