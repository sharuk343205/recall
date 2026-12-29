"""
Configuration management using pydantic-settings.
Loads from environment variables and .env file.
"""
from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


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

    # App
    ENV: str = "development"

    @field_validator("API_KEY")
    @classmethod
    def _plain_api_key(cls, v: str) -> str:
        # The key travels in an HTTP header, where browsers mangle anything else.
        v = v.strip()
        if not (v.isascii() and v.isprintable()):
            raise ValueError("API_KEY may only contain plain letters, digits and symbols")
        return v

    @property
    def allowed_origins(self) -> list[str]:
        return [o.strip() for o in self.ALLOWED_ORIGINS.split(",") if o.strip()]
    
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",  # settings that were removed may still be in someone's .env
    )


# Global settings instance
settings = Settings()
