locals {
  default_origin_request = {
    ca_pool       = "/etc/cloudflare-origin-ca/origin-ca.pem"
    no_tls_verify = false
  }

  tunnel_ingress = {
    "n1-oci-sin1-arm-4c24g" = [
      { hostname = "tuannguyenviet.site", origin_server_name = "tuannguyenviet.site" },
      { hostname = "bank.tuannguyenviet.site", origin_server_name = "bank.tuannguyenviet.site", match_sn_ito_host = false },
      { hostname = "transactions.tuannguyenviet.site", origin_server_name = "transactions.tuannguyenviet.site", match_sn_ito_host = false },
      { hostname = "bark.tuannguyenviet.site", origin_server_name = "bark.tuannguyenviet.site", match_sn_ito_host = false },
      { hostname = "minecraft.tuannguyenviet.site", origin_server_name = "minecraft.tuannguyenviet.site" },
      { hostname = "minecraft-api.tuannguyenviet.site", origin_server_name = "minecraft-api.tuannguyenviet.site" },
      { hostname = "thedemontuan.dev", origin_server_name = "thedemontuan.dev" },
      { hostname = "api.thedemontuan.dev", origin_server_name = "api.thedemontuan.dev" },
    ],
    # The monitoring hub (ansible host_vars monitor_hub): Grafana and the metrics/logs ingest.
    "n2-oci-sin2-arm-4c24g" = [
      { hostname = "thedemontuan.dev", origin_server_name = "thedemontuan.dev" },
      { hostname = "api.thedemontuan.dev", origin_server_name = "api.thedemontuan.dev" },
      { hostname = "monitor.thedemontuan.dev", origin_server_name = "monitor.thedemontuan.dev" },
      { hostname = "metrics.thedemontuan.dev", origin_server_name = "metrics.thedemontuan.dev" },
    ],
    # The agents' Webapps (platform/hermes, host_vars web), behind Access app "Hermes Web", and the
    # Orca workspaces (platform/orca), behind "Orca Web".
    "n6-hdz-bom-x86-12c24g" = [
      { hostname = "thedemontuan.dev", origin_server_name = "thedemontuan.dev" },
      { hostname = "api.thedemontuan.dev", origin_server_name = "api.thedemontuan.dev" },
      { hostname = "hermes.thedemontuan.dev", origin_server_name = "hermes.thedemontuan.dev" },
      { hostname = "orca-coding.thedemontuan.dev", origin_server_name = "orca-coding.thedemontuan.dev" },
      { hostname = "orca-minecraft.thedemontuan.dev", origin_server_name = "orca-minecraft.thedemontuan.dev" },
    ],
    "n7-nxs-nl-x86-6c16g" = [
      { hostname = "thedemontuan.dev", origin_server_name = "thedemontuan.dev" },
      { hostname = "api.thedemontuan.dev", origin_server_name = "api.thedemontuan.dev" },
      { hostname = "hermes-video.thedemontuan.dev", origin_server_name = "hermes-video.thedemontuan.dev" },
    ],
  }

  default_tunnel_ingress = [
    { hostname = "thedemontuan.dev", origin_server_name = "thedemontuan.dev" },
    { hostname = "api.thedemontuan.dev", origin_server_name = "api.thedemontuan.dev" },
  ]
}

resource "cloudflare_zero_trust_tunnel_cloudflared" "edge" {
  for_each   = local.edge_hosts
  account_id = var.account_id
  name       = "shared-edge-${each.value.edge.id}"
  config_src = "cloudflare"
}

import {
  for_each = {
    for k, v in local.edge_hosts :
    k => v.edge.tunnel
    if try(v.edge.tunnel, null) != null && try(v.edge.tunnel, "") != ""
  }
  to = cloudflare_zero_trust_tunnel_cloudflared.edge[each.key]
  id = "${var.account_id}/${each.value}"
}

resource "cloudflare_zero_trust_tunnel_cloudflared_config" "edge" {
  for_each   = local.edge_hosts
  account_id = var.account_id
  tunnel_id  = try(each.value.edge.tunnel, cloudflare_zero_trust_tunnel_cloudflared.edge[each.key].id)

  config = {
    ingress = concat(
      [
        for item in concat(lookup(local.tunnel_ingress, each.key, local.default_tunnel_ingress), lookup(local.cliproxyapi_ingress, each.key, [])) : {
          hostname = item.hostname
          service  = "https://172.31.250.4:8080"
          origin_request = {
            ca_pool            = local.default_origin_request.ca_pool
            no_tls_verify      = local.default_origin_request.no_tls_verify
            origin_server_name = item.origin_server_name
            match_sn_ito_host  = lookup(item, "match_sn_ito_host", null)
          }
        }
      ],
      [
        {
          service = "http_status:404"
        }
      ]
    )
  }
}

import {
  for_each = {
    for k, v in local.edge_hosts :
    k => v.edge.tunnel
    if try(v.edge.tunnel, null) != null && try(v.edge.tunnel, "") != ""
  }
  to = cloudflare_zero_trust_tunnel_cloudflared_config.edge[each.key]
  id = "${var.account_id}/${each.value}"
}
