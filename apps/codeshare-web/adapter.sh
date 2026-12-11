#!/usr/bin/env bash
# codeshare-web's Traefik route. Arguments: slot generation dashboard alias api.
set -euo pipefail
[[ $# == 5 ]] || exit 2
slot="$1"; generation="$2"; dashboard="$3"; alias="$4"; api="$5"
[[ $slot == blue || $slot == green ]] || exit 2
[[ $generation =~ ^[0-9a-f]{32}$ ]] || exit 2
name='^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$'
[[ -z $dashboard && -z $alias && $api =~ $name ]] || exit 2
cat <<EOF
# Managed by vps-deploy; codeshare-web-owned route only.
# Every page is rendered from codeshare-api, so per-visitor limits (keyed on CF-Connecting-IP, which
# only cloudflared can set: tunnel-only) bound cache misses and scrapers. The app sets its own
# security headers and refuses cross-site writes; the API keeps its per-action limits.
http:
  middlewares:
    codeshare-web-route-generation:
      headers:
        customResponseHeaders:
          X-Codeshare-Web-Route-Generation: "$generation"
    codeshare-web-rate-limit:
      rateLimit:
        average: 20
        period: 1s
        burst: 60
        sourceCriterion:
          requestHeaderName: CF-Connecting-IP
    codeshare-web-inflight:
      inFlightReq:
        amount: 16
        sourceCriterion:
          requestHeaderName: CF-Connecting-IP
  routers:
    codeshare-web-deny-internal:
      rule: "Host(\`$api\`) && PathPrefix(\`/internal\`)"
      entryPoints: [web]
      priority: 1000
      middlewares: [deny-internal]
      service: codeshare-web-service
    codeshare-web-router:
      rule: "Host(\`$api\`)"
      entryPoints: [web]
      priority: 100
      middlewares: [codeshare-web-route-generation, tunnel-only, codeshare-web-rate-limit, codeshare-web-inflight]
      service: codeshare-web-service
  services:
    codeshare-web-service:
      loadBalancer:
        passHostHeader: true
        servers:
          - url: "http://codeshare-web-$slot:8080"
        healthCheck:
          path: "/healthz"
          interval: "5s"
          timeout: "2s"
EOF
