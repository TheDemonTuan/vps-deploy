"""The Webapp hub's saved gateways (ansible/roles/hermes; platform/README.md "Hermes agents", Web).

The role runs this in the hub agent's container, as its user, with Hermes' own interpreter
(`python -c`, cwd /opt/hermes), on Hermes' own store, <HERMES_HOME>/gateway-connections.json, which
its Webapp reads on every request (no restart). On stdin:
  {"check": bool, "local_label": str, "prefix": "http://<hub gateway>:",
   "relays": [{"id", "label", "url", "token"}]}
It saves each relay as a token-mode remote gateway, removes the remote ones at `prefix` that no
relay names any more (the role's own, of an agent no longer relayed), and names this gateway itself
(the local entry) `local_label` while it keeps Hermes' default name. Other saved gateways stay as
they are. Prints "changed <ids>" when it changed (with check: would change) something; never a token.
"""
import json
import sys

DEFAULT_LOCAL_LABEL = "This device"


def plan(registry, token_of, normalize_url, relays, prefix, local_label=""):
    """``(removals, saves)``: the ids to remove first, then the connection payloads to save."""
    connections = registry["connections"]
    by_id = {c["id"]: c for c in connections}
    wanted = {r["id"] for r in relays}
    removals = [c["id"] for c in connections
                if c.get("kind") == "remote" and c["id"] not in wanted and str(c.get("url") or "").startswith(prefix)]
    saves = []
    local = by_id.get("local")
    if local_label and local is not None and local.get("label") == DEFAULT_LOCAL_LABEL:
        saves.append({"id": "local", "kind": "local", "label": local_label})
    for relay in relays:
        url = normalize_url(relay["url"])
        have = by_id.get(relay["id"])
        if (have is None or have.get("kind") != "remote" or have.get("label") != relay["label"]
                or have.get("url") != url or have.get("authMode") != "token"
                or token_of(relay["id"]) != relay["token"]):
            saves.append({"id": relay["id"], "kind": "remote", "label": relay["label"], "url": url,
                          "authMode": "token", "token": relay["token"]})
    return removals, saves


def main():
    from hermes_cli import gateway_connections as store
    from hermes_cli.gateway_connections_normalize import normalize_remote_base_url

    request = json.load(sys.stdin)
    removals, saves = plan(store.read_registry(), lambda cid: store.connection_secret(cid)["token"],
                           normalize_remote_base_url, request["relays"], request["prefix"],
                           request.get("local_label", ""))
    if not request.get("check"):
        for cid in removals:
            store.remove_connection(cid)
        for payload in saves:
            store.save_connection(payload)
    changed = removals + [p["id"] for p in saves]
    if changed:
        print("changed " + " ".join(changed))


if __name__ == "__main__":
    main()
