# Orca server (platform/orca, platform/README.md "Orca"): `orca-ide serve` from the
# desktop package (only it carries the browser client) with Claude Code, built by the orca role on
# the node. compose.yml.j2 tags the image with a hash of this directory's build files, so a change
# to any of them builds the next image. Bump ORCA_* with its checksum.
FROM debian:bookworm-slim@sha256:e67eeead736ff7bbe258ef088bff683635c561b1fcfefad0806c1df4ab49ce0e
# renovate: datasource=github-releases depName=stablyai/orca extractVersion=^v(?<version>.+)$
ARG ORCA_VERSION=1.4.308
ARG ORCA_SHA256=4480f133db20cf7234c89223e897d205e699e66b5adaea70f20c85f18e328e0a
# Claude Code for a new home only: the entrypoint installs it natively from this copy, and that one
# updates itself (~/.local/bin/claude, first on PATH). No need to bump; checksum from
# downloads.claude.ai/claude-code-releases/<v>/manifest.json.
ARG CLAUDE_VERSION=2.1.346
ARG CLAUDE_SHA256=b76dfbed1b73751a5485bb8d44ea15325854909ac82010a77143b6210c220d06
# JavaScript is Bun alone; `node` runs it too, for npm packages' `#!/usr/bin/env node` scripts
# (ccstatusline, mc-packs' Bedrock bot). Checksum from the release's SHASUMS256.txt.
# renovate: datasource=github-releases depName=oven-sh/bun extractVersion=^bun-v(?<version>.+)$
ARG BUN_VERSION=1.4.5
ARG BUN_SHA256=94559b3b528995a49452f9f2404cec74f2efd7d06e0a000a8cd214b02c3666eb
ARG CCSTATUSLINE_VERSION=2.2.34
# The screen's browser: Google Chrome (Debian 12's Chromium trails stable by several releases, and
# Google sign-in trusts Chrome). Google's repository keeps only the newest version, so a stale pin
# fails the build: bump it to the one in dl.google.com/linux/chrome/deb/dists/stable/main/binary-amd64/Packages.
ARG CHROME_VERSION=159.0.8154.58-1
# The fleet (platform/README.md "Orca"): ansible-core as on the owner's workstation (it needs Python
# 3.13, which uv brings), PyYAML for vps-deploy's inventory.py under Debian's Python.
ARG UV_VERSION=0.13.14
ARG UV_SHA256=7102a7a85acbd33cd847451ead0b1e955ce28029e17ddb6bcc2bbc35f8fa2595
ARG ANSIBLE_CORE_VERSION=2.22.0
# The deb's own dependencies (Electron runs the orca-ide CLI) come with it; the rest is what the
# agents work with (git, Python, Bun, openssl for gh-token) and the screen
# (entrypoint.sh): TigerVNC's X server, Openbox, noVNC, Chrome, fonts for web pages. agent-browser
# is the one Orca ships. Orca runs its Electron as a second browser (about 600 MB) whenever it finds
# it; a script in its place (Orca skips scripts, its CLI runs them) leaves browsing to agent-browser
# and Chrome (ORCA_BROWSER_EXECUTABLE in compose.yml.j2).
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl \
 && curl -fsSL -o /tmp/orca.deb "https://github.com/stablyai/orca/releases/download/v${ORCA_VERSION}/orca-ide_${ORCA_VERSION}_amd64.deb" \
 && echo "${ORCA_SHA256}  /tmp/orca.deb" | sha256sum -c - \
 && curl -fsSL -o /usr/share/keyrings/google-chrome.asc https://dl.google.com/linux/linux_signing_key.pub \
 && echo 'deb [arch=amd64 signed-by=/usr/share/keyrings/google-chrome.asc] https://dl.google.com/linux/chrome/deb/ stable main' >/etc/apt/sources.list.d/google-chrome.list \
 && apt-get update \
 && apt-get install -y --no-install-recommends /tmp/orca.deb "google-chrome-stable=${CHROME_VERSION}" \
    git openssh-client openssl python3 python3-venv python3-yaml jq ripgrep zip unzip xz-utils zstd procps less \
    tigervnc-standalone-server openbox novnc fonts-liberation fonts-noto-core fonts-noto-color-emoji \
 && rm -rf /tmp/orca.deb /var/lib/apt/lists/* \
 && mv /opt/Orca/orca-ide /opt/Orca/orca-ide.bin \
 && printf '#!/bin/sh\nexec /opt/Orca/orca-ide.bin "$@"\n' >/opt/Orca/orca-ide \
 && chmod 0755 /opt/Orca/orca-ide \
 && curl -fsSL -o /usr/local/bin/claude "https://downloads.claude.ai/claude-code-releases/${CLAUDE_VERSION}/linux-x64/claude" \
 && echo "${CLAUDE_SHA256}  /usr/local/bin/claude" | sha256sum -c - \
 && chmod 0755 /usr/local/bin/claude \
 && curl -fsSL -o /tmp/uv.tgz "https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/uv-x86_64-unknown-linux-gnu.tar.gz" \
 && echo "${UV_SHA256}  /tmp/uv.tgz" | sha256sum -c - \
 && tar -xzf /tmp/uv.tgz -C /usr/local/bin --strip-components=1 \
 && rm /tmp/uv.tgz \
 && UV_TOOL_DIR=/opt/uv/tools UV_TOOL_BIN_DIR=/usr/local/bin UV_PYTHON_INSTALL_DIR=/opt/uv/python \
    uv tool install --no-cache --python 3.13 "ansible-core==${ANSIBLE_CORE_VERSION}" \
 && curl -fsSL -o /tmp/bun.zip "https://github.com/oven-sh/bun/releases/download/bun-v${BUN_VERSION}/bun-linux-x64.zip" \
 && echo "${BUN_SHA256}  /tmp/bun.zip" | sha256sum -c - \
 && unzip -q -j /tmp/bun.zip bun-linux-x64/bun -d /usr/local/bin \
 && rm /tmp/bun.zip \
 && ln -s bun /usr/local/bin/bunx \
 && printf '#!/bin/bash\n# Bun as node; it answers `node script` but not `node --version`. Run as plain bun: named node,\n# it drops the first argument after `node -e <code>` (plugin hooks pass their script there).\ncase "${1-}" in -v|--version) exec bun -p process.version ;; esac\nexec bun "$@"\n' >/usr/local/bin/node \
 && chmod 0755 /usr/local/bin/node \
 && BUN_INSTALL=/opt/bun bun add -g --silent "ccstatusline@${CCSTATUSLINE_VERSION}" \
 && rm -rf /opt/bun/install/cache \
 && ln -s /opt/bun/bin/ccstatusline /usr/local/bin/ccstatusline \
 && useradd -u 10100 -m -d /home/orca -s /bin/bash orca \
 && rm -f /usr/share/novnc/index.html \
 && printf '<meta http-equiv="refresh" content="0; url=vnc.html?autoconnect=1&amp;reconnect=1&amp;resize=remote">\n' >/usr/share/novnc/index.html \
 && ln -sf /etc/orca-policy/machine-id /etc/machine-id \
 && ln -s /opt/Orca/resources/agent-browser-linux-x64 /usr/local/bin/agent-browser
COPY seed/ /opt/orca-seed/
COPY entrypoint.sh /usr/local/bin/orca-entrypoint
USER orca
WORKDIR /home/orca
ENTRYPOINT ["orca-entrypoint"]
