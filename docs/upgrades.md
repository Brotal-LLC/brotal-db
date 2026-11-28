# Upgrades

Pin and review every version in `versions.env`; validation rejects drift in Docker/Bake mirrors and release builds inject these values explicitly. When Patroni or Psycopg changes, regenerate `docker/postgres/requirements.lock` with `pip-compile --generate-hashes --strip-extras`, review the full transitive diff, and verify both native architectures. Build and run smoke tests before replacement. PostgreSQL major upgrades require `pg_upgrade` or logical migration; extension upgrades must be tested against the target ABI. For HA, drain through PgBouncer, replace one replica at a time, validate Patroni health, then perform a controlled switchover. Backups and restore drills remain external integrations.

For the 18-to-19 upgrade, stage a separate cluster and data volumes. The
rolling replica procedure only applies within one PostgreSQL major version.
Remove `timescaledb` from existing `POSTGRES_EXTENSIONS` and custom preload
settings before starting the new bundle. For a database that depends on
TimescaleDB, migrate its dependent objects and data to regular PostgreSQL
first. Keep the original cluster and rehearse the restore before cutover.
