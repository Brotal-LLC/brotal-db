#!/usr/bin/env python3
"""Capture encrypted logical checkpoints from the identified CNPG primary."""

import argparse
import fcntl
import importlib.util
import json
import os
import re
import shutil
import subprocess
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path


def module(name):
    path = Path(__file__).with_name(name + ".py")
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), path)
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


def primary_transport(config):
    cluster = config["cluster"]
    namespace = config["namespace"]
    if not all(re.fullmatch(r"[a-z0-9][a-z0-9-]*", value) for value in [cluster, namespace]):
        raise ValueError("Invalid Kubernetes cluster or namespace name.")
    kubectl = config["kubectl"] + ["--kubeconfig", config["kubeconfig"]]
    current = json.loads(
        subprocess.check_output(
            kubectl + ["get", "cluster", cluster, "-n", namespace, "-o", "json"]
        )
    )
    if current["metadata"]["uid"] != config["clusterUID"]:
        raise ValueError("CNPG cluster identity changed.")
    pod = current.get("status", {}).get("currentPrimary")
    if not pod:
        raise ValueError("CNPG has no current primary.")
    instance = json.loads(
        subprocess.check_output(kubectl + ["get", "pod", pod, "-n", namespace, "-o", "json"])
    )
    if (
        instance["metadata"].get("deletionTimestamp")
        or instance["metadata"]["labels"].get("cnpg.io/cluster") != cluster
        or not any(
            condition["type"] == "Ready" and condition["status"] == "True"
            for condition in instance["status"].get("conditions", [])
        )
    ):
        raise ValueError("CNPG primary is not a ready instance of the expected cluster.")
    return kubectl + ["exec", "-i", "-n", namespace, pod, "-c", "postgres", "--"]


def completed(path, identifier):
    if path.is_symlink() or not path.is_dir() or not re.fullmatch(r"\d{8}T\d{6}Z", path.name):
        return None
    try:
        info = json.loads((path / "checkpoint.json").read_text())
        required = {"roles.cms", "globals.sql", "recovery-metadata.json"}
        required.update(record["file"] for record in info["databases"].values())
        if (
            info["systemIdentifier"] != identifier
            or not info["databases"]
            or set(info["files"]) != required
            or not all(
                Path(name).name == name
                and not (path / name).is_symlink()
                and (path / name).is_file()
                and (path / name).stat().st_size == info["files"][name]["bytes"]
                and re.fullmatch(r"[a-f0-9]{64}", info["files"][name]["sha256"])
                for name in required
            )
        ):
            return None
        return datetime.strptime(path.name, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
    except (OSError, KeyError, ValueError, TypeError, AttributeError):
        return None


def rotate(root, identifier, now):
    snapshots = [(stamp, p) for p in root.iterdir() if (stamp := completed(p, identifier))]
    for stamp, path in sorted(snapshots, reverse=True)[2:]:
        proof = path / "restore-verification.json"
        if stamp < now - timedelta(days=7) and not (proof.exists() or proof.is_symlink()):
            shutil.rmtree(path)
            print(f"Expired completed CNPG checkpoint {path.name}", flush=True)


def run(config):
    os.umask(0o077)
    prefix = primary_transport(config)
    backup = module("backup-cluster")
    identity = (
        backup.capture(
            "",
            "psql",
            "-XAt",
            "-v",
            "ON_ERROR_STOP=1",
            "-d",
            "postgres",
            "-c",
            "SELECT system_identifier,pg_is_in_recovery() FROM pg_control_system()",
            prefix=prefix,
        )
        .decode()
        .strip()
    )
    if identity != config["systemIdentifier"] + "|f":
        raise ValueError("CNPG PostgreSQL identity or role changed.")
    root, mount = Path(config["root"]), Path(config["mount"])
    source = subprocess.check_output(
        ["findmnt", "-rn", "-M", str(mount), "-o", "SOURCE"], text=True
    ).strip()
    if (
        source != config["mountSource"]
        or root == mount
        or not root.resolve().is_relative_to(mount.resolve())
    ):
        raise ValueError("Backup root is not on the configured recovery mount.")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.is_symlink() or root.stat().st_mode & 0o077:
        raise ValueError("Backup root must be private.")
    with (root / ".backup.lock").open("a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        now = datetime.now(UTC)
        stamp = now.strftime("%Y%m%dT%H%M%SZ")
        with tempfile.TemporaryDirectory(prefix=".pending-", dir=root) as pending:
            checkpoint = Path(pending) / stamp
            backup.backup(
                checkpoint,
                config["recipient"],
                "",
                primary_only=True,
                prefix=prefix,
                database_names=config["databases"],
            )
            if primary_transport(config) != prefix:
                raise ValueError("CNPG primary changed during capture.")
            if completed(checkpoint, config["systemIdentifier"]) is None or (root / stamp).exists():
                raise ValueError("Checkpoint is incomplete or destination already exists.")
            checkpoint.rename(root / stamp)
        print(f"Published {root / stamp}", flush=True)
        rotate(root, config["systemIdentifier"], now)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    run(json.loads(args.config.read_text()))
