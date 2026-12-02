# PostgreSQL with Patroni (platform/postgres, platform/README.md "PostgreSQL"), built by the postgres
# role on each database node: a physical standby needs the primary's PostgreSQL build and
# architecture (n1 and n2, both arm64), and one image keeps them alike whatever their host OS.
# Renovate proposes the base tag and digest and the Patroni version (apt.postgresql.org,
# bookworm-pgdg) in one PR; compose.yml.j2 tags the image with them. Roll it out one node at a time
# (the replica first, then a switchover).
FROM postgres:17.12-bookworm@sha256:1eff563f6c868b9b433566e9f3cf6e5c79fbd3b95bf70ec7277d376cdbfc50d7
# renovate: datasource=deb depName=patroni registryUrl=https://apt.postgresql.org/pub/repos/apt?suite=bookworm-pgdg&components=main&binaryArch=arm64
ARG PATRONI_VERSION=4.1.5-3.pgdg12+1
RUN apt-get update \
 && apt-get install -y --no-install-recommends patroni=${PATRONI_VERSION} python3-etcd=0.4.5-4 \
 && rm -rf /var/lib/apt/lists/*
USER postgres
ENTRYPOINT ["patroni", "/etc/patroni.yml"]
