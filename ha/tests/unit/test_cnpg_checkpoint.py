import importlib.util
import json
from pathlib import Path

import pytest


def load(name):
    path = Path(__file__).resolve().parents[2] / "scripts" / (name + ".py")
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


backup = load("backup-cluster")
cnpg = load("backup-cnpg")


def test_explicit_transport_cannot_route_to_a_different_host():
    with pytest.raises(ValueError, match="split-source"):
        backup.source_command("postgres", "unexpected", ["kubectl", "exec"])


def test_selected_metadata_excludes_retired_database_properties(monkeypatch):
    queries = []

    def capture(_container, *args, **_kwargs):
        query = args[-1]
        queries.append(query)
        if "json_object_agg" in query:
            return b'{"retained":{"owner":"app"}}'
        return b"fingerprint"

    monkeypatch.setattr(backup, "capture", capture)
    backup.recovery_metadata("postgres", database_names=["retained"])
    properties = queries[1]
    assert "WHERE NOT datistemplate AND datname IN ('retained')" in properties
    assert "WHERE NOT d.datistemplate AND d.datname IN ('retained')" in properties
    assert "WHERE NOT datistemplate AND datname IN ('retained')" in queries[2]


def test_unknown_database_selection_fails_before_capturing_secrets(tmp_path, monkeypatch):
    monkeypatch.setattr(backup, "capture", lambda *_a, **_kw: b"postgres\nretained\n")
    monkeypatch.setattr(backup.subprocess, "run", lambda *_a, **_kw: pytest.fail("started dump"))
    with pytest.raises(ValueError, match="Selected databases"):
        backup.backup(tmp_path / "checkpoint", "unused", "postgres", database_names=["missing"])


@pytest.mark.parametrize(
    "replacement_uid,ready", [("different-cluster", True), ("expected", False)]
)
def test_cnpg_rejects_replaced_cluster_or_unready_primary(monkeypatch, replacement_uid, ready):
    cluster = {"metadata": {"uid": replacement_uid}, "status": {"currentPrimary": "shared-1"}}
    pod = {
        "metadata": {"labels": {"cnpg.io/cluster": "shared"}},
        "status": {"conditions": [{"type": "Ready", "status": "True" if ready else "False"}]},
    }
    responses = iter([json.dumps(cluster).encode(), json.dumps(pod).encode()])
    monkeypatch.setattr(cnpg.subprocess, "check_output", lambda *_a, **_kw: next(responses))
    with pytest.raises(ValueError):
        cnpg.primary_transport(
            {
                "cluster": "shared",
                "namespace": "data",
                "clusterUID": "expected",
                "kubectl": ["k3s", "kubectl"],
                "kubeconfig": "/config",
            }
        )


def test_selected_metadata_quotes_database_literals(monkeypatch):
    responses = iter([b"fingerprint", b"properties", b"{}"])
    seen = []

    def capture(_container, *args, **_kwargs):
        seen.append(args[-1])
        return next(responses)

    monkeypatch.setattr(backup, "capture", capture)
    backup.recovery_metadata("postgres", database_names=["owner's-data"])
    assert "IN ('owner''s-data')" in seen[-1]


def test_exec_archive_validation_drains_payload_before_listing(tmp_path, monkeypatch):
    import hashlib
    import subprocess

    dump = tmp_path / "database.dump"
    dump.write_bytes(b"archive-payload-that-outlives-the-table-of-contents")
    expected = hashlib.sha256(dump.read_bytes()).hexdigest()
    captured = []
    calls = []

    def capture(_container, *args, **_kwargs):
        captured.append(args)
        if args[0] == "sh":
            return b"/owned/private-stage\n"
        if args[0] == "sha256sum":
            return (expected + "  /owned/private-stage\n").encode()
        return b""

    def run(args, **kwargs):
        calls.append((args, kwargs))
        return subprocess.CompletedProcess(args, 1 if "checkpoint-input" in args else 0)

    monkeypatch.setattr(backup, "capture", capture)
    monkeypatch.setattr(backup.subprocess, "run", run)
    backup.validate_dump("", dump, ["kubectl", "exec", "-i", "--"])
    assert 'head -c "$2" > "$1"' in calls[0][0]
    assert calls[1][0][-3:] == ["pg_restore", "--list", "/owned/private-stage"]
    assert "stdin" not in calls[1][1]
    assert captured[-1] == ("rm", "-f", "/owned/private-stage")


def test_recovery_control_uses_complete_dump_validation(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace

    control = load("postgres-control")
    config = tmp_path / "config.json"
    config.write_text("{}")
    archive = tmp_path / "stalwart.dump"
    archive.write_bytes(b"archive")
    prefix = ["kubectl", "exec", "--"]
    calls = []
    helper = SimpleNamespace(
        primary_transport=lambda _config: prefix,
        module=lambda name: SimpleNamespace(validate_dump=lambda *args: calls.append((name, args))),
    )
    monkeypatch.setattr(control.importlib.util, "module_from_spec", lambda _spec: helper)
    monkeypatch.setattr(
        control.importlib.machinery.SourceFileLoader, "exec_module", lambda *_a: None
    )
    monkeypatch.setattr(
        sys, "argv", ["control", "--config", str(config), "--validate-dump", str(archive)]
    )
    monkeypatch.setattr(control.os, "execvp", lambda *_a: pytest.fail("streamed TOC directly"))
    control.main()
    assert calls == [("backup-cluster", (None, archive, prefix))]
