"""Application settings.

Precedence (highest first): explicit kwargs > environment variables > backend/.env > secrets.txt > defaults.
`secrets.txt` lives at the repository root and uses `KEY= value` lines.
"""

from __future__ import annotations

from collections.abc import Iterable
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import AliasChoices, Field, SecretStr
from pydantic.fields import FieldInfo
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent
DEFAULT_SECRETS_FILE = REPO_ROOT / "secrets.txt"

# Keys in secrets.txt whose names differ from the setting they feed.
SECRET_KEY_ALIASES = {
    "DEEPGRAM_API_KEY_STT": "DEEPGRAM_API_KEY",
    "ELEVEN_API_KEY_TTS": "ELEVEN_API_KEY",
}

# secrets.txt keys the application itself never reads: the Grafana Cloud values are copied into the Alloy collector's
# Secrets Manager secret by voice-ai-infrastructure/scripts/populate_secrets.py, and POSTGRESS_DB_CONNECTION_STRING may
# hold an external database URL for manual use. The check that every secrets.txt key loads into a setting skips them.
OPERATOR_ONLY_KEYS = frozenset(
    {
        "POSTGRESS_DB_CONNECTION_STRING",
        "GRAFANA_CLOUD_OTLP_ENDPOINT",
        "GRAFANA_CLOUD_INSTANCE_ID",
        "GRAFANA_CLOUD_API_TOKEN",
    }
)

# Secrets/settings each process must have set safely in production (see Settings.production_problems).
API_NEEDS = ("jwt_secret", "internal_api_token", "cors_origins")
VOICE_NEEDS = ("internal_api_token",)  # authenticates the voice worker to the API's /internal endpoints

SUPPORTED_LANGUAGES: dict[str, str] = {
    "de": "German",
    "en": "English",
    "es": "Spanish",
    "fr": "French",
    "it": "Italian",
    "hi": "Hindi",
    "pt": "Portuguese",
    "nl": "Dutch",
    "ru": "Russian",
    "ja": "Japanese",
}


def parse_secrets_file(path: Path) -> dict[str, str]:
    """Parse `KEY= value` lines; whitespace is trimmed. Anything whose left side is not a plain name is ignored: blank
    lines, `#` comments, prose, and `export NAME=…`. (Those are shell snippets pasted from a provider's setup page:
    prose taken as a key would end up in error messages, OTEL_* variables would send local telemetry to production.)"""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key.isidentifier():
            values[SECRET_KEY_ALIASES.get(key, key)] = value
    return values


class SecretsFileSource(PydanticBaseSettingsSource):
    def __init__(self, settings_cls: type[BaseSettings], path: Path):
        super().__init__(settings_cls)
        self._values = {k.lower(): v for k, v in parse_secrets_file(path).items()}

    def get_field_value(self, field: FieldInfo, field_name: str) -> tuple[Any, str, bool]:
        return self._values.get(field_name), field_name, False

    def __call__(self) -> dict[str, Any]:
        return {name: self._values[name] for name in self.settings_cls.model_fields if name in self._values}


def _replace_scheme_and_query(url: str, scheme: str, transform_query) -> str:
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query = transform_query(query)
    return urlunsplit((scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def to_async_database_url(url: str) -> str:
    """Normalise any Postgres URL (libpq-style `?sslmode=…&channel_binding=…`) for asyncpg.

    `sslmode=verify-full` becomes asyncpg's `ssl=verify-full`; both drivers read the CA bundle from PGSSLROOTCERT
    (the image sets it to the Amazon RDS bundle)."""

    def fix(query: dict[str, str]) -> dict[str, str]:
        sslmode = query.pop("sslmode", None)
        query.pop("channel_binding", None)  # libpq-only option; asyncpg rejects it
        if sslmode and sslmode != "disable" and "ssl" not in query:
            query["ssl"] = "require" if sslmode in ("require", "prefer", "allow") else sslmode
        return query

    return _replace_scheme_and_query(url, "postgresql+asyncpg", fix)


def to_sync_database_url(url: str) -> str:
    """Normalise any Postgres URL for psycopg 3 (libpq understands sslmode/channel_binding natively)."""

    def fix(query: dict[str, str]) -> dict[str, str]:
        ssl = query.pop("ssl", None)
        if ssl and "sslmode" not in query:
            query["sslmode"] = ssl
        return query

    return _replace_scheme_and_query(url, "postgresql+psycopg", fix)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BACKEND_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_env: Literal["development", "test", "production"] = "development"
    # Immutable release identifier of the running image (set by the Helm chart from the release manifest); reported by
    # /api/health and as the telemetry `service.version`, so a deployment gate can tell old pods from new ones.
    app_release: str | None = None

    # Infrastructure
    database_url: str = "postgresql://voiceai:voiceai@127.0.0.1:55432/voiceai"
    # Behind PgBouncer-style transaction poolers prepared statements must be off; RDS direct connections use "session".
    db_pooler_mode: Literal["session", "transaction"] = "session"
    # Connections per process: pool_size kept open + max_overflow on bursts. Budget them against the database's
    # max_connections across every replica and process (docs/aws/operations.md, "Database connection budget").
    db_pool_size: int = 5
    db_max_overflow: int = 10
    # redis:// locally; rediss:// (TLS, certificate verified) with an AUTH token on ElastiCache.
    redis_url: str = "redis://127.0.0.1:46379/0"
    celery_broker_url: str | None = None
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    public_api_base_url: str = "http://localhost:8000"
    internal_api_base_url: str = "http://localhost:8000"

    # Auth
    jwt_secret: SecretStr = SecretStr("dev-insecure-jwt-secret-change-me")
    access_token_ttl_min: int = 480
    internal_api_token: SecretStr = SecretStr("dev-internal-token")
    login_max_failures: int = 5
    login_window_s: int = 300

    # AWS S3. On EKS the keys stay unset: boto3's default credential chain then uses EKS Pod Identity (temporary,
    # workload-specific credentials). Static keys remain possible for local development only.
    aws_access_key_id: SecretStr | None = None
    aws_secret_access_key: SecretStr | None = None
    aws_region: str = "eu-central-1"
    s3_bucket_name: str | None = None
    s3_endpoint_url: str | None = None
    s3_key_prefix: str = "documents/"  # the IAM policy grants access to documents/* only
    max_upload_mb: int = 10

    # LiveKit / speech
    livekit_url: str | None = None
    livekit_api_key: SecretStr | None = None
    livekit_api_secret: SecretStr | None = None
    agent_name: str = "guptagu-receptionist"
    deepgram_api_key: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("deepgram_api_key", "deepgram_api_key_stt")
    )
    eleven_api_key: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("eleven_api_key", "eleven_api_key_tts")
    )
    eleven_voice_id: str | None = None

    # LLM / embeddings
    openai_api_key: SecretStr | None = None
    llm_provider: Literal["mock", "openai"] = "mock"
    llm_model: str = "gpt-6-luna"
    embedding_provider: Literal["mock", "openai"] = "openai"
    embedding_model: str = "text-embedding-3-small"
    embedding_dim: int = 1536
    voice_llm_provider: Literal["mock", "openai"] = "openai"
    voice_llm_model: str = "gpt-6-luna"
    # The chat completions API accepts function tools for this model only with "none".
    voice_llm_reasoning_effort: Literal["none", "minimal", "low", "medium"] = "none"
    # Prewarmed call processes per voice worker (~55 MB each when idle); LiveKit's production default is one per
    # visible CPU, which on a large shared host can exhaust a container's memory. More are spawned on demand.
    voice_idle_processes: int = 2
    # On SIGTERM the voice worker stops taking calls and waits this long for active calls to finish (LiveKit
    # AgentServer drain). Kubernetes' terminationGracePeriodSeconds must be larger (the Helm chart adds a margin).
    voice_drain_timeout_s: int = 1800
    rag_rerank: bool = False
    # Non-production demo data: at startup the API uploads the seeded demo businesses' bundled knowledge documents
    # (app/services/demo_documents.py). Refused in production.
    seed_demo_documents: bool = False

    # Realtime / handoff / workers
    presence_ttl_s: int = 45
    handoff_offer_timeout_s: int = 20  # ring time before the next receptionist is tried
    handoff_join_timeout_s: int = 45  # accepted, but not in the LiveKit room yet → next receptionist
    participant_rejoin_grace_s: int = 20  # a dropped customer/receptionist/agent may reconnect within this time
    call_max_duration_s: int = 4 * 3600  # must stay below the 6 h Redis routing-record TTL
    call_reaper_interval_s: int = 60
    call_start_limit_per_ip_per_minute: int = 10
    call_start_limit_global_per_minute: int = 60  # the client IP behind a proxy can be spoofed; bound the total too
    outbox_poll_interval_s: float = 1.0

    # Telemetry (OpenTelemetry). Unset endpoint = telemetry off (tests, laptops without the otel-lgtm container).
    # Locally: http://127.0.0.1:4318 (grafana/otel-lgtm); on EKS: the environment's Alloy service
    # (http://voiceai-alloy.<namespace>.svc.cluster.local:4318, set by the Helm chart).
    otel_exporter_otlp_endpoint: str | None = None
    otel_exporter_otlp_headers: str | None = None  # "k=v,k2=v2"; only when sending to Grafana Cloud directly
    otel_service_name: str | None = None  # overrides the default voiceai-<api|voice|ingestion|dispatcher>
    otel_traces_sampler_arg: float = 1.0  # parent-based ratio of root traces kept (1.0 = everything)
    otel_metric_export_interval_s: int = 15
    deployment_environment: str | None = None  # resource attribute; defaults to APP_ENV
    # The Python services never hold Grafana Cloud credentials: only the Alloy collector does (Secrets Manager → ESO).
    # Grafana itself, for infra/grafana/alerts.py only (reads them on its own; never a cluster secret).
    grafana_url: str | None = None  # https://<stack>.grafana.net
    grafana_service_account_token: SecretStr | None = None

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        import os

        secrets_path = Path(os.environ.get("SECRETS_FILE", DEFAULT_SECRETS_FILE))
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            SecretsFileSource(settings_cls, secrets_path),
        )

    @property
    def async_database_url(self) -> str:
        return to_async_database_url(self.database_url)

    @property
    def sync_database_url(self) -> str:
        return to_sync_database_url(self.database_url)

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def broker_url(self) -> str:
        return self.celery_broker_url or self.redis_url

    def secret(self, name: str) -> str | None:
        value = getattr(self, name)
        return value.get_secret_value() if value is not None else None

    def production_problems(self, needs: Iterable[str] = API_NEEDS) -> list[str]:
        """Configuration that is acceptable for local development but unsafe in production.

        `needs` limits the check to the settings the calling process uses, so workers are not handed secrets
        (e.g. the JWT signing key) only to pass it.
        """
        if self.app_env != "production":
            return []
        needs = set(needs)
        problems = []
        jwt = self.secret("jwt_secret") or ""
        if "jwt_secret" in needs and (jwt in INSECURE_DEFAULTS or len(jwt) < 32):
            problems.append("JWT_SECRET must be set to a random value of at least 32 characters")
        token = self.secret("internal_api_token") or ""
        if "internal_api_token" in needs and (token in INSECURE_DEFAULTS or len(token) < 24):
            problems.append("INTERNAL_API_TOKEN must be set to a random value of at least 24 characters")
        if "cors_origins" in needs and ("*" in self.cors_origin_list or not self.cors_origin_list):
            problems.append("CORS_ORIGINS must list the frontend origin(s) explicitly (no '*')")
        if self.seed_demo_documents and (self.deployment_environment or "").lower() in ("production", "prod"):
            problems.append("SEED_DEMO_DOCUMENTS must stay off in production (demo accounts have published passwords)")
        return problems

    def assert_production_ready(self, needs: Iterable[str] = API_NEEDS) -> None:
        problems = self.production_problems(needs)
        if problems:
            raise RuntimeError("Refusing to start with insecure production settings:\n- " + "\n- ".join(problems))


INSECURE_DEFAULTS = {"dev-insecure-jwt-secret-change-me", "dev-internal-token", "changeme", ""}


@lru_cache
def get_settings() -> Settings:
    return Settings()
