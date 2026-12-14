import importlib.util
import io
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "backup-nightly.py"
SPEC = importlib.util.spec_from_file_location("backup_nightly", SCRIPT)
nightly = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(nightly)


def write_checkpoint(root, stamp):
    checkpoint = root / stamp
    checkpoint.mkdir()
    paths = ("000.dump", "roles.cms", "globals.sql", "recovery-metadata.json")
    for path in paths:
        (checkpoint / path).write_bytes(b"test")
    (checkpoint / "checkpoint.json").write_text(
        json.dumps(
            {
                "systemIdentifier": nightly.SYSTEM_IDENTIFIER,
                "databases": {"postgres": {"file": "000.dump"}},
                "files": {path: {"sha256": "a" * 64, "bytes": 4} for path in paths},
            }
        )
    )
    return checkpoint


def test_rotation_preserves_recent_pinned_and_incomplete_checkpoints(tmp_path):
    expired = write_checkpoint(tmp_path, "20261101T031500Z")
    pinned = write_checkpoint(tmp_path, "20261102T031500Z")
    (pinned / "restore-verification.json").write_text("{}")
    incomplete = write_checkpoint(tmp_path, "20261103T031500Z")
    (incomplete / "000.dump").unlink()
    newest = [
        write_checkpoint(tmp_path, stamp) for stamp in ("20261104T031500Z", "20261119T031500Z")
    ]
    nightly.rotate(tmp_path, datetime(2026, 11, 19, 8, tzinfo=UTC))
    assert not expired.exists()
    assert all(item.is_dir() for item in (pinned, incomplete, *newest))


def test_standby_exits_without_creating_backup_root(tmp_path, monkeypatch):
    monkeypatch.setattr(
        nightly.subprocess,
        "check_output",
        lambda *_args, **_kwargs: f"{nightly.SYSTEM_IDENTIFIER}|t\n",
    )
    root = tmp_path / "nightly"
    nightly.run(root, tmp_path, "/dev/backups", tmp_path / "recipient")
    assert not root.exists()


def test_replica_fallback_requires_streaming_standby_in_current_timeline(monkeypatch):
    url = "http://100.64.0.5:8008"
    standby = {
        "api_url": url + "/patroni",
        "role": "sync_standby",
        "state": "streaming",
        "timeline": 39,
        "replay_lag": 0,
    }
    leader = {
        "api_url": "http://100.64.0.4:8008/patroni",
        "role": "leader",
        "state": "running",
        "timeline": 39,
        "host": "100.64.0.4",
        "port": 5432,
    }
    status = {"scope": "brotal-postgres", "members": [standby, leader]}
    monkeypatch.setattr(
        nightly, "urlopen", lambda *_args, **_kwargs: io.BytesIO(json.dumps(status).encode())
    )
    assert nightly.routed_primary(url) == ("100.64.0.4", 39)
    standby["timeline"] = 38
    with pytest.raises(ValueError, match="current synchronous standby"):
        nightly.routed_primary(url)


def test_failed_backup_does_not_rotate_existing_checkpoints(tmp_path, monkeypatch):
    root = tmp_path / "nightly"
    root.mkdir(mode=0o700)
    oldest = write_checkpoint(root, "20000101T031500Z")
    write_checkpoint(root, "20000102T031500Z")
    write_checkpoint(root, "20000103T031500Z")
    output = iter([f"{nightly.SYSTEM_IDENTIFIER}|f\n", "/dev/backups\n"])
    monkeypatch.setattr(nightly.subprocess, "check_output", lambda *_a, **_kw: next(output))

    def fail(command, **_kwargs):
        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(nightly.subprocess, "run", fail)
    with pytest.raises(subprocess.CalledProcessError):
        nightly.run(root, tmp_path, "/dev/backups", tmp_path / "recipient")
    assert oldest.is_dir()
    assert not list(root.glob(".pending-*"))
