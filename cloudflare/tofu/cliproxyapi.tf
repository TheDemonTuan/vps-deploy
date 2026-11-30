# CLIProxyAPI (platform/cliproxyapi) on the nodes whose ansible host_vars set `cliproxyapi: true`
# (keep both lists equal). On each node's own tunnel: cpa-<id> (the panel, behind its Access app)
# and cpa-<id>-api (the client API; that node's Traefik passes only /v1/ and /v1beta/).
locals {
  cliproxyapi_ids = {
    for k in ["n1-oci-sin1-arm-4c24g", "n2-oci-sin2-arm-4c24g", "n3-vhs-buf-x86-4c16g", "n4-rdd-nj-x86-8c16g"] : k => local.edge_hosts[k].edge.id
  }
  cliproxyapi_ingress = {
    for k, id in local.cliproxyapi_ids : k => [
      { hostname = "cpa-${id}.thedemontuan.dev", origin_server_name = "cpa-${id}.thedemontuan.dev" },
      { hostname = "cpa-${id}-api.thedemontuan.dev", origin_server_name = "cpa-${id}-api.thedemontuan.dev" },
    ]
  }
  cliproxyapi_panels = [for id in values(local.cliproxyapi_ids) : "cpa-${id}.thedemontuan.dev"]
  cliproxyapi_records = merge([
    for k, id in local.cliproxyapi_ids : {
      "cpa-${id}"     = { node = k, name = "cpa-${id}.thedemontuan.dev" }
      "cpa-${id}-api" = { node = k, name = "cpa-${id}-api.thedemontuan.dev" }
    }
  ]...)
}

# The owner's email one-time PIN (reusable policy "Hermes Web: owner email"), then the panel's
# management key.
resource "cloudflare_zero_trust_access_application" "cliproxyapi" {
  for_each                   = local.cliproxyapi_ids
  account_id                 = var.account_id
  name                       = "CLIProxyAPI ${each.value}"
  domain                     = "cpa-${each.value}.thedemontuan.dev"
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
      uri  = "cpa-${each.value}.thedemontuan.dev"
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
