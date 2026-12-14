#!/usr/bin/env python3
"""Create a new, private logical checkpoint with encrypted credential recovery."""

import argparse
import hashlib
import json
import os
import subprocess
import time
from pathlib import Path


def source_command(container, host, prefix=None):
    if prefix is not None:
        if host is not None:
            raise ValueError("A command transport cannot use split-source routing.")
        return list(prefix)
    command = ["docker", "exec", "-u", "postgres", container]
    if host is not None:
        command += [
            "sh",
            "-ec",
            'export PGHOST="$1" PGPORT=5432 PGDATABASE=postgres PGCONNECT_TIMEOUT=10 '
            "PGTARGETSESSIONATTRS=read-write; shift; "
            'export PGUSER="$(cat /run/secrets/patroni_superuser_username)" '
            'PGPASSWORD="$(cat /run/secrets/patroni_superuser_password)"; exec "$@"',
            "brotal-primary",
            host,
        ]
    return command


def capture(container, *args, host=None, prefix=None):
    return subprocess.check_output(source_command(container, host, prefix) + list(args))


def validate_dump(container, path, prefix=None):
    if prefix is None:
        with path.open("rb") as stream:
            subprocess.run(
                ["docker", "exec", "-i", container, "pg_restore", "--list"],
                stdin=stream,
                stdout=subprocess.DEVNULL,
                check=True,
                timeout=120,
            )
        return
    # pg_restore --list exits after the TOC, before consuming the data payload.
    # Drain the complete exec stream to a private file first. A separate checksum
    # check also handles clients whose status channel closes after a large upload.
    temporary = (
        capture(
            container,
            "sh",
            "-ec",
            'directory=$(dirname "${PGDATA:-/tmp/unused}"); '
            'mktemp "$directory/.brotal-checkpoint.XXXXXX"',
            prefix=prefix,
        )
        .decode()
        .strip()
    )
    try:
        with path.open("rb") as stream:
            subprocess.run(
                list(prefix)
                + [
                    "sh",
                    "-ec",
                    'head -c "$2" > "$1"',
                    "checkpoint-input",
                    temporary,
                    str(path.stat().st_size),
                ],
                stdin=stream,
                capture_output=True,
                timeout=600,
                check=False,
            )
        expected = hashlib.file_digest(path.open("rb"), "sha256").hexdigest()
        actual = capture(container, "sha256sum", temporary, prefix=prefix).decode().split()[0]
        if expected != actual:
            raise ValueError("Transferred checkpoint archive checksum mismatch.")
        subprocess.run(
            list(prefix) + ["pg_restore", "--list", temporary],
            stdout=subprocess.DEVNULL,
            check=True,
            timeout=120,
        )
    finally:
        capture(container, "rm", "-f", temporary, prefix=prefix)


def recovery_metadata(container, host=None, prefix=None, database_names=None):
    def sql(query):
        if database_names is not None:
            literals = ",".join("'" + name.replace("'", "''") + "'" for name in database_names)
            query = query.replace(
                "WHERE NOT d.datistemplate",
                "WHERE NOT d.datistemplate AND d.datname IN (" + literals + ")",
            ).replace(
                "WHERE NOT datistemplate",
                "WHERE NOT datistemplate AND datname IN (" + literals + ")",
            )
        return (
            capture(container, "psql", "-X", "-At", "-c", query, host=host, prefix=prefix)
            .decode()
            .strip()
        )

    fingerprint = sql(
        "SELECT encode(sha256(convert_to(string_agg(rolname || E'\\t' || "
        "coalesce(rolpassword,''), E'\\n' ORDER BY rolname COLLATE \"C\"),"
        "'UTF8')),'hex') FROM pg_authid WHERE rolname !~ '^pg_';"
    )
    properties = sql("""
        SELECT string_agg(command, E'\n' ORDER BY phase, command COLLATE "C") FROM (
          SELECT 1 phase, format('REVOKE ALL ON DATABASE %I FROM PUBLIC;',datname) command
            FROM pg_database WHERE NOT datistemplate
          UNION ALL
          SELECT 2, format('GRANT %s ON DATABASE %I TO %s%s;',a.privilege_type,d.datname,
            CASE WHEN a.grantee=0 THEN 'PUBLIC'
              ELSE quote_ident(pg_get_userbyid(a.grantee)) END,
            CASE WHEN a.is_grantable THEN ' WITH GRANT OPTION' ELSE '' END)
            FROM pg_database d CROSS JOIN LATERAL
              aclexplode(coalesce(d.datacl,acldefault('d',d.datdba))) a
            WHERE NOT d.datistemplate
          UNION ALL
          SELECT 3, format('ALTER DATABASE %I CONNECTION LIMIT %s;',datname,datconnlimit)
            FROM pg_database WHERE NOT datistemplate
          UNION ALL
          SELECT 4, CASE WHEN s.setrole=0
            THEN format('DO %L; ALTER DATABASE %I SET %I FROM CURRENT;',
              format('BEGIN PERFORM pg_catalog.set_config(%L,%L,false); END',
                split_part(v,'=',1),substr(v,strpos(v,'=')+1)),
              d.datname,split_part(v,'=',1))
            ELSE format('DO %L; ALTER ROLE %I IN DATABASE %I SET %I FROM CURRENT;',
              format('BEGIN PERFORM pg_catalog.set_config(%L,%L,false); END',
                split_part(v,'=',1),substr(v,strpos(v,'=')+1)),
              pg_get_userbyid(s.setrole),d.datname,split_part(v,'=',1)) END
            FROM pg_db_role_setting s JOIN pg_database d ON d.oid=s.setdatabase
              CROSS JOIN LATERAL unnest(s.setconfig) v WHERE NOT d.datistemplate
        ) commands
    """)
    databases = json.loads(
        sql(
            "SELECT json_object_agg(datname,json_build_object('owner',"
            "pg_get_userbyid(datdba),'encoding',pg_encoding_to_char(encoding),"
            "'collation',datcollate,'ctype',datctype)) FROM pg_database "
            "WHERE NOT datistemplate"
        )
    )
    return {
        "credentialFingerprint": fingerprint,
        "databases": databases,
        "databasePropertiesSql": properties,
    }


def source_identity(container, host=None, standby=False, prefix=None):
    condition = (
        "pg_is_in_recovery() AND EXISTS (SELECT FROM pg_stat_wal_receiver "
        "WHERE status='streaming' AND received_tli=timeline_id)"
        if standby
        else "NOT pg_is_in_recovery()"
    )
    return (
        capture(
            container,
            "psql",
            "-XAt",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            "SELECT format('%s:%s', system_identifier, timeline_id) "
            "FROM pg_control_system(), pg_control_checkpoint() WHERE " + condition,
            host=host,
            prefix=prefix,
        )
        .decode()
        .strip()
    )


def backup(
    destination,
    recipient,
    container,
    resume=False,
    primary_only=False,
    primary_host=None,
    standby_database=None,
    prefix=None,
    database_names=None,
):
    source = source_identity(container, host=primary_host, prefix=prefix) if primary_only else None
    if primary_only and not source:
        raise ValueError("Checkpoint source is not writable.")
    if standby_database and source_identity(container, standby=True) != source:
        raise ValueError("Standby does not match the writable source timeline.")
    os.umask(0o077)
    root = Path(destination)
    root.mkdir(parents=True, exist_ok=resume)
    databases = (
        capture(
            container,
            "psql",
            "-X",
            "-At",
            "-c",
            "SELECT datname FROM pg_database WHERE NOT datistemplate "
            "ORDER BY pg_database_size(oid), datname",
            host=primary_host,
            prefix=prefix,
        )
        .decode()
        .splitlines()
    )
    if database_names is not None:
        requested = set(database_names)
        if (
            not requested
            or len(requested) != len(database_names)
            or not requested.issubset(databases)
        ):
            raise ValueError("Selected databases must be unique, present and nonempty.")
        databases = [name for name in databases if name in requested]
    initial_metadata = (
        recovery_metadata(container, host=primary_host, prefix=prefix, database_names=databases)
        if primary_only
        else None
    )
    progress_path = root / "checkpoint-progress.json"
    identifier = (
        capture(
            container,
            "psql",
            "-X",
            "-At",
            "-c",
            "SELECT system_identifier FROM pg_control_system()",
            host=primary_host,
            prefix=prefix,
        )
        .decode()
        .strip()
    )
    if resume:
        progress = json.loads(progress_path.read_text())
        if progress["systemIdentifier"] != identifier or set(progress["databaseNames"]) != set(
            databases
        ):
            raise ValueError("Resume requires the same cluster and database inventory.")
    else:
        secret = capture(
            container, "pg_dumpall", "--globals-only", host=primary_host, prefix=prefix
        )
        subprocess.run(
            [
                "openssl",
                "cms",
                "-encrypt",
                "-aes256",
                "-binary",
                "-outform",
                "DER",
                "-out",
                str(root / "roles.cms"),
                recipient,
            ],
            input=secret,
            check=True,
        )
        del secret
        (root / "globals.sql").write_bytes(
            capture(
                container,
                "pg_dumpall",
                "--globals-only",
                "--no-role-passwords",
                host=primary_host,
                prefix=prefix,
            )
        )
        progress = {"systemIdentifier": identifier, "databaseNames": databases, "databases": {}}
        progress_path.write_text(json.dumps(progress, indent=2) + "\n")
    databases = progress["databaseNames"]
    catalog = progress["databases"]
    if standby_database and standby_database not in databases:
        raise ValueError("Configured standby database is missing from the source.")
    for index, name in enumerate(databases):
        use_standby = name == standby_database
        host = None if use_standby else primary_host
        filename = f"{index:03d}.dump"
        if name in catalog:
            if not (root / filename).is_file():
                raise ValueError("A completed checkpoint file is missing.")
            continue
        partial = root / (filename + ".partial")
        for attempt in range(3):
            if (
                primary_only
                and source_identity(container, host=primary_host, prefix=prefix) != source
            ):
                raise ValueError("Checkpoint source changed role or timeline.")
            if use_standby:
                if source_identity(container, standby=True) != source:
                    raise ValueError("Standby role or timeline changed during capture.")
                unlogged = capture(
                    container,
                    "psql",
                    "-XAt",
                    "-d",
                    name,
                    "-c",
                    "SELECT count(*) FROM pg_class WHERE relpersistence='u' "
                    "AND relkind IN ('r','p','m','S')",
                )
                if unlogged.strip() != b"0":
                    raise ValueError("Standby dump would omit unlogged relation data.")
            try:
                with partial.open("wb") as stream:
                    subprocess.run(
                        source_command(container, host, prefix)
                        + [
                            "pg_dump",
                            "-Fc",
                            "--compress=zstd:level=1",
                            "--lock-wait-timeout=30s",
                            "--dbname",
                            name,
                        ],
                        stdout=stream,
                        check=True,
                    )
                partial.replace(root / filename)
                break
            except subprocess.CalledProcessError:
                if partial.exists():
                    partial.rename(root / (filename + f".failed-{time.time_ns()}"))
                if attempt == 2:
                    raise
                print(f"retrying {name} after interrupted checkpoint", flush=True)
                time.sleep(20)
        validate_dump(container, root / filename, prefix)
        extensions = (
            capture(
                container,
                "psql",
                "-X",
                "-At",
                "-d",
                name,
                "-c",
                "SELECT extname || '=' || extversion FROM pg_extension ORDER BY extname",
                host=host,
                prefix=prefix,
            )
            .decode()
            .splitlines()
        )
        catalog[name] = {"file": filename, "extensions": extensions}
        if use_standby:
            catalog[name]["source"] = "sync_standby"
        progress_path.write_text(json.dumps(progress, indent=2) + "\n")
        print(f"checkpoint {index + 1}/{len(databases)}: {name}", flush=True)
    metadata = recovery_metadata(
        container, host=primary_host, prefix=prefix, database_names=databases
    )
    if primary_only and (
        source_identity(container, host=primary_host, prefix=prefix) != source
        or metadata != initial_metadata
    ):
        raise ValueError("Checkpoint source or recovery metadata changed during capture.")
    if standby_database and source_identity(container, standby=True) != source:
        raise ValueError("Standby role or timeline changed during capture.")
    metadata["systemIdentifier"] = identifier
    (root / "recovery-metadata.json").write_text(json.dumps(metadata, indent=2) + "\n")
    checksums = {}
    paths = [
        root / "roles.cms",
        root / "globals.sql",
        root / "recovery-metadata.json",
        *[root / v["file"] for v in catalog.values()],
    ]
    for path in sorted(paths):
        value = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                value.update(block)
        checksums[path.name] = {"sha256": value.hexdigest(), "bytes": path.stat().st_size}
    result = {
        "systemIdentifier": identifier,
        "databases": catalog,
        "files": checksums,
        "restoreVerified": False,
    }
    if source:
        result["sourceTimeline"] = int(source.split(":")[1])
    (root / "checkpoint.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destination", required=True)
    parser.add_argument("--recipient", required=True)
    parser.add_argument("--container", default="postgres")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--primary-only", action="store_true")
    parser.add_argument("--primary-host")
    parser.add_argument("--standby-database")
    parser.add_argument(
        "--database", action="append", help="Explicit retained database; repeatable"
    )
    args = parser.parse_args()
    if args.resume and args.primary_only:
        parser.error("--primary-only requires a new checkpoint")
    if (args.primary_host is None) != (args.standby_database is None):
        parser.error("--primary-host and --standby-database must be supplied together")
    if args.primary_host is not None and not args.primary_only:
        parser.error("Split-source checkpoints require --primary-only")
    backup(
        args.destination,
        args.recipient,
        args.container,
        args.resume,
        args.primary_only,
        args.primary_host,
        args.standby_database,
        database_names=args.database,
    )
