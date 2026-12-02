import logging
from uuid import uuid4

import pytest
from pydantic import SecretStr, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict
from psycopg import sql

from src.database.repository import VendorRepository
from src.database.connection import connect_database, connect_timeout_seconds, create_pool
from src.models.schemas import DocumentExtraction, VendorSubmissionInput
from src.settings import OpenRouterSettings, Settings
from src.utils.logger import account_fingerprint, log_run_event, mask_last_four


def test_missing_configuration(monkeypatch):
    for name in ("DATABASE_URL", "APP_HMAC_SECRET"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ValidationError, match="database_url") as exc:
        Settings(_env_file=None)
    assert "app_hmac_secret" in str(exc.value)


def test_invalid_pool_bounds_and_secret_redaction():
    with pytest.raises(ValidationError, match="Minimum database pool") as exc:
        Settings(database_url="postgresql://user:private-password@localhost/test",
                 app_hmac_secret="private-key", database_pool_min_size=3,
                 database_pool_max_size=2, _env_file=None)
    assert "private-password" not in str(exc.value)
    assert "private-key" not in str(exc.value)


def test_streamlit_root_secrets_load_from_environment(monkeypatch):
    values = {
        "DATABASE_URL": "postgresql://demo:secret@neon.example/demo?sslmode=require",
        "APP_HMAC_SECRET": "synthetic-hmac-secret",
        "OPENROUTER_API_KEY": "synthetic-openrouter-key",
        "OPENROUTER_MODEL": "provider/structured-model",
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)

    settings = Settings(_env_file=None)
    provider = OpenRouterSettings(_env_file=None)

    assert settings.database_url.get_secret_value() == values["DATABASE_URL"]
    assert settings.app_hmac_secret.get_secret_value() == values["APP_HMAC_SECRET"]
    assert provider.api_key.get_secret_value() == values["OPENROUTER_API_KEY"]
    assert provider.model == values["OPENROUTER_MODEL"]
    assert provider.configured


def test_neon_tls_parameters_are_preserved_by_pool():
    url = "postgresql://demo:secret@neon.example/demo?sslmode=require&channel_binding=require"
    settings = Settings(database_url=url, app_hmac_secret="synthetic", _env_file=None)
    pool = create_pool(settings)

    assert "sslmode=require" in pool.conninfo
    assert "channel_binding=require" in pool.conninfo
    assert settings.database_timeout_seconds == 30
    assert connect_timeout_seconds(settings) == 15
    assert pool.kwargs["connect_timeout"] == 15


def test_connect_database_uses_full_timeout(monkeypatch):
    captured = {}

    def fake_connect(*, conninfo, row_factory, connect_timeout):
        captured["conninfo"] = conninfo
        captured["row_factory"] = row_factory
        captured["connect_timeout"] = connect_timeout
        return "conn"

    monkeypatch.setattr("src.database.connection.psycopg.connect", fake_connect)
    settings = Settings(
        database_url="postgresql://demo:secret@neon.example/demo?sslmode=require",
        app_hmac_secret="synthetic",
        _env_file=None,
    )
    assert connect_database(settings) == "conn"
    assert captured["connect_timeout"] == 30
    assert captured["conninfo"] == settings.database_url.get_secret_value()


def test_masking_and_safe_log(caplog):
    raw = "000012345678"
    submission = VendorSubmissionInput(bank_account_number=raw)
    assert raw not in repr(submission)
    assert mask_last_four(raw) == "****5678"
    assert mask_last_four("1234") == "****"
    assert account_fingerprint(raw, SecretStr("one")) != account_fingerprint(raw, SecretStr("two"))
    run_id = uuid4()
    with caplog.at_level(logging.INFO):
        log_run_event(logging.getLogger("vendor_guard"), "RUN_STARTED", run_id)
    assert str(run_id) in caplog.text
    assert raw not in caplog.text


def test_extraction_rejects_invalid_confidence_and_extra_fields():
    with pytest.raises(ValidationError) as exc:
        DocumentExtraction(document_id=uuid4(), classified_type="UNKNOWN",
                           classification_confidence=1.5, unexpected="value")
    assert {error["loc"] for error in exc.value.errors()} == {
        ("classification_confidence",), ("unexpected",)
    }


class TestDatabaseConfig(BaseSettings):
    __test__ = False
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    test_database_url: SecretStr = SecretStr("")


def test_postgres_run_round_trip():
    url = TestDatabaseConfig().test_database_url
    if not url.get_secret_value().strip():
        pytest.skip("TEST_DATABASE_URL is not configured")
    settings = Settings(database_url=url, app_hmac_secret="synthetic", _env_file=None)
    with create_pool(settings) as pool:
        pool.wait(timeout=settings.database_timeout_seconds)
        with pool.connection() as conn:
            with conn.transaction(force_rollback=True):
                schema = sql.Identifier(f"test_{uuid4().hex}")
                conn.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
                conn.execute(sql.SQL("SET LOCAL search_path TO {}").format(schema))
                repo = VendorRepository(conn)
                repo.initialize_schema()
                repo.initialize_schema()
                submission_id, run_id = uuid4(), uuid4()
                repo.create_submission(
                    submission_id, legal_name="Synthetic Vendor",
                    normalized_legal_name="SYNTHETIC VENDOR", contact_name="Demo",
                    contact_email="demo@example.test", contact_phone="", gstin="", pan="",
                    bank_holder_name="", normalized_bank_holder_name="",
                    account_fingerprint=None, account_last4=None, ifsc="",
                )
                repo.create_run(run_id, submission_id, graph_version="1", policy_version="1")
                assert repo.get_run(run_id)["submission_id"] == submission_id
                repo.add_event(run_id, 2, "SECOND", "validation", "DONE")
                repo.add_event(run_id, 1, "FIRST", "initialize", "DONE")
                repo.add_event(run_id, 1, "DUPLICATE", "initialize", "DONE")
                assert [event["event_type"] for event in repo.list_events(run_id)] == [
                    "FIRST", "SECOND"
                ]
