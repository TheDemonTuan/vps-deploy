#!/usr/bin/env python3
"""gh-token: print an installation token of the GitHub App tdt-hermes (GH_APP_ID,
GH_APP_INSTALLATION_ID from compose.yml.j2, key /etc/hermes-policy/github-app.pem), cached in
~/.cache until 5 minutes before it expires (a token lives an hour). git's credential helper and the
agent's API calls run it: the agent acts on GitHub as tdt-hermes[bot], never as the owner.
"""
import base64
import json
import os
import subprocess
import time
import urllib.request
from datetime import datetime

KEY = os.environ.get("GH_APP_KEY", "/etc/hermes-policy/github-app.pem")
CACHE = os.path.expanduser("~/.cache/gh-token.json")


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def mint() -> dict:
    now = int(time.time())
    # GitHub allows a JWT up to 10 minutes; iat a minute back covers clock drift.
    unsigned = ".".join(b64(json.dumps(part).encode()) for part in (
        {"alg": "RS256", "typ": "JWT"}, {"iat": now - 60, "exp": now + 540, "iss": os.environ["GH_APP_ID"]}))
    signature = subprocess.run(["openssl", "dgst", "-sha256", "-sign", KEY], input=unsigned.encode(),
                               capture_output=True, check=True).stdout
    request = urllib.request.Request(
        f"https://api.github.com/app/installations/{os.environ['GH_APP_INSTALLATION_ID']}/access_tokens",
        method="POST", headers={"Authorization": f"Bearer {unsigned}.{b64(signature)}",
                                "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"})
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.load(response)


def cached() -> str | None:
    try:
        with open(CACHE, encoding="utf-8") as f:
            entry = json.load(f)
        expires = datetime.fromisoformat(entry["expires_at"].replace("Z", "+00:00")).timestamp()
        return entry["token"] if expires - time.time() > 300 else None
    except (OSError, ValueError, KeyError):
        return None


def main() -> None:
    token = cached()
    if token is None:
        fresh = mint()
        token = fresh["token"]
        os.makedirs(os.path.dirname(CACHE), exist_ok=True)
        tmp = f"{CACHE}.{os.getpid()}"
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
            json.dump({"token": token, "expires_at": fresh["expires_at"]}, f)
        os.replace(tmp, CACHE)
    print(token)


if __name__ == "__main__":
    main()
