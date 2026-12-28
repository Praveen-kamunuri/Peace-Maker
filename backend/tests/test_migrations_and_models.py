from __future__ import annotations

import os
import subprocess
import sys
import uuid
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import asyncpg
import pytest
import pytest_asyncio
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Integer,
    String,
    Text,
    UniqueConstraint,
    inspect,
    pool,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

BACKEND_DIR = Path(__file__).resolve().parents[1]
ALEMBIC_INI = BACKEND_DIR / "alembic.ini"

EXPECTED_TABLES = {
    "users",
    "otp_codes",
    "cases",
    "rounds",
    "private_submissions",
    "reports",
    "closing_notes",
}

EXPECTED_INDEXES: dict[str, tuple[str, list[str]]] = {
    "ix_otp_codes_contact_expires_at": ("otp_codes", ["contact", "expires_at"]),
    "ix_cases_expires_at": ("cases", ["expires_at"]),
    "ix_cases_initiator_id": ("cases", ["initiator_id"]),
    "ix_cases_target_id": ("cases", ["target_id"]),
    "ix_closing_notes_case_id": ("closing_notes", ["case_id"]),
}

DUMMY_ENV = {
    "DATABASE_URL": "postgresql+asyncpg://user:pass@localhost:5432/peace_maker_test",
    "JWT_SECRET": "test-jwt-secret",
    "OTP_SECRET": "test-otp-secret",
    "CLEANUP_SECRET": "test-cleanup-secret",
    "FRONTEND_URL": "http://localhost:5173",
    "CORS_ORIGINS": "http://localhost:5173",
}


def _import_models():
    """Import app.models with fallback env vars so offline tests work without .env."""
    added_keys: list[str] = []
    for key, value in DUMMY_ENV.items():
        if key not in os.environ:
            os.environ[key] = value
            added_keys.append(key)
    try:
        from app.config import get_settings

        get_settings.cache_clear()
        from app import models
        from app.database import Base

        return Base, models
    finally:
        for key in added_keys:
            os.environ.pop(key, None)


def _alembic_env(db_url: str | None = None) -> dict[str, str]:
    env = os.environ.copy()
    for key, value in DUMMY_ENV.items():
        env.setdefault(key, value)
    if db_url is not None:
        env["DATABASE_URL"] = db_url
    return env


def _run_alembic(*args: str, db_url: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=BACKEND_DIR,
        env=_alembic_env(db_url),
        capture_output=True,
        text=True,
        check=False,
    )


def _unique_column_sets(table) -> set[tuple[str, ...]]:
    return {
        tuple(col.name for col in constraint.columns)
        for constraint in table.constraints
        if isinstance(constraint, UniqueConstraint)
    }


def _named_constraint(table, constraint_type, name: str):
    for constraint in table.constraints:
        if isinstance(constraint, constraint_type) and constraint.name == name:
            return constraint
    return None


def test_models_metadata_matches_architecture() -> None:
    Base, _models = _import_models()
    tables = Base.metadata.tables

    assert set(tables.keys()) == EXPECTED_TABLES

    # Exact column sets per ARCHITECTURE.md
    assert set(tables["users"].c.keys()) == {
        "id",
        "name",
        "email",
        "phone",
        "gender",
        "created_at",
    }
    assert set(tables["otp_codes"].c.keys()) == {
        "id",
        "contact",
        "code_hash",
        "expires_at",
        "used",
        "created_at",
    }
    assert set(tables["cases"].c.keys()) == {
        "id",
        "case_hash",
        "title",
        "relationship_type",
        "relationship_duration",
        "upcoming_event_context",
        "initiator_id",
        "target_id",
        "invite_token",
        "invite_summary",
        "status",
        "current_round",
        "a_ready_to_close",
        "b_ready_to_close",
        "decline_reason",
        "created_at",
        "closed_at",
        "expires_at",
    }
    assert set(tables["rounds"].c.keys()) == {
        "id",
        "case_id",
        "round_number",
        "status",
        "created_at",
    }
    assert set(tables["private_submissions"].c.keys()) == {
        "id",
        "round_id",
        "author_id",
        "raw_story",
        "core_emotion",
        "conflict_style",
        "desired_outcome",
        "submitted_at",
    }
    assert set(tables["reports"].c.keys()) == {
        "id",
        "round_id",
        "report_json",
        "toxicity_flag",
        "created_at",
    }
    assert set(tables["closing_notes"].c.keys()) == {
        "id",
        "case_id",
        "author_id",
        "message",
        "created_at",
    }

    # Key column types & nullability
    users = tables["users"]
    assert isinstance(users.c.id.type, UUID)
    assert isinstance(users.c.name.type, String) and users.c.name.type.length == 100
    assert isinstance(users.c.email.type, String) and users.c.email.type.length == 255
    assert isinstance(users.c.phone.type, String) and users.c.phone.type.length == 20
    assert isinstance(users.c.gender.type, String) and users.c.gender.type.length == 30
    assert isinstance(users.c.created_at.type, DateTime) and users.c.created_at.type.timezone
    assert users.c.name.nullable is False
    assert users.c.email.nullable is True
    assert users.c.phone.nullable is True
    assert users.c.gender.nullable is True

    otp_codes = tables["otp_codes"]
    assert isinstance(otp_codes.c.code_hash.type, Text)
    assert isinstance(otp_codes.c.used.type, Boolean)
    assert otp_codes.c.expires_at.nullable is False
    assert otp_codes.c.contact.nullable is False

    cases = tables["cases"]
    assert isinstance(cases.c.case_hash.type, String) and cases.c.case_hash.type.length == 16
    assert isinstance(cases.c.title.type, String) and cases.c.title.type.length == 150
    assert isinstance(cases.c.invite_token.type, String) and cases.c.invite_token.type.length == 64
    assert isinstance(cases.c.status.type, String) and cases.c.status.type.length == 40
    assert isinstance(cases.c.current_round.type, Integer)
    assert isinstance(cases.c.a_ready_to_close.type, Boolean)
    assert isinstance(cases.c.b_ready_to_close.type, Boolean)
    assert cases.c.target_id.nullable is True
    assert cases.c.expires_at.nullable is True
    assert cases.c.closed_at.nullable is True

    reports = tables["reports"]
    assert isinstance(reports.c.report_json.type, JSONB)
    assert isinstance(reports.c.toxicity_flag.type, String) and reports.c.toxicity_flag.type.length == 20

    # Constraints
    check_contact = _named_constraint(users, CheckConstraint, "check_contact_present")
    assert check_contact is not None
    assert "email IS NOT NULL OR phone IS NOT NULL" in str(check_contact.sqltext)

    assert ("email",) in _unique_column_sets(users)
    assert ("phone",) in _unique_column_sets(users)
    assert ("case_hash",) in _unique_column_sets(cases)
    assert ("invite_token",) in _unique_column_sets(cases)
    assert ("round_id",) in _unique_column_sets(reports)

    unique_case_round = _named_constraint(
        tables["rounds"], UniqueConstraint, "unique_case_round"
    )
    assert unique_case_round is not None
    assert [col.name for col in unique_case_round.columns] == ["case_id", "round_number"]

    unique_round_author = _named_constraint(
        tables["private_submissions"], UniqueConstraint, "unique_round_author"
    )
    assert unique_round_author is not None
    assert [col.name for col in unique_round_author.columns] == ["round_id", "author_id"]

    # Foreign keys & ON DELETE CASCADE
    def fk_ondelete(table_name: str, column_name: str) -> tuple[str, str | None]:
        fks = list(tables[table_name].c[column_name].foreign_keys)
        assert len(fks) == 1
        return fks[0].target_fullname, fks[0].ondelete

    assert fk_ondelete("cases", "initiator_id") == ("users.id", None)
    assert fk_ondelete("cases", "target_id") == ("users.id", None)
    assert fk_ondelete("rounds", "case_id") == ("cases.id", "CASCADE")
    assert fk_ondelete("private_submissions", "round_id") == ("rounds.id", "CASCADE")
    assert fk_ondelete("private_submissions", "author_id") == ("users.id", None)
    assert fk_ondelete("reports", "round_id") == ("rounds.id", "CASCADE")
    assert fk_ondelete("closing_notes", "case_id") == ("cases.id", "CASCADE")
    assert fk_ondelete("closing_notes", "author_id") == ("users.id", None)

    # All 5 recommended indexes
    all_indexes = {
        idx.name: (table_name, [col.name for col in idx.columns])
        for table_name, table in tables.items()
        for idx in table.indexes
    }
    for idx_name, expected in EXPECTED_INDEXES.items():
        assert all_indexes.get(idx_name) == expected


def test_alembic_single_head_and_offline_sql() -> None:
    config = Config(str(ALEMBIC_INI))
    config.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    script = ScriptDirectory.from_config(config)
    assert script.get_heads() == ["0001_initial_schema"]

    upgrade_res = _run_alembic("upgrade", "head", "--sql")
    assert upgrade_res.returncode == 0, upgrade_res.stderr
    upgrade_sql = upgrade_res.stdout

    for table_name in EXPECTED_TABLES:
        assert f"CREATE TABLE {table_name} (" in upgrade_sql

    for constraint_name in (
        "check_contact_present",
        "unique_case_round",
        "unique_round_author",
        "uq_users_email",
        "uq_users_phone",
        "uq_cases_case_hash",
        "uq_cases_invite_token",
        "uq_reports_round_id",
    ):
        assert constraint_name in upgrade_sql

    assert upgrade_sql.count("ON DELETE CASCADE") == 4
    assert "gen_random_uuid()" in upgrade_sql
    assert "JSONB" in upgrade_sql
    assert "TIMESTAMP WITH TIME ZONE" in upgrade_sql

    for idx_name in EXPECTED_INDEXES:
        assert f"CREATE INDEX {idx_name} " in upgrade_sql

    downgrade_res = _run_alembic("downgrade", "0001_initial_schema:base", "--sql")
    assert downgrade_res.returncode == 0, downgrade_res.stderr
    downgrade_sql = downgrade_res.stdout
    for table_name in EXPECTED_TABLES:
        assert f"DROP TABLE {table_name}" in downgrade_sql


def _get_live_db_url() -> str | None:
    return os.environ.get("DATABASE_URL")


@pytest_asyncio.fixture
async def live_db_url() -> str:
    db_url = _get_live_db_url()
    if not db_url:
        pytest.skip("DATABASE_URL is not set; skipping live PostgreSQL tests.")

    engine = create_async_engine(db_url, poolclass=pool.NullPool)
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except (OSError, TimeoutError, asyncpg.PostgresError, SQLAlchemyError) as exc:
        pytest.skip(f"PostgreSQL is unreachable ({exc}); skipping live DB tests.")
    finally:
        await engine.dispose()

    return db_url


@pytest_asyncio.fixture
async def migrated_engine(live_db_url: str) -> AsyncGenerator[AsyncEngine, None]:
    upgrade = _run_alembic("upgrade", "head", db_url=live_db_url)
    assert upgrade.returncode == 0, upgrade.stderr

    engine = create_async_engine(live_db_url, poolclass=pool.NullPool)
    try:
        yield engine
    finally:
        await engine.dispose()
        downgrade = _run_alembic("downgrade", "base", db_url=live_db_url)
        assert downgrade.returncode == 0, downgrade.stderr


def _new_case_kwargs(initiator_id: uuid.UUID, suffix: str) -> dict:
    return {
        "case_hash": f"PM-{suffix[:6].upper()}",
        "title": "Test Conflict",
        "relationship_type": "friend",
        "initiator_id": initiator_id,
        "invite_token": f"tok_{suffix}",
    }


@pytest.mark.asyncio
async def test_live_migration_round_trip(live_db_url: str) -> None:
    down_init = _run_alembic("downgrade", "base", db_url=live_db_url)
    assert down_init.returncode == 0, down_init.stderr

    up = _run_alembic("upgrade", "head", db_url=live_db_url)
    assert up.returncode == 0, up.stderr

    engine = create_async_engine(live_db_url, poolclass=pool.NullPool)
    try:
        async with engine.connect() as conn:

            def inspect_schema(sync_conn):
                inspector = inspect(sync_conn)
                tables = set(inspector.get_table_names())
                indexes = {
                    idx["name"]: (tbl, idx["column_names"])
                    for tbl in EXPECTED_TABLES
                    if tbl in tables
                    for idx in inspector.get_indexes(tbl)
                }
                return tables, indexes

            tables, indexes = await conn.run_sync(inspect_schema)
            assert EXPECTED_TABLES.issubset(tables)
            for idx_name, expected in EXPECTED_INDEXES.items():
                assert indexes.get(idx_name) == expected
    finally:
        await engine.dispose()

    down = _run_alembic("downgrade", "base", db_url=live_db_url)
    assert down.returncode == 0, down.stderr

    engine = create_async_engine(live_db_url, poolclass=pool.NullPool)
    try:
        async with engine.connect() as conn:
            remaining = await conn.run_sync(lambda c: set(inspect(c).get_table_names()))
            assert EXPECTED_TABLES.isdisjoint(remaining)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_live_check_contact_present(migrated_engine: AsyncEngine) -> None:
    _Base, models = _import_models()
    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)

    async with session_factory() as session:
        session.add(models.User(name="No Contact", email=None, phone=None))
        with pytest.raises(IntegrityError):
            await session.flush()
        await session.rollback()

        token = uuid.uuid4().hex[:8]
        email_user = models.User(
            name="Email Only", email=f"email_{token}@example.com", phone=None
        )
        phone_user = models.User(
            name="Phone Only", email=None, phone=f"+1555{int(token[:7], 16) % 10000000:07d}"
        )
        session.add_all([email_user, phone_user])
        await session.flush()
        assert email_user.id is not None
        assert phone_user.id is not None
        await session.rollback()


@pytest.mark.asyncio
async def test_live_uniqueness_constraints(migrated_engine: AsyncEngine) -> None:
    _Base, models = _import_models()
    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    suffix = uuid.uuid4().hex[:8]

    async with session_factory() as session:
        initiator = models.User(name="Alice", email=f"a_{suffix}@example.com")
        target = models.User(name="Bob", email=f"b_{suffix}@example.com")
        session.add_all([initiator, target])
        await session.flush()

        case = models.Case(**_new_case_kwargs(initiator.id, suffix))
        session.add(case)
        await session.flush()

        rnd = models.Round(case_id=case.id, round_number=1)
        session.add(rnd)
        await session.flush()

        sub = models.PrivateSubmission(
            round_id=rnd.id, author_id=initiator.id, raw_story="My side."
        )
        report = models.Report(round_id=rnd.id, report_json={"core_bridge": "ok"})
        session.add_all([sub, report])
        await session.commit()

    # Duplicate email
    async with session_factory() as session:
        session.add(models.User(name="Dup Email", email=f"a_{suffix}@example.com"))
        with pytest.raises(IntegrityError):
            await session.flush()
        await session.rollback()

    # Duplicate case_hash
    async with session_factory() as session:
        session.add(
            models.Case(
                case_hash=f"PM-{suffix[:6].upper()}",
                title="Dup Hash",
                relationship_type="friend",
                initiator_id=initiator.id,
                invite_token=f"other_{suffix}",
            )
        )
        with pytest.raises(IntegrityError):
            await session.flush()
        await session.rollback()

    # Duplicate invite_token
    async with session_factory() as session:
        session.add(
            models.Case(
                case_hash=f"PM-{(suffix[:5] + 'Z').upper()}",
                title="Dup Token",
                relationship_type="friend",
                initiator_id=initiator.id,
                invite_token=f"tok_{suffix}",
            )
        )
        with pytest.raises(IntegrityError):
            await session.flush()
        await session.rollback()

    # Duplicate (case_id, round_number)
    async with session_factory() as session:
        session.add(models.Round(case_id=case.id, round_number=1))
        with pytest.raises(IntegrityError):
            await session.flush()
        await session.rollback()

    # Duplicate (round_id, author_id)
    async with session_factory() as session:
        session.add(
            models.PrivateSubmission(
                round_id=rnd.id, author_id=initiator.id, raw_story="Duplicate."
            )
        )
        with pytest.raises(IntegrityError):
            await session.flush()
        await session.rollback()

    # Duplicate reports.round_id
    async with session_factory() as session:
        session.add(models.Report(round_id=rnd.id, report_json={"core_bridge": "dup"}))
        with pytest.raises(IntegrityError):
            await session.flush()
        await session.rollback()


@pytest.mark.asyncio
async def test_live_case_delete_cascades(migrated_engine: AsyncEngine) -> None:
    _Base, models = _import_models()
    session_factory: async_sessionmaker[AsyncSession] = async_sessionmaker(
        migrated_engine, expire_on_commit=False
    )
    suffix = uuid.uuid4().hex[:8]

    async with session_factory() as session:
        initiator = models.User(name="Alice", email=f"ca_{suffix}@example.com")
        target = models.User(name="Bob", email=f"cb_{suffix}@example.com")
        session.add_all([initiator, target])
        await session.flush()

        case = models.Case(
            **_new_case_kwargs(initiator.id, suffix),
            target_id=target.id,
            expires_at=datetime.now(UTC) + timedelta(hours=24),
        )
        session.add(case)
        await session.flush()

        rnd = models.Round(case_id=case.id, round_number=1)
        session.add(rnd)
        await session.flush()

        session.add_all(
            [
                models.PrivateSubmission(
                    round_id=rnd.id, author_id=initiator.id, raw_story="A story"
                ),
                models.PrivateSubmission(
                    round_id=rnd.id, author_id=target.id, raw_story="B story"
                ),
                models.Report(round_id=rnd.id, report_json={"core_bridge": "bridge"}),
                models.ClosingNote(
                    case_id=case.id, author_id=initiator.id, message="Thanks"
                ),
            ]
        )
        await session.commit()
        case_id = case.id
        round_id = rnd.id
        initiator_id = initiator.id
        target_id = target.id

    async with session_factory() as session:
        await session.execute(
            text("DELETE FROM cases WHERE id = :case_id"), {"case_id": case_id}
        )
        await session.commit()

    async with session_factory() as session:
        assert (
            await session.execute(
                select(models.Round).where(models.Round.case_id == case_id)
            )
        ).scalars().all() == []
        assert (
            await session.execute(
                select(models.PrivateSubmission).where(
                    models.PrivateSubmission.round_id == round_id
                )
            )
        ).scalars().all() == []
        assert (
            await session.execute(
                select(models.Report).where(models.Report.round_id == round_id)
            )
        ).scalars().all() == []
        assert (
            await session.execute(
                select(models.ClosingNote).where(models.ClosingNote.case_id == case_id)
            )
        ).scalars().all() == []
        # Users must remain intact.
        remaining_users = (
            await session.execute(
                select(models.User.id).where(
                    models.User.id.in_([initiator_id, target_id])
                )
            )
        ).scalars().all()
        assert set(remaining_users) == {initiator_id, target_id}
