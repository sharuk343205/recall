"""
Configuration management using pydantic-settings.
Loads from environment variables and .env file.
"""
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


MIN_ONLINE_KEY = 32


class Settings(BaseSettings):
    """Application settings loaded from environment."""
    
    # Database
    DATABASE_URL: str
    
    # OpenAI
    OPENAI_API_KEY: str
    
    # LLM models. Vendors retire models, so these live in config, not in code.
    # FAST: writing and checking questions. MAIN: everything else.
    LLM_MODEL_MAIN: str = "gpt-6-luna"
    LLM_MODEL_FAST: str = "gpt-6-luna"
    # The API accepts `temperature` only when effort is "none" (see core/llm.py).
    LLM_REASONING_EFFORT: str = "none"

    # Embedding
    EMBEDDING_MODEL: str = "text-embedding-3-small"
    EMBEDDING_DIMENSIONS: int = 1536

    # Search defaults
    SEARCH_DEFAULT_LIMIT: int = 5
    SEARCH_MIN_SIMILARITY: float = 0.25
    SEARCH_MAX_CONTEXT_TOKENS: int = 3000
    # Hybrid search: fuse vector + keyword (Postgres FTS) via Reciprocal Rank Fusion.
    SEARCH_HYBRID: bool = True
    SEARCH_CANDIDATE_POOL: int = 50   # candidates pulled per retriever before fusion
    SEARCH_RRF_K: int = 60            # RRF constant (standard default)

    # Reranking (optional — no-op unless COHERE_API_KEY is set)
    COHERE_API_KEY: str = ""
    COHERE_RERANK_MODEL: str = "rerank-v3.5"

    # Voice tutor: Deepgram listens and speaks, LLM_MODEL_MAIN thinks.
    DEEPGRAM_API_KEY: str = ""
    DEEPGRAM_ENABLED: bool = False
    MAX_VOICE_SESSION_MINUTES: int = 15
    MAX_VOICE_MINUTES_PER_DAY: int = 60
    TUTOR_LISTEN_MODEL: str = "flux-general-en"
    TUTOR_VOICE: str = "aura-2-thalia-en"

    # Read-aloud (Deepgram text-to-speech). Needs DEEPGRAM_API_KEY only;
    # it works even when the voice agent (DEEPGRAM_ENABLED) is off.
    TTS_MODEL: str = "aura-2-andromeda-en"

    # Daily limits on what costs money. 0 = no limit. An hour of voice tutoring uses about
    # 3 million AI tokens.
    MAX_AI_TOKENS_PER_DAY: int = 5_000_000
    MAX_SPOKEN_CHARS_PER_DAY: int = 50_000   # read-aloud

    # Push Notifications (VAPID)
    VAPID_PRIVATE_KEY: str = ""
    VAPID_PUBLIC_KEY: str = ""
    VAPID_SUBJECT: str = "mailto:admin@recall.local"

    # Authentication (single-user MVP)
    API_KEY: str = ""  # If empty, auth is disabled (development mode)

    # Your time zone, e.g. "Europe/London". Decides when a day starts for streaks,
    # reflections and the nightly tidy-up. Empty = the database server's time zone.
    TIMEZONE: str = ""

    # Web addresses the browser UI may call this API from, comma-separated.
    ALLOWED_ORIGINS: str = "http://localhost:3000,http://localhost:3001"

    # Apply database migrations and run the background worker (retries, reminders,
    # nightly tidy-up) when the API starts.
    MIGRATE_ON_START: bool = True
    BACKGROUND_JOBS: bool = True

    # "production" = reachable from the internet: a strong API_KEY is then required.
    ENV: str = "development"
    RENDER: str = ""  # set by the host Render itself

    @field_validator("API_KEY")
    @classmethod
    def _plain_api_key(cls, v: str) -> str:
        # The key travels in an HTTP header, where browsers mangle anything else.
        v = v.strip()
        if not (v.isascii() and v.isprintable()):
            raise ValueError("API_KEY may only contain plain letters, digits and symbols")
        return v

    @field_validator("DATABASE_URL")
    @classmethod
    def _direct_database_url(cls, v: str) -> str:
        """Accept Neon's address as copied: asyncpg rejects channel_binding, and migrations need the direct host."""
        parts = urlsplit(v.strip())
        if not (parts.hostname or "").endswith(".neon.tech"):
            return v.strip()
        query = urlencode([(k, x) for k, x in parse_qsl(parts.query) if k != "channel_binding"])
        login, at, host = parts.netloc.rpartition("@")
        return urlunsplit(parts._replace(netloc=login + at + host.replace("-pooler.", ".", 1), query=query))

    @property
    def online(self) -> bool:
        return self.ENV == "production" or bool(self.RENDER)

    @model_validator(mode="after")
    def _safe_when_online(self):
        """Better not to start than to be open to everyone."""
        if self.online:
            if len(self.API_KEY) < MIN_ONLINE_KEY:
                raise ValueError(f"Online, API_KEY must be a random password of at least {MIN_ONLINE_KEY} characters")
            if not self.allowed_origins or not all(o.startswith("https://") and "*" not in o for o in self.allowed_origins):
                raise ValueError("Online, ALLOWED_ORIGINS must be the https:// address of the web page")
        return self

    @property
    def allowed_origins(self) -> list[str]:
        return [o.strip().rstrip("/") for o in self.ALLOWED_ORIGINS.split(",") if o.strip()]
    
    model_config = SettingsConfigDict(
        hide_input_in_errors=True,  # errors end up in logs; settings hold secrets
        
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",  # settings that were removed may still be in someone's .env
    )


# Global settings instance
settings = Settings()
