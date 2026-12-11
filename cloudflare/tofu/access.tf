resource "cloudflare_zero_trust_access_application" "fleet_monitor" {
  account_id                 = var.account_id
  name                       = "Fleet Monitor (Grafana)"
  domain                     = "monitor.thedemontuan.dev"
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
      uri  = "monitor.thedemontuan.dev"
    }
  ]

  policies = [
    {
      id         = "b5daf662-7ad5-4374-a242-2134bc101c43"
      precedence = 1
    },
    {
      id         = "7a952631-4ddf-488f-9373-6ceb1e4572ee"
      precedence = 2
    }
  ]
}

import {
  to = cloudflare_zero_trust_access_application.fleet_monitor
  id = "accounts/${var.account_id}/37e8df06-3538-4d0f-920d-5d616d117994"
}

resource "cloudflare_zero_trust_access_application" "fleet_metrics" {
  account_id                 = var.account_id
  name                       = "Fleet Metrics Ingest"
  domain                     = "metrics.thedemontuan.dev"
  type                       = "self_hosted"
  app_launcher_visible       = false
  session_duration           = "24h"
  enable_binding_cookie      = false
  http_only_cookie_attribute = true
  options_preflight_bypass   = false
  auto_redirect_to_identity  = false

  destinations = [
    {
      type = "public"
      uri  = "metrics.thedemontuan.dev"
    }
  ]

  policies = [
    {
      id         = "4b6f0797-4f1f-4dae-8a6a-89355be04aab"
      precedence = 1
    }
  ]
}

import {
  to = cloudflare_zero_trust_access_application.fleet_metrics
  id = "accounts/${var.account_id}/9bb7d00c-287d-4067-a8f8-0e7a4cce5caa"
}

# Read-only metric and log queries (Traefik routes only GET queries under /read) for the
# hermes-n3-fleet-read service token; the more specific path wins over fleet_metrics.
resource "cloudflare_zero_trust_access_application" "fleet_read" {
  account_id                 = var.account_id
  name                       = "Fleet Read (hermes-n3)"
  domain                     = "metrics.thedemontuan.dev/read"
  type                       = "self_hosted"
  app_launcher_visible       = false
  session_duration           = "24h"
  enable_binding_cookie      = false
  http_only_cookie_attribute = true
  options_preflight_bypass   = false
  auto_redirect_to_identity  = false

  destinations = [
    {
      type = "public"
      uri  = "metrics.thedemontuan.dev/read"
    }
  ]

  policies = [
    {
      id         = "9b7279fc-b39c-4e75-bd84-9ec635f950c5"
      precedence = 1
    }
  ]
}

import {
  to = cloudflare_zero_trust_access_application.fleet_read
  id = "accounts/${var.account_id}/b931cb4f-ac80-429a-ba9c-a0d2c29829d4"
}

# The agents' Webapps (platform/hermes, host_vars web: coding and daily, video): the owner's email
# one-time PIN, then Hermes' own sign-in. Reusable policy "Hermes Web: owner email".
resource "cloudflare_zero_trust_access_application" "hermes_web" {
  account_id                 = var.account_id
  name                       = "Hermes Web"
  domain                     = "hermes.thedemontuan.dev"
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
      uri  = "hermes.thedemontuan.dev"
    },
    {
      type = "public"
      uri  = "hermes-video.thedemontuan.dev"
    }
  ]

  policies = [
    {
      id         = "edab5aff-3811-454f-a171-6d1f7c35ce88"
      precedence = 1
    }
  ]
}

import {
  to = cloudflare_zero_trust_access_application.hermes_web
  id = "accounts/${var.account_id}/854666eb-77a8-470b-a261-336917e8ff28"
}

resource "cloudflare_zero_trust_access_application" "mc_hub_admin" {
  account_id                 = var.account_id
  name                       = "MC Hub Admin"
  domain                     = "tuannguyenviet.site/admin"
  type                       = "self_hosted"
  app_launcher_visible       = false
  allowed_idps               = ["dc16ea82-1aa4-438a-8778-964be748df75"]
  session_duration           = "730h" # one month, Access's maximum; matches mc-hub-api's 30-day SessionTTL
  enable_binding_cookie      = false
  http_only_cookie_attribute = true
  same_site_cookie_attribute = "lax"
  options_preflight_bypass   = false
  auto_redirect_to_identity  = true

  destinations = [
    { type = "public", uri = "tuannguyenviet.site/admin" },
    { type = "public", uri = "tuannguyenviet.site/api/admin" },
    { type = "public", uri = "tuannguyenviet.site/api/auth" },
    { type = "public", uri = "thedemontuan.dev/admin" },
    { type = "public", uri = "thedemontuan.dev/api/admin" },
    { type = "public", uri = "thedemontuan.dev/api/auth" },
  ]

  policies = [
    {
      id         = "ecd28264-68f7-463d-adf8-dff959d6ff88"
      precedence = 1
    }
  ]
}

import {
  to = cloudflare_zero_trust_access_application.mc_hub_admin
  id = "accounts/${var.account_id}/72e0b3e1-e9ff-433c-a4b3-a827ca5470b2"
}

# The live map's full view (cloudflare/edge-lb/live.mjs): addresses, hosts and user agents. The
# Worker checks this app's JWT as well; its AUD is LIVE in cloudflare/edge_lb.py (`tofu output
# live_full_aud`). The public map at / stays open. Reusable policy "Hermes Web: owner email".
resource "cloudflare_zero_trust_access_application" "live_full" {
  account_id                 = var.account_id
  name                       = "Live Map (full)"
  domain                     = "live.thedemontuan.dev/full"
  type                       = "self_hosted"
  app_launcher_visible       = true
  allowed_idps               = ["dc16ea82-1aa4-438a-8778-964be748df75"]
  session_duration           = "24h"
  enable_binding_cookie      = false
  http_only_cookie_attribute = true
  same_site_cookie_attribute = "lax"
  options_preflight_bypass   = false
  auto_redirect_to_identity  = true

  destinations = [
    { type = "public", uri = "live.thedemontuan.dev/full" },
  ]

  policies = [
    {
      id         = "edab5aff-3811-454f-a171-6d1f7c35ce88"
      precedence = 1
    }
  ]
}

resource "cloudflare_zero_trust_access_application" "bank_event_gateway" {
  account_id                 = var.account_id
  name                       = "Bank Event Gateway Dashboard"
  domain                     = "bank.tuannguyenviet.site"
  type                       = "self_hosted"
  app_launcher_visible       = true
  session_duration           = "24h"
  enable_binding_cookie      = false
  http_only_cookie_attribute = true
  options_preflight_bypass   = false
  auto_redirect_to_identity  = false

  destinations = [
    {
      type = "public"
      uri  = "bank.tuannguyenviet.site"
    }
  ]

  policies = [
    {
      id         = "517925ec-68c9-40b8-af71-778e815734a1"
      precedence = 1
    }
  ]
}

import {
  to = cloudflare_zero_trust_access_application.bank_event_gateway
  id = "accounts/${var.account_id}/ea767285-4995-4562-a9ca-2382ad77ef10"
}

# CodeShare's staging site (apps/codeshare-web): the owner only until its own domain is live.
# Reusable policy "Hermes Web: owner email". The deploy probe's /healthz path is its own app with a
# bypass policy (a path app takes precedence over its host's), so the engine reaches it unsigned.
resource "cloudflare_zero_trust_access_application" "codeshare_staging" {
  account_id                 = var.account_id
  name                       = "CodeShare (staging)"
  domain                     = "code.tuannguyenviet.site"
  type                       = "self_hosted"
  app_launcher_visible       = true
  allowed_idps               = ["dc16ea82-1aa4-438a-8778-964be748df75"]
  session_duration           = "24h"
  enable_binding_cookie      = false
  http_only_cookie_attribute = true
  same_site_cookie_attribute = "lax"
  options_preflight_bypass   = false
  auto_redirect_to_identity  = true

  destinations = [
    { type = "public", uri = "code.tuannguyenviet.site" },
  ]

  policies = [
    {
      id         = "edab5aff-3811-454f-a171-6d1f7c35ce88"
      precedence = 1
    }
  ]
}

resource "cloudflare_zero_trust_access_policy" "codeshare_health_bypass" {
  account_id = var.account_id
  name       = "CodeShare: health probe bypass"
  decision   = "bypass"
  include    = [{ everyone = {} }]
}

resource "cloudflare_zero_trust_access_application" "codeshare_health" {
  account_id                 = var.account_id
  name                       = "CodeShare health"
  domain                     = "code.tuannguyenviet.site/healthz"
  type                       = "self_hosted"
  app_launcher_visible       = false
  session_duration           = "24h"
  enable_binding_cookie      = false
  http_only_cookie_attribute = true
  options_preflight_bypass   = false
  auto_redirect_to_identity  = false

  destinations = [
    { type = "public", uri = "code.tuannguyenviet.site/healthz" },
  ]

  policies = [
    {
      id         = cloudflare_zero_trust_access_policy.codeshare_health_bypass.id
      precedence = 1
    }
  ]
}
