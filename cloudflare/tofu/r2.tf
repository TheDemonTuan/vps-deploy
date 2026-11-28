locals {
  # hermes-backups: the Hermes agents' nightly backups (platform/hermes/hermes-backup.sh.j2);
  # hermes-render: files of renders sent to Modal (platform/hermes/render). Both made in the dashboard.
  r2_buckets = ["mc-hub-db", "mc-hub-media", "hermes-backups", "hermes-render"]
}

resource "cloudflare_r2_bucket" "buckets" {
  for_each   = toset(local.r2_buckets)
  account_id = var.account_id
  name       = each.value

  lifecycle {
    prevent_destroy = true
  }
}

import {
  for_each = toset(local.r2_buckets)
  to       = cloudflare_r2_bucket.buckets[each.value]
  id       = "${var.account_id}/${each.value}/default"
}

# The daily database copies (platform/peer, rclone copy to backups/) cannot be deleted or
# overwritten for 30 days, even with a leaked R2 token. Only backups/: the Litestream mirror under
# litestream/ is an rclone sync that deletes what the replica dropped.
resource "cloudflare_r2_bucket_lock" "mc_hub_db_backups" {
  account_id  = var.account_id
  bucket_name = cloudflare_r2_bucket.buckets["mc-hub-db"].name
  rules = [
    {
      id        = "backups-30-days"
      enabled   = true
      prefix    = "backups/"
      condition = { type = "Age", max_age_seconds = 30 * 24 * 3600 }
    }
  ]
}

# A backup cannot be deleted or overwritten for 30 days, even with the node's leaked token; R2
# deletes it after 35 (the script keeps only the newest two on n3).
resource "cloudflare_r2_bucket_lock" "hermes_backups" {
  account_id  = var.account_id
  bucket_name = cloudflare_r2_bucket.buckets["hermes-backups"].name
  rules = [
    {
      id        = "backups-30-days"
      enabled   = true
      prefix    = ""
      condition = { type = "Age", max_age_seconds = 30 * 24 * 3600 }
    }
  ]
}

resource "cloudflare_r2_bucket_lifecycle" "hermes" {
  for_each = {
    "hermes-backups" = 35 * 24 * 3600
    # render.py deletes a job's files when it finishes; this catches the interrupted ones.
    "hermes-render" = 24 * 3600
  }
  account_id  = var.account_id
  bucket_name = cloudflare_r2_bucket.buckets[each.key].name
  rules = [
    {
      id                                 = "expire"
      enabled                            = true
      conditions                         = { prefix = "" }
      delete_objects_transition          = { condition = { type = "Age", max_age = each.value } }
      abort_multipart_uploads_transition = { condition = { type = "Age", max_age = 24 * 3600 } }
    }
  ]
}
