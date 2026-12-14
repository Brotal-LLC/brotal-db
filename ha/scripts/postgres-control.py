#!/usr/bin/env python3
"""Run existing recovery tools against the identified, ready CNPG primary."""

import argparse
import importlib.util
import json
import os
from pathlib import Path

ALLOWED = {"pg_isready", "pg_dump", "pg_dumpall", "pg_restore", "psql"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("/etc/postgres-ha/cnpg-backup.json"))
    parser.add_argument("--validate-dump", type=Path)
    parser.add_argument("command", nargs="?", choices=sorted(ALLOWED))
    parser.add_argument("arguments", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if bool(args.validate_dump) == bool(args.command):
        parser.error("Choose a command or --validate-dump, exclusively.")
    path = Path(__file__).with_name("backup-cnpg.py")
    spec = importlib.util.spec_from_file_location("cnpg_backup", path)
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    prefix = helper.primary_transport(json.loads(args.config.read_text()))
    if args.validate_dump:
        helper.module("backup-cluster").validate_dump(None, args.validate_dump, prefix)
        return
    os.execvp(prefix[0], prefix + [args.command] + args.arguments)


if __name__ == "__main__":
    main()
