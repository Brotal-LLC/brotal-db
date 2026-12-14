#!/usr/bin/env python3
"""Publish and rotate completed logical checkpoints on the writable Brotal node."""

import argparse
import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from ipaddress import ip_address, ip_network
from pathlib import Path
from urllib.request import urlopen

STAMP = "%Y%m%dT%H%M%SZ"
SYSTEM_IDENTIFIER = "7599356858936012842"


def checkpoint_identity(path):
    if path.is_symlink() or not path.is_dir() or not re.fullmatch(r"\d{8}T\d{6}Z", path.name):
        return None
    manifest = path / "checkpoint.json"
    if manifest.is_symlink():
        return None
    try:
        info = json.loads(manifest.read_text())
        if info["systemIdentifier"] != SYSTEM_IDENTIFIER or not info["databases"]:
            return None
        required = {"roles.cms", "globals.sql", "recovery-metadata.json"}
        required.update(record["file"] for record in info["databases"].values())
        if set(info["files"]) != required or not all(
            Path(name).name == name
            and not (path / name).is_symlink()
            and (path / name).is_file()
            and (path / name).stat().st_size == info["files"][name]["bytes"]
            and re.fullmatch(r"[a-f0-9]{64}", info["files"][name]["sha256"])
            for name in required
        ):
            return None
        return datetime.strptime(path.name, STAMP).replace(tzinfo=UTC)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def rotate(root, now):
    completed = [(stamp, path) for path in root.iterdir() if (stamp := checkpoint_identity(path))]
    for stamp, path in sorted(completed, reverse=True)[2:]:
        proof = path / "restore-verification.json"
        if stamp < now - timedelta(days=7) and not (proof.exists() or proof.is_symlink()):
            shutil.rmtree(path)
            print(f"Expired completed nightly checkpoint {path.name}", flush=True)


def routed_primary(patroni_url):
    patroni_url = patroni_url.rstrip("/")
    with urlopen(patroni_url + "/cluster", timeout=5) as response:
        status = json.load(response)
    if status["scope"] != "brotal-postgres":
        raise ValueError("Unrecognized Patroni cluster.")
    standby = next(m for m in status["members"] if m["api_url"] == patroni_url + "/patroni")
    leader = next(m for m in status["members"] if m["role"] == "leader")
    host = ip_address(leader["host"])
    if (
        standby["role"] != "sync_standby"
        or standby["state"] != "streaming"
        or not 0 <= standby["replay_lag"] <= 16 * 1024 * 1024
        or standby["timeline"] != leader["timeline"]
        or leader["state"] != "running"
        or leader["port"] != 5432
        or host not in ip_network("100.64.0.0/10")
    ):
        raise ValueError("Split-source backup requires a current synchronous standby and leader.")
    return str(host), leader["timeline"]


def run(root, mount, mount_source, recipient, patroni_url=None, standby_database=None):
    os.umask(0o077)
    identity = subprocess.check_output(
        [
            "docker",
            "exec",
            "-u",
            "postgres",
            "postgres",
            "psql",
            "-XAt",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            "SELECT system_identifier, pg_is_in_recovery() FROM pg_control_system()",
        ],
        text=True,
    ).strip()
    primary_route = None
    if identity == f"{SYSTEM_IDENTIFIER}|t":
        if not standby_database:
            print("Standby: the writable node runs this backup.", flush=True)
            return
        primary_route = routed_primary(patroni_url)
    elif identity != f"{SYSTEM_IDENTIFIER}|f":
        raise ValueError("Unrecognized source cluster.")
    source = subprocess.check_output(
        ["findmnt", "-rn", "-M", str(mount), "-o", "SOURCE"], text=True
    ).strip()
    if (
        source != mount_source
        or not root.resolve().is_relative_to(mount.resolve())
        or root == mount
    ):
        raise ValueError("Backup root must be on the configured off-Netac mount.")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.is_symlink() or root.stat().st_mode & 0o077:
        raise ValueError("Backup root must be private.")
    with (root / ".backup.lock").open("a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        now = datetime.now(UTC)
        stamp = now.strftime(STAMP)
        target = root / stamp
        with tempfile.TemporaryDirectory(prefix=".pending-", dir=root) as pending:
            checkpoint = Path(pending) / stamp
            command = [
                sys.executable,
                str(Path(__file__).with_name("backup-cluster.py")),
                "--primary-only",
                "--recipient",
                str(recipient),
                "--destination",
                str(checkpoint),
            ]
            if primary_route is not None:
                print(f"Capturing {standby_database} from the synchronous standby.", flush=True)
                command += [
                    "--primary-host",
                    primary_route[0],
                    "--standby-database",
                    standby_database,
                ]
            subprocess.run(command, check=True)
            if primary_route is not None and routed_primary(patroni_url) != primary_route:
                raise ValueError("Patroni routing changed during capture.")
            if checkpoint_identity(checkpoint) is None or target.exists() or target.is_symlink():
                raise ValueError("Checkpoint manifest incomplete or destination already exists.")
            checkpoint.rename(target)
        print(f"Published {target}", flush=True)
        rotate(root, now)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--mount", type=Path, required=True)
    parser.add_argument("--mount-source", required=True)
    parser.add_argument("--recipient", type=Path, required=True)
    parser.add_argument("--patroni-url")
    parser.add_argument("--standby-database")
    args = parser.parse_args()
    if bool(args.standby_database) != bool(args.patroni_url):
        parser.error("--standby-database and --patroni-url must be supplied together")
    run(
        args.root,
        args.mount,
        args.mount_source,
        args.recipient,
        args.patroni_url,
        args.standby_database,
    )
