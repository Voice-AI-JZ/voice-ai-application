from __future__ import annotations

from pathlib import Path

import pytest

from app.config import (
    DEFAULT_SECRETS_FILE,
    OPERATOR_ONLY_KEYS,
    Settings,
    parse_secrets_file,
    to_async_database_url,
    to_sync_database_url,
)


@pytest.fixture
def secrets_file(tmp_path: Path) -> Path:
    path = tmp_path / "secrets.txt"
    path.write_text(
        "# comment line\n"
        "OPENAI_API_KEY= sk-test-123  \n"
        "\n"
        "DEEPGRAM_API_KEY_STT= dg-key\n"
        "ELEVEN_API_KEY_TTS=el-key\n"
        "AWS_REGION= ap-south-1\n"
        "S3_BUCKET_NAME= my-bucket\n",
        encoding="utf-8",
    )
    return path


def test_parse_secrets_file_trims_whitespace_and_skips_comments(secrets_file: Path) -> None:
    values = parse_secrets_file(secrets_file)
    assert values["OPENAI_API_KEY"] == "sk-test-123"
    assert values["AWS_REGION"] == "ap-south-1"
    assert not any(k.startswith("#") for k in values)


def test_aliases_map_to_canonical_names(secrets_file: Path) -> None:
    values = parse_secrets_file(secrets_file)
    assert values["DEEPGRAM_API_KEY"] == "dg-key"
    assert values["ELEVEN_API_KEY"] == "el-key"


def test_settings_read_secrets_file_and_env_overrides(secrets_file: Path, monkeypatch) -> None:
    monkeypatch.setenv("SECRETS_FILE", str(secrets_file))
    monkeypatch.setenv("S3_BUCKET_NAME", "from-env")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("AWS_REGION", raising=False)
    settings = Settings()
    assert settings.secret("openai_api_key") == "sk-test-123"
    assert settings.secret("deepgram_api_key") == "dg-key"
    assert settings.secret("eleven_api_key") == "el-key"
    assert settings.aws_region == "ap-south-1"
    assert settings.s3_bucket_name == "from-env"  # environment wins over the file


def test_secret_values_not_in_repr(secrets_file: Path, monkeypatch) -> None:
    monkeypatch.setenv("SECRETS_FILE", str(secrets_file))
    settings = Settings()
    assert "sk-test-123" not in repr(settings)
    assert "dg-key" not in repr(settings)


def test_real_secrets_file_keys_all_load() -> None:
    """AC-00.5: every key in the repository's secrets.txt is picked up (values are not printed)."""
    if not DEFAULT_SECRETS_FILE.is_file():
        pytest.skip("secrets.txt not present")
    keys = parse_secrets_file(DEFAULT_SECRETS_FILE)
    settings = Settings()
    for key in keys:
        if key in OPERATOR_ONLY_KEYS:  # read by deployment tooling, not by the application
            continue
        value = getattr(settings, key.lower())
        assert value is not None, key


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("postgresql://u:p@localhost:5432/db", "postgresql+asyncpg://u:p@localhost:5432/db"),
        ("postgres://u:p@h/db", "postgresql+asyncpg://u:p@h/db"),
        (
            "postgresql://u:p@db-1.example.internal/db?sslmode=require&channel_binding=require",
            "postgresql+asyncpg://u:p@db-1.example.internal/db?ssl=require",
        ),
        ("postgresql+psycopg://u:p@h/db?sslmode=disable", "postgresql+asyncpg://u:p@h/db"),
    ],
)
def test_async_database_url(url: str, expected: str) -> None:
    assert to_async_database_url(url) == expected


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("postgresql://u:p@localhost:5432/db", "postgresql+psycopg://u:p@localhost:5432/db"),
        (
            "postgresql://u:p@db-1.example.internal/db?sslmode=require&channel_binding=require",
            "postgresql+psycopg://u:p@db-1.example.internal/db?sslmode=require&channel_binding=require",
        ),
        ("postgresql+asyncpg://u:p@h/db?ssl=require", "postgresql+psycopg://u:p@h/db?sslmode=require"),
    ],
)
def test_sync_database_url(url: str, expected: str) -> None:
    assert to_sync_database_url(url) == expected
