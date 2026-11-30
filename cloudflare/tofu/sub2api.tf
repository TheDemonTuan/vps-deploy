# Sub2API (platform/sub2api) on the nodes whose ansible host_vars set `sub2api: true` (keep both
# lists equal). On each node's own tunnel: sub2api-<id> (the panel, behind its Access app) and
# sub2api-<id>-api (the client API; that node's Traefik refuses the panel's /api/ there).
locals {
  sub2api_ids = {
    for k in ["n1-oci-sin1-arm-4c24g"] : k => local.edge_hosts[k].edge.id
  }
  sub2api_ingress = {
    for k, id in local.sub2api_ids : k => [
      { hostname = "sub2api-${id}.thedemontuan.dev", origin_server_name = "sub2api-${id}.thedemontuan.dev" },
      { hostname = "sub2api-${id}-api.thedemontuan.dev", origin_server_name = "sub2api-${id}-api.thedemontuan.dev" },
    ]
  }
  sub2api_panels = [for id in values(local.sub2api_ids) : "sub2api-${id}.thedemontuan.dev"]
  sub2api_records = merge([
    for k, id in local.sub2api_ids : {
      "sub2api-${id}"     = { node = k, name = "sub2api-${id}.thedemontuan.dev" }
      "sub2api-${id}-api" = { node = k, name = "sub2api-${id}-api.thedemontuan.dev" }
    }
  ]...)
}

# The owner's email one-time PIN (reusable policy "Hermes Web: owner email"), then Sub2API's own
# admin sign-in.
resource "cloudflare_zero_trust_access_application" "sub2api" {
  for_each                   = local.sub2api_ids
  account_id                 = var.account_id
  name                       = "Sub2API ${each.value}"
  domain                     = "sub2api-${each.value}.thedemontuan.dev"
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
      uri  = "sub2api-${each.value}.thedemontuan.dev"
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
resource "cloudflare_dns_record" "sub2api" {
  for_each = local.sub2api_records

  zone_id    = var.zones["thedemontuan.dev"]
  name       = each.value.name
  type       = "CNAME"
  content    = "${try(local.edge_hosts[each.value.node].edge.tunnel, cloudflare_zero_trust_tunnel_cloudflared.edge[each.value.node].id)}.cfargotunnel.com"
  proxied    = true
  ttl        = 1
  comment    = "Sub2API (platform/sub2api)"
  depends_on = [cloudflare_zero_trust_access_application.sub2api]
}
