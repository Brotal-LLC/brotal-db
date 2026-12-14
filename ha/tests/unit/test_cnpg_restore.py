import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "restore_cnpg", Path(__file__).resolve().parents[2] / "scripts" / "restore-cnpg.py"
)
restore = importlib.util.module_from_spec(spec)
spec.loader.exec_module(restore)


def test_preserves_cnpg_administrators_and_imports_application_credentials():
    sql = (
        "CREATE ROLE postgres;\nALTER ROLE postgres WITH PASSWORD 'old';\n"
        "CREATE ROLE streaming_replica;\nALTER ROLE streaming_replica WITH LOGIN;\n"
        'CREATE ROLE "app";\nALTER ROLE "app" WITH LOGIN PASSWORD \'saved-verifier\';'
    )
    result = restore.role_commands(sql, {"postgres", "streaming_replica"})
    assert "CREATE ROLE postgres" not in result
    assert "ALTER ROLE postgres" not in result
    assert "ALTER ROLE streaming_replica" not in result
    assert "ALTER ROLE \"app\" WITH LOGIN PASSWORD 'saved-verifier'" in result


def test_append_rejects_colliding_roles_before_sql_execution():
    with pytest.raises(ValueError, match="already exists"):
        restore.role_commands(
            'CREATE ROLE "app";\nALTER ROLE "app" WITH SUPERUSER;', {"app"}, append=True
        )


def test_append_handles_quoted_new_role_without_rewriting_memberships():
    sql = (
        'CREATE ROLE "odd""name";\nALTER ROLE "odd""name" WITH LOGIN;\nGRANT reader TO "odd""name";'
    )
    assert restore.role_commands(sql, {"postgres"}, append=True).strip() == sql
