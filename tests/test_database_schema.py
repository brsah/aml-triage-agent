"""Schema tests that need no database (T41-T42): the ORM compiles to PostgreSQL DDL, and the
Alembic migration (rendered offline with ``--sql``) creates every ORM table and column."""

from __future__ import annotations

import io
import re
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable

from argus.database.orm import EMBED_DIM, Base

ROOT = Path(__file__).resolve().parents[1]
SPEC_TABLES = {
    "transactions",
    "customers",
    "accounts",
    "alerts",
    "investigations",
    "approvals",
    "regulation_documents",
    "audit_logs",
}


def _offline_sql() -> str:
    buf = io.StringIO()
    cfg = Config(str(ROOT / "alembic.ini"), output_buffer=buf)
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", "postgresql+psycopg://u:p@localhost/offline")
    command.upgrade(cfg, "head", sql=True)
    return buf.getvalue()


def test_t41_orm_compiles_to_postgres_ddl() -> None:
    """T41: all spec tables exist with pgvector(1024), an HNSW cosine index, and checks."""
    assert set(Base.metadata.tables) == SPEC_TABLES | {"users", "system_config"}
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    ddl = {
        name: str(CreateTable(t).compile(dialect=dialect))
        for name, t in Base.metadata.tables.items()
    }
    assert f"VECTOR({EMBED_DIM})" in ddl["regulation_documents"]
    assert "CHECK (amount > 0)" in ddl["transactions"]
    assert "request_more_information" in ddl["approvals"]
    hnsw = next(
        i for i in Base.metadata.tables["regulation_documents"].indexes if "hnsw" in str(i.name)
    )
    index_sql = str(CreateIndex(hnsw).compile(dialect=dialect))
    assert "USING hnsw" in index_sql and "vector_cosine_ops" in index_sql


def test_t42_migration_matches_orm_and_locks_audit_log() -> None:
    """T42: the migration chain creates every ORM column, enables pgvector, and makes audit_logs
    append-only with a trigger."""
    sql = _offline_sql()
    assert "CREATE EXTENSION IF NOT EXISTS vector" in sql
    for name, table in Base.metadata.tables.items():
        m = re.search(rf"CREATE TABLE {name} \((.*?)\n\);", sql, flags=re.DOTALL)
        assert m, f"migration does not create {name}"
        created = set(re.findall(r"^\s+(\w+) ", m.group(1), flags=re.MULTILINE))
        created |= set(re.findall(rf"ALTER TABLE {name} ADD COLUMN (\w+) ", sql))
        assert {c.name for c in table.columns} <= created, name
        for index in table.indexes:
            assert f"CREATE INDEX {index.name} " in sql, index.name
    assert "BEFORE UPDATE OR DELETE OR TRUNCATE ON audit_logs" in sql
