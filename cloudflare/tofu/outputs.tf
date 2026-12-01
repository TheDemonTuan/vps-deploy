output "tunnel_ids" {
  description = "Zero Trust tunnel IDs per edge host"
  value = {
    for k, v in cloudflare_zero_trust_tunnel_cloudflared.edge :
    k => v.id
  }
}

output "live_full_aud" {
  description = "AUD of the live map's Access app (cloudflare/edge_lb.py LIVE)"
  value       = cloudflare_zero_trust_access_application.live_full.aud
}
