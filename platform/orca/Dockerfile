# Orca workspace (platform/orca, platform/README.md "Orca workspaces"): `orca-ide serve` from the
# desktop package (only it carries the browser client) with Claude Code, built by the orca role on
# the node. compose.yml.j2 tags the image with a hash of this directory's build files, so a change
# to any of them builds the next image. Bump ORCA_* and CLAUDE_* together with their checksums.
FROM debian:bookworm-slim@sha256:e67eeead736ff7bbe258ef088bff683635c561b1fcfefad0806c1df4ab49ce0e
# renovate: datasource=github-releases depName=stablyai/orca extractVersion=^v(?<version>.+)$
ARG ORCA_VERSION=1.4.305
ARG ORCA_SHA256=ebb3a1dc95db827de66fe40daa2a1edb520032d4f4ad388014a83c225d1ecf95
# The owner's Claude Code release; checksum from downloads.claude.ai/claude-code-releases/<v>/manifest.json.
ARG CLAUDE_VERSION=2.1.339
ARG CLAUDE_SHA256=d75a18d2410ad9e4975803acf90135def745fa25a676baf84387265e82254bfe
ARG CCSTATUSLINE_VERSION=2.2.34
# The deb's own dependencies (Electron runs the orca-ide CLI) come with it; the rest is what the
# agents work with: git, Python, Node for npm tools, openssl for gh-token.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl \
 && curl -fsSL -o /tmp/orca.deb "https://github.com/stablyai/orca/releases/download/v${ORCA_VERSION}/orca-ide_${ORCA_VERSION}_amd64.deb" \
 && echo "${ORCA_SHA256}  /tmp/orca.deb" | sha256sum -c - \
 && apt-get install -y --no-install-recommends /tmp/orca.deb \
    git openssh-client openssl python3 python3-venv nodejs npm jq ripgrep zip unzip xz-utils zstd procps less \
 && rm -rf /tmp/orca.deb /var/lib/apt/lists/* \
 && curl -fsSL -o /usr/local/bin/claude "https://downloads.claude.ai/claude-code-releases/${CLAUDE_VERSION}/linux-x64/claude" \
 && echo "${CLAUDE_SHA256}  /usr/local/bin/claude" | sha256sum -c - \
 && chmod 0755 /usr/local/bin/claude \
 && npm install -g --no-fund --no-audit "ccstatusline@${CCSTATUSLINE_VERSION}" \
 && npm cache clean --force \
 && useradd -u 10100 -m -d /home/orca -s /bin/bash orca
COPY seed/ /opt/orca-seed/
COPY entrypoint.sh /usr/local/bin/orca-entrypoint
USER orca
WORKDIR /home/orca
ENTRYPOINT ["orca-entrypoint"]
