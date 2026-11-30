# CLIProxyAPI (platform/cliproxyapi) on the nodes whose ansible host_vars set `cliproxyapi: true`
# (keep both lists equal). Two hosts on every one of those nodes' tunnels: cpa (the panel, behind
# its Access app) and cpa-api (the client API; Traefik passes only /v1/ and /v1beta/). The Worker
# edge-lb (cloudflare/edge_lb.py) keeps each client on one node and moves it while that node fails;
# their DNS records (n1's tunnel) serve only if the Worker cannot run. cpa-<id> and cpa-<id>-api,
# each node's own, stay until every client uses the shared hosts.
locals {
  cliproxyapi_ids = {
    for k in ["n1-oci-sin1-arm-4c24g", "n2-oci-sin2-arm-4c24g", "n3-vhs-buf-x86-4c16g", "n4-rdd-nj-x86-8c16g"] : k => local.edge_hosts[k].edge.id
  }
  cliproxyapi_ingress = {
    for k, id in local.cliproxyapi_ids : k => [
      { hostname = "cpa.thedemontuan.dev", origin_server_name = "cpa.thedemontuan.dev" },
      { hostname = "cpa-api.thedemontuan.dev", origin_server_name = "cpa-api.thedemontuan.dev" },
      { hostname = "cpa-${id}.thedemontuan.dev", origin_server_name = "cpa-${id}.thedemontuan.dev" },
      { hostname = "cpa-${id}-api.thedemontuan.dev", origin_server_name = "cpa-${id}-api.thedemontuan.dev" },
    ]
  }
  cliproxyapi_apps = merge(
    { shared = { name = "CLIProxyAPI", domain = "cpa.thedemontuan.dev" } },
    { for k, id in local.cliproxyapi_ids : k => { name = "CLIProxyAPI ${id}", domain = "cpa-${id}.thedemontuan.dev" } },
  )
  cliproxyapi_panels = [for app in values(local.cliproxyapi_apps) : app.domain]
  cliproxyapi_records = merge(
    {
      "cpa"     = { node = keys(local.cliproxyapi_ids)[0], name = "cpa.thedemontuan.dev" }
      "cpa-api" = { node = keys(local.cliproxyapi_ids)[0], name = "cpa-api.thedemontuan.dev" }
    },
    merge([
      for k, id in local.cliproxyapi_ids : {
        "cpa-${id}"     = { node = k, name = "cpa-${id}.thedemontuan.dev" }
        "cpa-${id}-api" = { node = k, name = "cpa-${id}-api.thedemontuan.dev" }
      }
    ]...),
  )
}

# The owner's email one-time PIN (reusable policy "Hermes Web: owner email"), then the panel's
# management key.
resource "cloudflare_zero_trust_access_application" "cliproxyapi" {
  for_each                   = local.cliproxyapi_apps
  account_id                 = var.account_id
  name                       = each.value.name
  domain                     = each.value.domain
  type                       = "self_hosted"
  app_launcher_visible       = true
  allowed_idps               = ["dc16ea82-1aa4-438a-8778-964be748df75"]
  session_duration           = "24h"
  enable_binding_cookie      = false
  http_only_cookie_attribute = true
  options_preflight_bypass   = false
  auto_redirect_to_identity  = false

  destinations = [
    {
      type = "public"
      uri  = each.value.domain
    }
  ]

  policies = [
    {
      id         = "edab5aff-3811-454f-a171-6d1f7c35ce88"
      precedence = 1
    }
  ]
}

# Made after the Access apps: a panel host never resolves unguarded.
resource "cloudflare_dns_record" "cliproxyapi" {
  for_each = local.cliproxyapi_records

  zone_id    = var.zones["thedemontuan.dev"]
  name       = each.value.name
  type       = "CNAME"
  content    = "${try(local.edge_hosts[each.value.node].edge.tunnel, cloudflare_zero_trust_tunnel_cloudflared.edge[each.value.node].id)}.cfargotunnel.com"
  proxied    = true
  ttl        = 1
  comment    = "CLIProxyAPI (platform/cliproxyapi)"
  depends_on = [cloudflare_zero_trust_access_application.cliproxyapi]
}
