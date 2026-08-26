from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

try:
    from dotenv import load_dotenv
except Exception:  # pragma: no cover
    load_dotenv = None


@dataclass(frozen=True)
class Settings:
    mongodb_url: str | None = None
    openai_api_key: str | None = None
    openai_model: str = "gpt-5-nano"
    classification_backend: str = "local"
    local_classifier_model: Path = Path("models/name-classifier")
    local_classifier_device: str = "auto"
    x_session: str | None = None
    embedding_enabled: bool = True
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    headless: bool = True
    data_dir: Path = Path("data/influencers")
    public_web_num_queries: int = 6
    x_topic_query_count: int = 6
    x_authors_per_query: int = 20
    x_max_scrolls_per_query: int = 8
    public_candidates_per_article: int = 40
    embedding_batch_size: int = 32
    company_summary: str | None = None
    minimum_followers: int = 10_000
    minimum_relevance_score: float = 0.20
    good_hybrid_relevance_threshold: float = 0.45
    profile_refresh_after_hours: int = 24
    enable_snowball: bool = False
    following_max_scrolls: int = 8
    sqs_endpoint_url: str = "http://localhost:4566"
    sqs_queue_name: str | None = None
    sqs_visibility_timeout_seconds: int = 180
    sqs_receive_batch_size: int = 10
    sqs_receive_wait_time_seconds: int = 2
    sqs_idle_poll_seconds: int = 5
    sqs_max_receive_count: int = 1
    playwright_concurrency: int = 1
    x_worker_lock_path: Path = Path("/tmp/x-influencer-discovery.x-worker.lock")
    x_fetch_log_dir: Path = Path("logs")
    x_access_failure_streak_limit: int = 5


def load_settings(env_file: str | None = None) -> Settings:
    if load_dotenv:
        load_dotenv(env_file or ".env")
    data_dir = Path(os.getenv("DATA_DIR", "data/influencers"))
    def _integer(name: str, default: int, *, minimum: int = 1) -> int:
        value = int(os.getenv(name, str(default)))
        if value < minimum:
            raise ValueError(f"{name} must be at least {minimum}")
        return value

    def _score(name: str, default: float) -> float:
        value = float(os.getenv(name, str(default)))
        if not 0 <= value <= 1:
            raise ValueError(f"{name} must be between 0 and 1")
        return value

    playwright_concurrency = _integer("PLAYWRIGHT_CONCURRENCY", 1)
    if playwright_concurrency != 1:
        raise ValueError("PLAYWRIGHT_CONCURRENCY must be exactly 1")

    sqs_receive_batch_size = _integer("SQS_RECEIVE_BATCH_SIZE", 10, minimum=1)
    if sqs_receive_batch_size > 10:
        raise ValueError("SQS_RECEIVE_BATCH_SIZE must be at most 10")
    sqs_receive_wait_time_seconds = _integer("SQS_RECEIVE_WAIT_TIME_SECONDS", 2, minimum=0)
    if sqs_receive_wait_time_seconds > 20:
        raise ValueError("SQS_RECEIVE_WAIT_TIME_SECONDS must be at most 20")
    sqs_idle_poll_seconds = _integer("SQS_IDLE_POLL_SECONDS", 5, minimum=1)
    if sqs_idle_poll_seconds > 60:
        raise ValueError("SQS_IDLE_POLL_SECONDS must be at most 60")
    x_access_failure_streak_limit = _integer("X_ACCESS_FAILURE_STREAK_LIMIT", 5)
    if x_access_failure_streak_limit > sqs_receive_batch_size:
        raise ValueError("X_ACCESS_FAILURE_STREAK_LIMIT must not exceed SQS_RECEIVE_BATCH_SIZE")

    return Settings(
        mongodb_url=os.getenv("MongoDB_URL") or os.getenv("MONGODB_URL") or None,
        openai_api_key=os.getenv("OPENAI_API") or os.getenv("OPENAI_API_KEY") or None,
        openai_model=os.getenv("OPENAI_MODEL", "gpt-5-nano"),
        classification_backend=os.getenv("CLASSIFICATION_BACKEND", "local").lower(),
        local_classifier_model=Path(os.getenv("LOCAL_CLASSIFIER_MODEL", "models/name-classifier")),
        local_classifier_device=os.getenv("LOCAL_CLASSIFIER_DEVICE", "auto"),
        x_session=os.getenv("X_browser_session") or os.getenv("X_BROWSER_SESSION") or os.getenv("X_session") or os.getenv("X_SESSION") or None,
        embedding_enabled=os.getenv("EMBEDDING_ENABLED", "true").lower() != "false",
        embedding_model=os.getenv("EMBEDDING_MODEL", "sentence-transformers/all-MiniLM-L6-v2"),
        headless=os.getenv("HEADLESS", "true").lower() != "false",
        data_dir=data_dir,
        company_summary=os.getenv("COMPANY_SUMMARY") or None,
        minimum_followers=_integer("MINIMUM_FOLLOWERS", 10_000),
        minimum_relevance_score=_score("MINIMUM_RELEVANCE_SCORE", 0.20),
        good_hybrid_relevance_threshold=_score("GOOD_HYBRID_RELEVANCE_THRESHOLD", 0.45),
        profile_refresh_after_hours=_integer("PROFILE_REFRESH_AFTER_HOURS", 24),
        enable_snowball=os.getenv("ENABLE_SNOWBALL", "false").lower() == "true",
        following_max_scrolls=_integer("FOLLOWING_MAX_SCROLLS", 8, minimum=0),
        sqs_endpoint_url=os.getenv("SQS_ENDPOINT_URL", "http://localhost:4566"),
        sqs_queue_name=os.getenv("SQS_QUEUE_NAME") or None,
        sqs_visibility_timeout_seconds=_integer("SQS_VISIBILITY_TIMEOUT_SECONDS", 180, minimum=60),
        sqs_receive_batch_size=sqs_receive_batch_size,
        sqs_receive_wait_time_seconds=sqs_receive_wait_time_seconds,
        sqs_idle_poll_seconds=sqs_idle_poll_seconds,
        sqs_max_receive_count=_fast_fail_receive_count(),
        playwright_concurrency=playwright_concurrency,
        x_worker_lock_path=Path(os.getenv("X_WORKER_LOCK_PATH", "/tmp/x-influencer-discovery.x-worker.lock")),
        x_fetch_log_dir=Path(os.getenv("X_FETCH_LOG_DIR", "logs")),
        x_access_failure_streak_limit=x_access_failure_streak_limit,
    )


def _fast_fail_receive_count() -> int:
    value = int(os.getenv("SQS_MAX_RECEIVE_COUNT", "1"))
    if value != 1:
        raise ValueError("SQS_MAX_RECEIVE_COUNT must be exactly 1 for the fast-fail delivery policy")
    return value
