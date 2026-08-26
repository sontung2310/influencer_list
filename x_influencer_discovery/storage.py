from __future__ import annotations

import json
import logging
import re
from copy import deepcopy
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .queueing import normalize_profile_url

logger = logging.getLogger(__name__)


class CompanyCandidateStore:
    """Current-state candidate persistence for one company collection only."""

    def __init__(self, collection: Any):
        self.collection = collection
        self.collection.create_index([("profile_url", 1)], unique=True)
        self.collection.create_index([("latest_final_score", -1)])

    @staticmethod
    def collection_name(company_name: str) -> str:
        slug = re.sub(r"[^a-z0-9]+", "_", company_name.casefold()).strip("_")
        if not slug:
            raise ValueError("company name must contain letters or digits")
        return f"{slug}_candidates"

    @classmethod
    def for_company(cls, database: Any, company_name: str) -> "CompanyCandidateStore":
        return cls(database[cls.collection_name(company_name)])

    def upsert(
        self,
        profile: Any,
        recent_posts: list[dict[str, Any]],
        *,
        final_score: int,
        updated_at: datetime | None = None,
    ) -> str:
        """Replace current observable candidate state without retaining evidence."""
        profile_url = normalize_profile_url(profile.profile_url)
        document = {
            "profile_url": profile_url,
            "handle": profile_url.rsplit("/", 1)[-1],
            "profile": {
                "name": profile.name,
                "bio": profile.bio,
                "profile_img_url": profile.profile_img_url,
                "followers": profile.followers.estimated,
                "following": profile.following.estimated,
                "recent_posts": deepcopy(recent_posts[:5]),
            },
            "latest_final_score": int(final_score),
            "updated_at": updated_at or datetime.now(timezone.utc),
        }
        result = self.collection.replace_one({"profile_url": profile_url}, document, upsert=True)
        return "updated" if getattr(result, "matched_count", 0) else "inserted"

    def is_fresh(
        self,
        value: str,
        *,
        refresh_after_hours: int,
        now: datetime | None = None,
    ) -> bool:
        """Return whether an eligible candidate was updated within the interval."""
        profile_url = normalize_profile_url(value)
        document = self.collection.find_one({"profile_url": profile_url}, {"updated_at": 1})
        updated_at = document.get("updated_at") if isinstance(document, dict) else None
        if not isinstance(updated_at, datetime):
            return False
        if updated_at.tzinfo is None:
            updated_at = updated_at.replace(tzinfo=timezone.utc)
        reference = now or datetime.now(timezone.utc)
        if reference.tzinfo is None:
            reference = reference.replace(tzinfo=timezone.utc)
        return updated_at >= reference - timedelta(hours=refresh_after_hours)

    def delete(self, value: str) -> bool:
        """Remove a no-longer-eligible current record, if one exists."""
        profile_url = normalize_profile_url(value)
        result = self.collection.delete_one({"profile_url": profile_url})
        return bool(getattr(result, "deleted_count", 0))

    def leaderboard(self, limit: int | None = None) -> list[dict[str, Any]]:
        cursor = self.collection.find({})
        if not isinstance(cursor, list) and hasattr(cursor, "sort"):
            cursor = cursor.sort([("latest_final_score", -1), ("profile_url", 1)])
            if limit is not None and hasattr(cursor, "limit"):
                cursor = cursor.limit(limit)
            return [self._public_document(document) for document in cursor]
        documents = sorted(
            cursor,
            key=lambda document: (-int(document.get("latest_final_score") or 0), document.get("profile_url", "")),
        )
        documents = documents[:limit] if limit is not None else documents
        return [self._public_document(document) for document in documents]

    @staticmethod
    def _public_document(document: dict[str, Any]) -> dict[str, Any]:
        """Return a JSON-ready view without Mongo's private implementation fields."""
        return {
            key: _json_ready(value)
            for key, value in document.items()
            if key != "_id"
        }


def _json_ready(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _json_ready(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_ready(item) for item in value]
    return value


@contextmanager
def open_company_candidate_store(mongodb_url: str, company_name: str):
    """Open the one permitted permanent Mongo collection for a company run."""
    try:
        from pymongo import MongoClient
    except Exception as exc:  # pragma: no cover - dependency/environment specific
        raise RuntimeError("pymongo is required for durable candidate persistence") from exc
    client = MongoClient(mongodb_url, serverSelectionTimeoutMS=5_000)
    try:
        try:
            database = client.get_default_database()
        except Exception:
            database = client["influencer_discovery"]
        yield CompanyCandidateStore.for_company(database, company_name)
    finally:
        client.close()


def save_json(output: dict[str, Any], path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(output, indent=2, ensure_ascii=False))
    return path


def maybe_save_mongo(output: dict[str, Any], mongodb_url: str | None, collection_name: str = "x_influencer_runs") -> None:
    """Deprecated compatibility hook retained as a no-op.

    The durable design permits only the company-scoped current-state candidate
    collection. Persisting legacy run/audit documents would violate that data
    boundary, so callers may keep invoking this historical helper safely but it
    never writes MongoDB data.
    """
    del output, collection_name
    if mongodb_url:
        logger.warning("legacy run-document Mongo persistence is disabled; use the durable company leaderboard")
