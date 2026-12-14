#!/usr/bin/env python3
"""Restore a checkpoint into fresh CNPG or append disjoint databases and roles."""

import argparse
import hashlib
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path


def role_commands(sql, existing, *, append=False):
    result = []
    for line in sql.splitlines():
        # CNPG owns its administrator and physical replication identities.
        if re.match(
            r'ALTER ROLE (?:postgres|"postgres"|streaming_replica|"streaming_replica") ', line
        ):
            continue
        created = re.fullmatch(r'CREATE ROLE ("(?:[^"]|"")*"|[^; ]+);', line)
        if created:
            name = created[1]
            if name.startswith('"'):
                name = name[1:-1].replace('""', '"')
            if name in existing:
                if append and name not in {"postgres", "streaming_replica"}:
                    raise ValueError("Imported application role already exists in the target.")
                continue
        result.append(line)
    return "\n".join(result) + "\n"


def restore(checkpoint, config, roles, *, append=False):
    root = Path(checkpoint).resolve()
    manifest = json.loads((root / "checkpoint.json").read_text())
    if not manifest["databases"]:
        raise ValueError("Checkpoint inventory is empty.")
    required = {"roles.cms", "globals.sql", "recovery-metadata.json"}
    required.update(record["file"] for record in manifest["databases"].values())
    if set(manifest["files"]) != required:
        raise ValueError("Checkpoint must contain exactly the required recovery files.")
    for filename, expected in manifest["files"].items():
        path = root / filename
        if (
            Path(filename).name != filename
            or path.is_symlink()
            or path.stat().st_size != expected["bytes"]
            or hashlib.file_digest(path.open("rb"), "sha256").hexdigest() != expected["sha256"]
        ):
            raise ValueError("Checkpoint file identity, size or checksum mismatch.")
    metadata = json.loads((root / "recovery-metadata.json").read_text())
    if set(metadata["databases"]) != set(manifest["databases"]):
        raise ValueError("Checkpoint database metadata does not match the selected dumps.")
    path = Path(__file__).with_name("backup-cnpg.py")
    spec = importlib.util.spec_from_file_location("cnpg_backup", path)
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    prefix = helper.primary_transport(config)

    def run(args, *, data=None):
        result = subprocess.run(prefix + args, input=data, capture_output=True, check=False)
        if result.returncode:
            # PostgreSQL errors can contain secret-bearing role SQL.
            raise RuntimeError("CNPG restore command failed; no credential SQL is printed.")
        return result.stdout

    def query(sql):
        return (
            run(
                [
                    "psql",
                    "-XAtq",
                    "-v",
                    "ON_ERROR_STOP=1",
                    "-U",
                    "postgres",
                    "-d",
                    "postgres",
                    "-c",
                    sql,
                ]
            )
            .decode()
            .strip()
        )

    actual = query("SELECT system_identifier FROM pg_control_system()")
    if actual != config["systemIdentifier"] or actual == manifest["systemIdentifier"]:
        raise ValueError("Target PostgreSQL identity is not the expected new cluster.")
    databases = json.loads(
        query("SELECT json_agg(datname) FROM pg_database WHERE NOT datistemplate")
    )
    if append:
        if set(databases) & set(manifest["databases"]):
            raise ValueError("Imported database already exists; refusing to overwrite data.")
    elif set(databases) - {"postgres", "cnpg_bootstrap"}:
        raise ValueError("Target contains application databases; refusing to overwrite data.")
    objects = query(
        "SELECT count(*) FROM pg_namespace WHERE nspname !~ '^pg_' "
        "AND nspname NOT IN ('public','information_schema')"
    )
    if not append and objects != "0":
        raise ValueError("Target postgres database already has application schemas.")
    existing = json.loads(query("SELECT json_agg(rolname) FROM pg_roles WHERE rolname !~ '^pg_'"))
    commands = role_commands(roles.decode(), set(existing), append=append)
    run(
        ["psql", "-Xq", "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", "postgres"],
        data=commands.encode(),
    )
    restored = []
    for database, record in manifest["databases"].items():
        properties = metadata["databases"][database]
        if database not in databases:
            run(
                [
                    "createdb",
                    "-U",
                    "postgres",
                    "--maintenance-db=postgres",
                    "--template=template0",
                    "--owner=" + properties["owner"],
                    "--encoding=" + properties["encoding"],
                    "--lc-collate=" + properties["collation"],
                    "--lc-ctype=" + properties["ctype"],
                    database,
                ]
            )
        destination = "/var/lib/postgresql/data/brotal-restore-" + record["file"]
        with (root / record["file"]).open("rb") as stream:
            subprocess.run(
                prefix
                + [
                    "sh",
                    "-ec",
                    'umask 077; head -c "$2" > "$1"',
                    "restore-input",
                    destination,
                    str(manifest["files"][record["file"]]["bytes"]),
                ],
                stdin=stream,
                capture_output=True,
            )
        # Large exec streams can finish writing before their status channel closes.
        # Independently verify the destination bytes before trusting either outcome.
        transferred = run(["sha256sum", destination]).decode().split()[0]
        if transferred != manifest["files"][record["file"]]["sha256"]:
            raise RuntimeError("Transferred database dump checksum differs from the checkpoint.")
        run(
            [
                "pg_restore",
                "--exit-on-error",
                "--jobs=2",
                "-U",
                "postgres",
                "-d",
                database,
                destination,
            ]
        )
        run(["rm", destination])
        restored.append(database)
        print("CNPG restored: " + database, flush=True)
    run(
        ["psql", "-Xq", "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", "postgres"],
        data=metadata["databasePropertiesSql"].encode(),
    )
    # CNPG uses the initdb application database for its default monitoring queries.
    # Keep that small scaffold, but verify it has no unexpected application data.
    if (
        not append
        and "cnpg_bootstrap" in databases
        and "cnpg_bootstrap" not in manifest["databases"]
    ):
        empty = run(
            [
                "psql",
                "-XAtq",
                "-U",
                "postgres",
                "-d",
                "cnpg_bootstrap",
                "-c",
                "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                "WHERE c.relkind IN ('r','p','m') AND n.nspname !~ '^pg_' "
                "AND n.nspname<>'information_schema'",
            ]
        ).strip()
        if empty != b"0":
            raise ValueError("Bootstrap database contains user data; refusing to remove it.")
    if helper.primary_transport(config) != prefix:
        raise ValueError("Primary changed during restore; inspect the candidate before proceeding.")
    return {
        "restored": restored,
        "targetSystemIdentifier": actual,
        "sourceSystemIdentifier": manifest["systemIdentifier"],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkpoint", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--append", action="store_true", help="Import only disjoint databases and roles"
    )
    args = parser.parse_args()
    # Read the pipe before any kubectl exec child can inherit credential input.
    role_sql = sys.stdin.buffer.read()
    if b"ALTER ROLE" not in role_sql or b"PASSWORD" not in role_sql:
        raise ValueError("Decrypt the credential archive into stdin first.")
    proof = restore(
        args.checkpoint, json.loads(args.config.read_text()), role_sql, append=args.append
    )
    args.output.write_text(json.dumps(proof, indent=2) + "\n")
