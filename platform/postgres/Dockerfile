# PostgreSQL with Patroni (platform/postgres, platform/README.md "PostgreSQL"), built by the postgres
# role on each database node: a physical standby needs the primary's PostgreSQL build and
# architecture (n1 and n2, both arm64), and one image keeps them alike whatever their host OS.
# Upgrade: the base tag and digest, the Patroni version (apt.postgresql.org, bookworm-pgdg) and
# compose.yml.j2's image tag together, one node at a time (the replica first, then a switchover).
FROM postgres:17.12-bookworm@sha256:1eff563f6c868b9b433566e9f3cf6e5c79fbd3b95bf70ec7277d376cdbfc50d7
RUN apt-get update \
 && apt-get install -y --no-install-recommends patroni=4.1.5-3.pgdg12+1 python3-etcd=0.4.5-4 \
 && rm -rf /var/lib/apt/lists/*
USER postgres
ENTRYPOINT ["patroni", "/etc/patroni.yml"]
