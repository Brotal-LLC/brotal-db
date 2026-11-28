# Brotal PostgreSQL 19 bundle

A version-pinned PostgreSQL 19 Debian/trixie image with pgvector, PostGIS (core, raster, and topology), pg_textsearch, and Patroni. The bundle also includes HAProxy and PgBouncer. Extension creation is opt-in and scoped to `POSTGRES_DB`; template1 is never modified.

## Quick start

`make secrets && make standalone-up`, then run `make smoke`. Only standalone PostgreSQL (5432) or HA PgBouncer (6432) binds localhost. Generated credentials live in ignored `.secrets/` files.

## Published images

Packages are published to GHCR as `ghcr.io/brotal-llc/brotal-db` and `ghcr.io/brotal-llc/brotal-db-pgbouncer`. Pushing a `19.*-bundle` tag publishes a signed multi-arch release.

## HA demo

`make ha-up` starts three Patroni nodes, three etcd v3 members, HAProxy and PgBouncer. This is a **single-host reference/demo, not production HA**: use separate failure domains, TLS, firewalling and resource limits in production. HA is not backup. Integrate WAL archiving (S3/object storage), scheduled base backups (pgBackRest/WAL-G), restore verification and a documented RPO/RTO.

HAProxy sends TCP traffic only to Patroni `/primary`; REST and etcd stay internal. PgBouncer defaults to session pooling, preserving transaction/session semantics; transaction pooling requires application validation.

## Compatibility and security

Versions are centralized in `versions.env`. The image installs pinned PGDG builds of pgvector and PostGIS, and compiles pg_textsearch against the selected PostgreSQL server headers. Passwords use strict `*_FILE` expansion, client-facing paths use SCRAM, and database clusters enable data checksums. Never commit `.env` or `.secrets`.

PostgreSQL removed SQL/PGQ before the 19.0 release. This bundle has no
`GRAPH_TABLE` or `CREATE PROPERTY GRAPH` syntax.
[PostgreSQL SQL/PGQ revert](https://www.postgresql.org/message-id/E1x3f62-00000003sxF-0zQO%40gemulon.postgresql.org)

## Verification status

Use `make config-lint`, `make smoke`, and `make ha-test` to validate configuration,
the seven extensions, and Patroni failover and rejoin. The release workflow builds
both architectures, applies the vulnerability policy, and publishes signed
manifests with provenance and SBOMs.

## Operations

Standalone delegates initialization/startup to the official entrypoint. Patroni exclusively owns init/start and runs an idempotent leader-only post-bootstrap callback. Patroni uses async replication, bounded failover lag, `pg_rewind`, replication slots and failsafe mode. See `docs/standalone.md`, `docs/ha.md`, `docs/security.md`, and `docs/upgrades.md`.

## Production HA fleet

The canonical production infrastructure is in [`ha/`](ha/README.md), imported from
the former standalone `postgres-ha` checkout, including its pending client-cutover
changes. This directory owns the host-specific Compose sources, independent mTLS
etcd quorum, session poolers, primary-aware proxies, encrypted recovery tooling,
WAL/slot monitoring and rolling bundle-upgrade runbooks. The top-level `compose/`
stacks remain disposable single-host examples.

Run `make ha-check` for production lint, source contracts and Compose rendering.
The Python dependencies are locked in `ha/uv.lock`; `uv` installs them locally.
`make ha-integration` explicitly runs the isolated three-node integration labs.
Production uses the fail-closed synchronous policy described in
[`ha/runbooks/lagbenaki-bundle-rollout.md`](ha/runbooks/lagbenaki-bundle-rollout.md),
rather than inheriting the demo's replication/failsafe defaults. Never apply a demo
Compose stack against production data.
