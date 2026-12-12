export default {
  "live": {
    "access": {
      "aud": "88100c28b58f8b6ca6ac8b0b1985fbf7ba3808fbf42b85c97a70ea93084102fa",
      "team": "thedemontuan.cloudflareaccess.com"
    },
    "host": "live.thedemontuan.dev"
  },
  "nodes": {
    "n1": {
      "ip": "134.185.89.192",
      "location": [
        1.29,
        103.85
      ],
      "name": "n1-oci-sin1-arm-4c24g",
      "weight": 35
    },
    "n2": {
      "ip": "217.142.186.194",
      "location": [
        1.29,
        103.85
      ],
      "name": "n2-oci-sin2-arm-4c24g",
      "weight": 35
    },
    "n3": {
      "ip": "192.255.159.24",
      "location": [
        42.89,
        -78.88
      ],
      "name": "n3-vhs-buf-x86-4c16g",
      "weight": 30
    },
    "n4": {
      "ip": "193.25.214.107",
      "location": [
        40.74,
        -74.17
      ],
      "name": "n4-rdd-nj-x86-8c16g",
      "weight": 30
    },
    "n5": {
      "ip": "5.175.164.111",
      "location": [
        50.89,
        6.06
      ],
      "name": "n5-nxs-nl-x86-4c12g",
      "weight": 30
    },
    "n6": {
      "ip": "160.191.29.153",
      "location": [
        19.08,
        72.88
      ],
      "name": "n6-hdz-bom-x86-12c24g",
      "weight": 30
    },
    "n7": {
      "ip": "5.175.245.64",
      "location": [
        50.89,
        6.06
      ],
      "name": "n7-nxs-nl-x86-6c16g",
      "weight": 30
    },
    "n8": {
      "ip": "149.28.109.83",
      "location": [
        25.77,
        -80.19
      ],
      "name": "n8-vns-mia-x86-3c8g",
      "weight": 20
    },
    "n9": {
      "ip": "46.105.34.32",
      "location": [
        48.58,
        7.75
      ],
      "name": "n9-atm-sxb-x86-8c24g",
      "weight": 40
    }
  },
  "rules": {
    "cliproxyapi": {
      "any_node": true
    },
    "mc-hub": {
      "edge_cache": {
        "paths": [
          "^/api/posts(/[^/]+)?$",
          "^/(?!api/|admin|_astro/|media/)"
        ],
        "query": {
          "^/(?:[a-z]{2}(?:-[A-Z]{2})?/)?community/?$": [
            "c",
            "page",
            "project",
            "sort"
          ],
          "^/(?:[a-z]{2}(?:-[A-Z]{2})?/)?community/showcase/?$": [
            "page",
            "sort"
          ],
          "^/(?:[a-z]{2}(?:-[A-Z]{2})?/)?explore/?$": [
            "edition",
            "sort",
            "type",
            "v"
          ],
          "^/api/posts$": [
            "category",
            "featured",
            "limit",
            "locale",
            "page",
            "sort",
            "tag",
            "translationKey"
          ],
          "^/api/posts/[^/]+$": [
            "locale"
          ]
        },
        "stale_seconds": 86400,
        "ttl_seconds": 30
      },
      "fanout": [
        {
          "delay_seconds": 8,
          "method": "POST",
          "path": "^/admin/revalidate$"
        }
      ],
      "immutable_paths": [
        "^/_astro/"
      ],
      "primary_cookies": [
        "__Host-mch_session"
      ],
      "primary_paths": [
        "^/admin(/|$)",
        "^/api/(admin|auth|push)/",
        "^/api/dl(/|$)"
      ],
      "public_bucket": {
        "binding": "MEDIA",
        "bucket": "mc-hub-media",
        "headers": {
          "Cache-Control": "public, max-age=31536000, immutable",
          "Content-Security-Policy": "default-src 'none'; sandbox",
          "Content-Type": "image/jpeg",
          "X-Content-Type-Options": "nosniff"
        },
        "key_prefix": "media/",
        "path": "^/media/[0-9a-f]{32}(-sm)?\\.jpg$",
        "strip": "/media/"
      },
      "queue_paths": [
        "^/api/posts/[^/]+/(views|compat)$",
        "^/api/feedback/[0-9]+/vote$"
      ],
      "sticky_seconds": 15
    },
    "mc-hub-api": {
      "edge_cache": null,
      "fanout": [],
      "immutable_paths": [],
      "primary_cookies": [],
      "primary_paths": [],
      "public_bucket": null,
      "queue_paths": [],
      "sticky_seconds": 0
    }
  },
  "sites": {
    "api.thedemontuan.dev": {
      "lease": "mc-hub-api",
      "nodes": [
        "n1",
        "n2",
        "n3",
        "n4",
        "n5",
        "n6",
        "n7",
        "n8",
        "n9"
      ],
      "primary": "n1",
      "rules": "mc-hub-api",
      "zone": "thedemontuan.dev"
    },
    "cpa-api.thedemontuan.dev": {
      "lease": null,
      "nodes": [
        "n1",
        "n2",
        "n3",
        "n4",
        "n5",
        "n6",
        "n7",
        "n8",
        "n9"
      ],
      "primary": "n1",
      "rules": "cliproxyapi",
      "zone": "thedemontuan.dev"
    },
    "cpa.thedemontuan.dev": {
      "lease": null,
      "nodes": [
        "n1",
        "n2",
        "n3",
        "n4",
        "n5",
        "n6",
        "n7",
        "n8",
        "n9"
      ],
      "primary": "n1",
      "rules": "cliproxyapi",
      "zone": "thedemontuan.dev"
    },
    "thedemontuan.dev": {
      "lease": "mc-hub-api",
      "nodes": [
        "n1",
        "n2",
        "n3",
        "n4",
        "n5",
        "n6",
        "n7",
        "n8",
        "n9"
      ],
      "primary": "n1",
      "rules": "mc-hub",
      "zone": "thedemontuan.dev"
    }
  }
};
