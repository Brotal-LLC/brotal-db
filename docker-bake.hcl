# Defaults mirror versions.env; validation rejects drift and release builds inject versions.env values.
variable "POSTGRES_MAJOR" { default = "19" }
variable "POSTGRES_IMAGE" { default = "postgres:19.0-trixie@sha256:4ea94de574c17f0372722806c949757050fbb1cd7648410fe45d6bba275cc00e" }
variable "DEBIAN_BOOKWORM_IMAGE" { default = "debian:bookworm@sha256:6ebd97fa83deb272194a2cf015b3d26a4d538e9ad3a7a79d544c8af5b0a01443" }
variable "DEBIAN_BOOKWORM_SLIM_IMAGE" { default = "debian:bookworm-slim@sha256:88200866dfff7ea7f5cbcb6ec7c8a701889efe6fe859fe64d6990e4b07ea4171" }
variable "PGVECTOR_PACKAGE_VERSION" { default = "0.8.7-2.pgdg13+1" }
variable "POSTGIS_PACKAGE_VERSION" { default = "3.7.0+dfsg-2.pgdg13+1" }
variable "PG_TEXTSEARCH_REVISION" { default = "8827063c73f53fd90433dd6371db53c13d0a9c59" }
variable "PG_TEXTSEARCH_VERSION" { default = "1.6.0" }
variable "PATRONI_VERSION" { default = "4.1.5" }
variable "PSYCOPG_VERSION" { default = "3.3.4" }
variable "PGBOUNCER_VERSION" { default = "1.25.2" }
variable "PG_TEXTSEARCH_SHA256" { default = "fea329410b7e3cb99b65375c418b9b88ac0e45f2b1f8dbd6500a77a0b7a24668" }
variable "PGBOUNCER_SHA256" { default = "924ad35113fd0a71c8e2dbe85b5d03445532e2b7b37a9f8a48983beea238b332" }
group "default" { targets = ["postgres", "pgbouncer"] }
target "postgres" {
  context = "."
  dockerfile = "docker/postgres/Dockerfile"
  args = { POSTGRES_IMAGE=POSTGRES_IMAGE, PGVECTOR_PACKAGE_VERSION=PGVECTOR_PACKAGE_VERSION, POSTGIS_PACKAGE_VERSION=POSTGIS_PACKAGE_VERSION, PG_TEXTSEARCH_VERSION=PG_TEXTSEARCH_VERSION, PG_TEXTSEARCH_REVISION=PG_TEXTSEARCH_REVISION, PATRONI_VERSION=PATRONI_VERSION, PSYCOPG_VERSION=PSYCOPG_VERSION, PG_TEXTSEARCH_SHA256=PG_TEXTSEARCH_SHA256 }
  tags = ["brotal/postgres:${POSTGRES_MAJOR}-bundle", "brotal/postgres:candidate"]
}
target "pgbouncer" {
  context = "."
  dockerfile = "docker/pgbouncer/Dockerfile"
  args = { DEBIAN_BOOKWORM_IMAGE=DEBIAN_BOOKWORM_IMAGE, DEBIAN_BOOKWORM_SLIM_IMAGE=DEBIAN_BOOKWORM_SLIM_IMAGE, PGBOUNCER_VERSION=PGBOUNCER_VERSION, PGBOUNCER_SHA256=PGBOUNCER_SHA256 }
  tags = ["brotal/pgbouncer:${PGBOUNCER_VERSION}", "brotal/pgbouncer:candidate"]
}
