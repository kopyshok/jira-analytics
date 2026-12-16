"""st13: индекс «резолюция + дата закрытия» для отчёта KPI; откат его убирает."""
import os
import subprocess
import sys
from pathlib import Path

import sqlalchemy as sa

REPO_ROOT = Path(__file__).resolve().parent.parent
INDEX = "ix_issues_resolution_resolved_at"


def _alembic(db_path: Path, *args: str) -> None:
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{db_path.as_posix()}"}
    result = subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=REPO_ROOT, env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", check=False,
    )
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"


def _issue_indexes(db_path: Path) -> dict[str, list[str]]:
    engine = sa.create_engine(f"sqlite:///{db_path.as_posix()}")
    try:
        return {i["name"]: i["column_names"] for i in sa.inspect(engine).get_indexes("issues")}
    finally:
        engine.dispose()


def test_upgrade_creates_and_downgrade_drops_index(tmp_path):
    db = tmp_path / "m.db"
    _alembic(db, "upgrade", "st13_kpi_issue_resolution_index")
    assert _issue_indexes(db)[INDEX] == ["resolution", "resolved_at"]

    _alembic(db, "downgrade", "st13_backlog_archived_manually")
    assert INDEX not in _issue_indexes(db)
