import importlib
import re
from pathlib import Path
from typing import Self

import httpx
import pytest
from pydantic import ValidationError

from app.config import Settings, get_settings

BASE_ENV = {
    "DATABASE_URL": "postgresql+asyncpg://user:pass@localhost:5432/peace_maker_test",
    "JWT_SECRET": "test-jwt-secret",
    "OTP_SECRET": "test-otp-secret",
    "CLEANUP_SECRET": "test-cleanup-secret",
    "FRONTEND_URL": "http://localhost:5173",
    "CORS_ORIGINS": "http://localhost:5173, , https://peace-maker.example.com ",
}

REQUIRED_VARS = (
    "DATABASE_URL",
    "JWT_SECRET",
    "OTP_SECRET",
    "CLEANUP_SECRET",
    "FRONTEND_URL",
    "CORS_ORIGINS",
)


def _set_base_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key, value in BASE_ENV.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()


def _load_app(monkeypatch: pytest.MonkeyPatch):
    _set_base_env(monkeypatch)
    import app.main as main_module

    return importlib.reload(main_module).app


@pytest.mark.asyncio
async def test_health_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    app = _load_app(monkeypatch)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_config_validation_defaults_and_cors(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_base_env(monkeypatch)
    for optional_var in (
        "JWT_ALGORITHM",
        "JWT_EXPIRE_MINUTES",
        "OTP_EXPIRE_MINUTES",
        "AI_PROVIDER",
        "GEMINI_API_KEY",
        "GROQ_API_KEY",
        "ENV",
        "SMTP_HOST",
        "SMTP_PORT",
        "SMTP_USER",
        "SMTP_PASSWORD",
        "SMTP_FROM_EMAIL",
    ):
        monkeypatch.delenv(optional_var, raising=False)

    settings = Settings(_env_file=None)

    assert settings.JWT_ALGORITHM == "HS256"
    assert settings.JWT_EXPIRE_MINUTES == 60
    assert settings.OTP_EXPIRE_MINUTES == 10
    assert settings.AI_PROVIDER == "gemini"
    assert settings.GEMINI_API_KEY == ""
    assert settings.GROQ_API_KEY == ""
    assert settings.ENV == "development"
    assert settings.SMTP_HOST is None
    assert settings.SMTP_PORT is None
    assert settings.SMTP_USER is None
    assert settings.SMTP_PASSWORD is None
    assert settings.SMTP_FROM_EMAIL is None
    assert settings.cors_origins_list == [
        "http://localhost:5173",
        "https://peace-maker.example.com",
    ]


def test_config_validation_rejects_invalid_ai_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_base_env(monkeypatch)
    monkeypatch.setenv("AI_PROVIDER", "openai")

    with pytest.raises(ValidationError):
        Settings(_env_file=None)


@pytest.mark.parametrize("missing_var", REQUIRED_VARS)
def test_config_validation_requires_secrets(
    monkeypatch: pytest.MonkeyPatch, missing_var: str
) -> None:
    _set_base_env(monkeypatch)
    monkeypatch.delenv(missing_var, raising=False)

    with pytest.raises(ValidationError):
        Settings(_env_file=None)


@pytest.mark.asyncio
async def test_cors_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    app = _load_app(monkeypatch)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        allowed_resp = await client.options(
            "/api/health",
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "GET",
            },
        )
        disallowed_resp = await client.options(
            "/api/health",
            headers={
                "Origin": "https://disallowed.example.com",
                "Access-Control-Request-Method": "GET",
            },
        )

    assert allowed_resp.headers.get("access-control-allow-origin") == (
        "http://localhost:5173"
    )
    assert "access-control-allow-origin" not in disallowed_resp.headers


@pytest.mark.asyncio
async def test_get_db_lifecycle(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_base_env(monkeypatch)
    import app.database as database_module

    database_module = importlib.reload(database_module)

    events: list[str] = []

    class FakeSession:
        async def __aenter__(self) -> Self:
            events.append("enter")
            return self

        async def __aexit__(self, exc_type, exc, tb) -> bool:
            events.append("exit")
            return False

    monkeypatch.setattr(database_module, "AsyncSessionLocal", FakeSession)

    # Normal exit
    gen = database_module.get_db()
    session = await anext(gen)
    assert isinstance(session, FakeSession)
    with pytest.raises(StopAsyncIteration):
        await anext(gen)
    assert events == ["enter", "exit"]

    # Exception path
    events.clear()
    gen = database_module.get_db()
    session = await anext(gen)
    assert isinstance(session, FakeSession)
    with pytest.raises(RuntimeError, match="boom"):
        await gen.athrow(RuntimeError("boom"))
    assert events == ["enter", "exit"]


def test_no_scheduler_libraries() -> None:
    backend_dir = Path(__file__).resolve().parents[1]
    requirements_text = (backend_dir / "requirements.txt").read_text(encoding="utf-8")
    main_text = (backend_dir / "app" / "main.py").read_text(encoding="utf-8")

    forbidden = (
        "apscheduler",
        "celery",
        "dramatiq",
        "huey",
        "aiocron",
        "croniter",
        "rq",
        "schedule",
        "fastapi_utils.tasks",
    )
    for target_name, content in (
        ("requirements.txt", requirements_text.lower()),
        ("main.py", main_text.lower()),
    ):
        for lib in forbidden:
            assert re.search(rf"\b{re.escape(lib)}\b", content) is None, (
                f"Forbidden scheduler library '{lib}' found in {target_name}"
            )
