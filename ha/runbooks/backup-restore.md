# Backup and restore proof

This gate must pass before any live PostgreSQL container is recreated under Patroni. Replication is not a backup, and a dump that has never been restored is merely optimism with compression.

## Nightly checkpoints

Install `backup-nightly.py` and `backup-cluster.py` in `/usr/local/lib/postgres-ha`
on both database hosts, along with the `brotal-postgres-backup` systemd service
and timer. Put the public CMS recovery certificate at
`/etc/postgres-ha/backup-recipient.pem`. Keep the matching private key off the
database hosts. Configure `/etc/postgres-ha/backup.env` with the values below.

| Host | `BACKUP_ROOT` | `BACKUP_MOUNT` | `BACKUP_MOUNT_SOURCE` |
|---|---|---|---|
| Armadillo | `/mnt/storage/brotal-db-backups/nightly` | `/mnt/storage` | `/dev/mapper/armadillo-storage` |
| Rogue | `/data/brotal-db-backups/nightly` | `/data` | `/dev/mapper/samsung2tb` |

Enable the timer on both hosts at 03:15 UTC and remove the legacy
`backup-to-samsung.sh` cron entry. A standby exits before creating a checkpoint.
Use `sudo systemctl start brotal-postgres-backup.service` on the writable node for
an on-demand checkpoint. Inspect the service journal for the published path.
The job publishes a private timestamped directory only after writing the complete
manifest and SHA-256 hashes. It rotates completed checkpoints older than seven
days on that host after a successful run, preserving the two newest and
checkpoints with a restore receipt. Existing Netac backups are outside that
rotation.

### Single-database replica fallback

When a confirmed primary page error prevents a database dump and the synchronous
standby can read that data, set `BACKUP_PATRONI_URL` to the standby's private
Patroni URL and `BACKUP_STANDBY_DATABASE` to the affected database. Pause the
primary timer while this fallback is in use. The standby scheduler must see a
streaming synchronous replica on the primary's timeline. It dumps just the named
database locally and rejects it if any unlogged relations would lose data.
All other databases and recovery credentials come from the writable leader over
the private Tailscale route. Leave both settings empty in normal operation.
After repairing the primary and verifying its backup, clear the fallback
settings and re-enable both timers.

## Restore a current checkpoint

Copy the full checkpoint to an independent filesystem. Use the exact pinned source
image and decrypt `roles.cms` into the stdin of
`scripts/restore-cluster-checkpoint.py`, keeping credential SQL off disk.
The helper rechecks the original SHA-256 digests and restores all databases with
their roles, metadata, and extensions in a container with no network. Set
`--data-dir` to a fresh scratch directory named for the rehearsal container when
the Docker filesystem has insufficient space. Supply `--login-role` and
`--password-file` together to test SCRAM on the isolated container's loopback.
Retain `restore-verification.json` alongside the checkpoint.

## Legacy Netac logical archives

### Preserve password-verifier recovery separately

The existing backup deliberately runs `pg_dumpall --globals-only --no-role-passwords`. It restores roles and role membership but **does not restore SCRAM password verifiers**, so it cannot prove application login recovery by itself.

Before adoption, create an encrypted, access-controlled role-verifier export in the approved secret backend. Never commit it or place it in the ordinary dump directory. One safe procedure is:

```bash
umask 077
docker exec postgres psql -U postgres -X -At -F $'\t' -c \
  "select rolname, rolpassword from pg_authid where rolcanlogin order by rolname" \
  | age -r "$BACKUP_RECIPIENT" > roles-with-verifiers.tsv.age
```

Verify decryptability in the restore rehearsal, apply verifiers with an audited script, and test representative application logins. If the encrypted verifier artifact is unavailable, rotate every login credential after restore; do not claim login recovery was proven.

### Restore every dump into isolated PostgreSQL 18

Copy or run the tracked rehearsal on Armadillo:

```bash
sudo ./scripts/restore-logical-backup.sh \
  "/mnt/netac2TB/backups/brotal_db/daily/$stamp"
```

The harness:

- rechecks `SHA256SUMS` and gzip integrity;
- uses PostgreSQL 18.4 with pgvector 0.8.5 binaries;
- runs as UID/GID `999:999` with `--network none` and no published port;
- restores globals, every `.dump`, ownership, grants, and role membership;
- fails on the first `pg_restore` error;
- verifies database count, extension versions, and non-empty memberships;
- destroys only its disposable restore directory.

Expected final marker:

```text
restore-test=pass databases=<count> backup=<stamp>
```

### Acceptance evidence

In addition to the automated marker, capture:

- database count equals dump count;
- extension versions, especially `vector`;
- representative schema/table counts and row counts for large databases;
- owners and role membership;
- representative application login using restored or deliberately rotated verifiers;
- no bind mount, network, or container name overlaps the live `postgres` service.

Keep the command output with the maintenance record. Never interpret an existing dump file as restore proof.

### 2026-08-12 count reconciliation

Backup `20260812T062340Z` contains exactly 22 `.dump` files and its
`SHA256SUMS` verification passes. The live cluster reports 23 databases with
`datallowconn = true` only because that predicate includes `template1`.
Filtering with the backup contract (`datallowconn AND NOT datistemplate`)
returns 22, matching both the dump count and the isolated restore result.

## Native CNPG checkpoints

Use `backup-cnpg.py --config /etc/postgres-ha/cnpg-backup.json` for an
identified native cluster. The configuration records cluster UID, PostgreSQL
system identifier, namespace, kubeconfig, backup mount/source, recipient and
selected databases. The helper refuses a changed cluster, an unready primary,
the wrong mounted backup filesystem or changed recovery metadata during a
checkpoint. Install `brotal-cnpg-backup.service` and its staggered timer on
each data host. Retention preserves the newest two checkpoints, seven days and
pinned restore proofs. Logical checkpoints do not provide WAL/PITR recovery.

`restore-cnpg.py` identifies the target and refuses existing databases. Its
explicit append mode requires disjoint application databases and role names.
Keep CNPG's administrator/replication identities and its empty bootstrap
database; default metric queries depend on the latter. Restore original
compatible role attributes when required by legacy ownership.

Existing Stalwart recovery callers can use `postgres-control.py` for the
whitelisted PostgreSQL commands. Validate archives with
`postgres-control.py --validate-dump /private/postgres.dump`: it drains the
whole exec stream to private staging outside PGDATA, checks SHA-256, lists the
archive in a separate exec and removes staging. Do not pipe a dump directly
into `pg_restore --list` through kubectl: TOC listing exits before consuming
the archive payload. Full restore verification remains a separate requirement.

The December 2026 home cutover replaced a lost credential recipient. Preserve
old ciphertext but do not claim it is decryptable with the new key. Keep the
new private key offline, outside Git and the application cluster. Once new
writes are accepted, returning to an older major requires a fresh logical
export and separately validated restore, rather than the frozen source copy.
