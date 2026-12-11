#!/usr/bin/env bash
# codeshare-api's Traefik routes. Arguments: slot generation dashboard alias api.
set -euo pipefail
[[ $# == 5 ]] || exit 2
slot="$1"; generation="$2"; dashboard="$3"; alias="$4"; api="$5"
[[ $slot == blue || $slot == green ]] || exit 2
[[ $generation =~ ^[0-9a-f]{32}$ ]] || exit 2
name='^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$'
[[ -z $dashboard && -z $alias && $api =~ $name ]] || exit 2
cat <<EOF
# Managed by vps-deploy; codeshare-api-owned routes only.
# The API host keeps only /healthz (deploy probes); everything else on it is denied. codeshare-web's
# SSR calls /codeshare/v1/... on this node's plain-HTTP "internal" entrypoint (internal-only: loopback
# and the app networks in platform/edge/dynamic/internal.yml) with its internal key.
http:
  middlewares:
    codeshare-api-route-generation:
      headers:
        customResponseHeaders:
          X-Codeshare-Api-Route-Generation: "$generation"
    codeshare-api-internal-prefix:
      stripPrefix:
        prefixes: ["/codeshare"]
  routers:
    codeshare-api-router:
      rule: "Host(\`$api\`) && Path(\`/healthz\`)"
      entryPoints: [web]
      priority: 500
      middlewares: [codeshare-api-route-generation, tunnel-only]
      service: codeshare-api-service
    codeshare-api-fallback:
      rule: "Host(\`$api\`)"
      entryPoints: [web]
      priority: 400
      middlewares: [deny-internal]
      service: codeshare-api-service
    codeshare-api-internal:
      rule: "PathPrefix(\`/codeshare/\`)"
      entryPoints: [internal]
      priority: 500
      middlewares: [internal-only, codeshare-api-internal-prefix]
      service: codeshare-api-service
  services:
    codeshare-api-service:
      loadBalancer:
        passHostHeader: true
        servers:
          - url: "http://codeshare-api-$slot:8080"
        healthCheck:
          path: "/healthz"
          interval: "5s"
          timeout: "2s"
EOF
