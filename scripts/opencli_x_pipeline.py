"""Short OpenCLI-based X discovery pipeline (no Playwright).

Flow:
  1. Search X for a keyword with optional min-like and since-date filters.
  2. Collect a small set of unique author handles from the search results.
  3. For each handle, fetch profile stats, up to N follower accounts, and the
     most recent posts (OpenCLI excludes pinned posts) with engagement metrics.

Requires a working OpenCLI browser bridge (``opencli doctor``) and an X login in
the selected Chrome profile (default: tonybui).

Example:
  python scripts/opencli_x_pipeline.py \\
    --keyword "marketing strategy" \\
    --min-likes 200 \\
    --since 2026-01-01 \\
    --max-handles 5 \\
    --output data/opencli/x_pipeline_sample.json
"""

from __future__ import annotations

import argparse
import json
import logging
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def _positive_int(value: str) -> int:
    parsed = int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return parsed


def build_search_query(
    keyword: str,
    *,
    min_likes: int,
    since: str | None,
    language: str,
) -> str:
    """Build an X search query compatible with OpenCLI's pass-through operators."""
    escaped = keyword.replace('"', " ").strip()
    parts = [f'"{escaped}"', f"min_faves:{min_likes}", "-is:retweet", f"lang:{language}"]
    if since:
        parts.append(f"since:{since}")
    return " ".join(parts)


def _normalize_handle(raw: str | None) -> str | None:
    if not raw:
        return None
    handle = raw.strip().lstrip("@")
    return handle or None


def _coerce_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    text = str(value).strip().replace(",", "")
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _compact_post(post: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": post.get("id"),
        "url": post.get("url"),
        "created_at": post.get("created_at"),
        "text": str(post.get("text") or "")[:500],
        "likes": _coerce_int(post.get("likes")),
        "reposts": _coerce_int(post.get("retweets")),
        "replies": _coerce_int(post.get("replies")),
        "views": _coerce_int(post.get("views")),
        "is_retweet": bool(post.get("is_retweet")),
    }


class OpenCLIRunner:
    def __init__(
        self,
        *,
        opencli_bin: str,
        profile: str | None,
        site_session: str = "persistent",
        window: str = "background",
    ) -> None:
        self.opencli_bin = opencli_bin
        self.profile = profile
        self.site_session = site_session
        self.window = window

    def run_json(self, args: list[str]) -> Any:
        command = [self.opencli_bin]
        if self.profile:
            command.extend(["--profile", self.profile])
        command.extend(args)
        command.extend(
            [
                "--site-session",
                self.site_session,
                "--window",
                self.window,
                "-f",
                "json",
            ]
        )
        logger.debug("running: %s", " ".join(command))
        completed = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
        )
        if completed.returncode != 0:
            stderr = (completed.stderr or completed.stdout or "").strip()
            raise RuntimeError(f"opencli exited {completed.returncode}: {stderr[:500]}")
        stdout = completed.stdout.strip()
        if not stdout:
            return []
        return json.loads(stdout)

    def doctor_ok(self) -> dict[str, Any]:
        completed = subprocess.run(
            [self.opencli_bin, "doctor"],
            check=False,
            capture_output=True,
            text=True,
        )
        return {
            "exit_code": completed.returncode,
            "stdout": completed.stdout.strip(),
            "stderr": completed.stderr.strip(),
        }


def discover_handles(
    runner: OpenCLIRunner,
    query: str,
    *,
    search_limit: int,
    max_handles: int,
) -> tuple[list[str], list[dict[str, Any]]]:
    rows = runner.run_json(
        [
            "twitter",
            "search",
            query,
            "--product",
            "top",
            "--limit",
            str(search_limit),
        ]
    )
    if not isinstance(rows, list):
        raise RuntimeError(f"unexpected search payload type: {type(rows).__name__}")

    handles: list[str] = []
    seen: set[str] = set()
    for row in rows:
        handle = _normalize_handle(row.get("author"))
        if not handle or handle in seen:
            continue
        seen.add(handle)
        handles.append(handle)
        if len(handles) >= max_handles:
            break
    return handles, rows


def fetch_handle_bundle(
    runner: OpenCLIRunner,
    handle: str,
    *,
    followers_limit: int,
    posts_limit: int,
) -> dict[str, Any]:
    bundle: dict[str, Any] = {
        "handle": handle,
        "profile_url": f"https://x.com/{handle}",
        "profile": None,
        "followers": [],
        "recent_posts": [],
        "errors": {},
    }

    try:
        profile_rows = runner.run_json(["twitter", "profile", handle])
        if isinstance(profile_rows, list) and profile_rows:
            profile = profile_rows[0]
            bundle["profile"] = {
                "screen_name": profile.get("screen_name"),
                "name": profile.get("name"),
                "bio": profile.get("bio"),
                "followers_count": _coerce_int(profile.get("followers")),
                "following_count": _coerce_int(profile.get("following")),
                "tweet_count": _coerce_int(profile.get("tweets")),
                "verified": bool(profile.get("verified")),
                "created_at": profile.get("created_at"),
            }
    except Exception as exc:
        bundle["errors"]["profile"] = f"{type(exc).__name__}: {exc}"

    try:
        follower_rows = runner.run_json(
            ["twitter", "followers", handle, "--limit", str(followers_limit)]
        )
        if isinstance(follower_rows, list):
            bundle["followers"] = [
                {
                    "screen_name": row.get("screen_name"),
                    "name": row.get("name"),
                    "bio": row.get("bio"),
                }
                for row in follower_rows
            ]
    except Exception as exc:
        bundle["errors"]["followers"] = f"{type(exc).__name__}: {exc}"

    try:
        post_rows = runner.run_json(
            ["twitter", "tweets", handle, "--limit", str(posts_limit)]
        )
        if isinstance(post_rows, list):
            bundle["recent_posts"] = [_compact_post(row) for row in post_rows[:posts_limit]]
    except Exception as exc:
        bundle["errors"]["recent_posts"] = f"{type(exc).__name__}: {exc}"

    if bundle["errors"]:
        bundle["status"] = "partial" if any(
            bundle[key] for key in ("profile", "followers", "recent_posts")
        ) else "error"
    else:
        bundle["status"] = "ok"
    return bundle


def run_pipeline(args: argparse.Namespace) -> dict[str, Any]:
    opencli_bin = args.opencli or shutil.which("opencli")
    if not opencli_bin:
        raise SystemExit("opencli not found on PATH; install with: npm install -g @jackwener/opencli")

    runner = OpenCLIRunner(
        opencli_bin=opencli_bin,
        profile=args.profile,
        site_session=args.site_session,
        window=args.window,
    )

    doctor = runner.doctor_ok()
    if doctor["exit_code"] != 0:
        raise SystemExit(
            "OpenCLI browser bridge is not healthy. Run `opencli doctor` and ensure the "
            "Chrome extension is connected to your logged-in X profile.\n"
            + doctor["stdout"]
            + doctor["stderr"]
        )

    query = build_search_query(
        args.keyword,
        min_likes=args.min_likes,
        since=args.since,
        language=args.lang,
    )
    search_limit = max(args.max_handles * 4, args.search_limit)
    handles, search_rows = discover_handles(
        runner,
        query,
        search_limit=search_limit,
        max_handles=args.max_handles,
    )

    profiles: list[dict[str, Any]] = []
    for index, handle in enumerate(handles, start=1):
        logger.info("Fetching handle %s (%d/%d)", handle, index, len(handles))
        profiles.append(
            fetch_handle_bundle(
                runner,
                handle,
                followers_limit=args.followers_limit,
                posts_limit=args.posts_limit,
            )
        )

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "opencli_profile": args.profile,
        "search": {
            "keyword": args.keyword,
            "query": query,
            "min_likes": args.min_likes,
            "since": args.since,
            "language": args.lang,
            "product": "top",
            "requested_handles": args.max_handles,
            "search_result_rows": len(search_rows),
            "handles": handles,
        },
        "profiles": profiles,
        "summary": {
            "handles_requested": args.max_handles,
            "handles_found": len(handles),
            "profiles_ok": sum(item.get("status") == "ok" for item in profiles),
            "profiles_partial": sum(item.get("status") == "partial" for item in profiles),
            "profiles_error": sum(item.get("status") == "error" for item in profiles),
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run a short X discovery pipeline through OpenCLI instead of Playwright.",
    )
    parser.add_argument("--keyword", default="marketing strategy", help="Search keyword phrase.")
    parser.add_argument("--min-likes", type=_positive_int, default=200, help="X min_faves filter.")
    parser.add_argument("--since", default="2026-01-01", help="X since:YYYY-MM-DD filter.")
    parser.add_argument("--lang", default="en", help="X lang filter.")
    parser.add_argument("--max-handles", type=_positive_int, default=5, help="Unique handles to enrich.")
    parser.add_argument(
        "--search-limit",
        type=_positive_int,
        default=20,
        help="Raw search rows to request before deduplicating handles.",
    )
    parser.add_argument(
        "--followers-limit",
        type=_positive_int,
        default=100,
        help="Follower accounts to fetch per handle via `opencli twitter followers`.",
    )
    parser.add_argument(
        "--posts-limit",
        type=_positive_int,
        default=5,
        help="Recent posts per handle (pinned posts excluded by OpenCLI).",
    )
    parser.add_argument(
        "--profile",
        default="tonybui",
        help="OpenCLI Browser Bridge profile alias (from `opencli profile list`).",
    )
    parser.add_argument(
        "--site-session",
        choices=("persistent", "ephemeral"),
        default="persistent",
        help="OpenCLI site session mode for browser-backed commands.",
    )
    parser.add_argument(
        "--window",
        choices=("background", "foreground"),
        default="background",
        help="Browser window placement for OpenCLI commands.",
    )
    parser.add_argument("--opencli", help="Path to opencli binary (defaults to PATH lookup).")
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("data/opencli/x_pipeline_sample.json"),
        help="Where to write the JSON report.",
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    report = run_pipeline(args)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    print(json.dumps({"output": str(args.output), "summary": report["summary"]}, indent=2))


if __name__ == "__main__":
    main()
