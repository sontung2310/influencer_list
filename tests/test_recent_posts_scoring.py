from datetime import datetime, timezone, timedelta

from x_influencer_discovery.models import CountValue, RecentActivity, XProfile
from x_influencer_discovery.scoring import score_candidate
from x_influencer_discovery.x_profile_posts import build_engagement_metrics, recent_activity_from_posts
from x_influencer_discovery.x_profile_posts import engagement_score, recent_activity_score


def test_build_engagement_metrics_weights_views_likes_reposts_replies():
    posts = [
        {"likes": 100, "reposts": 20, "replies": 10, "views": 10000},
        {"likes": 50, "reposts": 10, "replies": 5, "views": 5000},
    ]
    metrics = build_engagement_metrics(posts)
    assert metrics["posts_count"] == 2
    assert metrics["average_likes"] == 75
    assert metrics["average_reposts"] == 15
    assert metrics["average_replies"] == 7.5
    assert metrics["average_views"] == 7500
    assert metrics["weighted_average_engagement"] == 75 + 15 * 2 + 7.5 * 1.5 + 7500 * 0.005


def test_engagement_efficiency_beats_large_audience_low_ratio():
    small_efficient = build_engagement_metrics(
        [{"likes": 80, "reposts": 10, "replies": 5, "views": 4000} for _ in range(5)],
        follower_estimate=10_000,
    )
    huge_inefficient = build_engagement_metrics(
        [{"likes": 200, "reposts": 20, "replies": 10, "views": 15000} for _ in range(5)],
        follower_estimate=1_000_000,
    )
    assert small_efficient["engagement_efficiency_rate"] > huge_inefficient["engagement_efficiency_rate"]
    assert engagement_score(small_efficient) > engagement_score(huge_inefficient)


def test_engagement_efficiency_contributes_only_thirty_percent():
    small_efficient = build_engagement_metrics(
        [{"likes": 80, "reposts": 10, "replies": 5, "views": 4000} for _ in range(5)],
        follower_estimate=10_000,
    )
    huge_raw_engagement = build_engagement_metrics(
        [{"likes": 10000, "reposts": 1000, "replies": 500, "views": 500000} for _ in range(5)],
        follower_estimate=100_000_000,
    )
    assert small_efficient["engagement_efficiency_rate"] > huge_raw_engagement["engagement_efficiency_rate"]
    assert engagement_score(huge_raw_engagement) > engagement_score(small_efficient)


def test_recent_activity_scores_latest_five_non_pinned_posts_by_age():
    now = datetime(2026, 8, 8, tzinfo=timezone.utc)
    posts = [
        {"created_at": (now - timedelta(days=1)).isoformat(), "is_pinned": False},
        {"created_at": (now - timedelta(days=2)).isoformat(), "is_pinned": False},
        {"created_at": (now - timedelta(days=3)).isoformat(), "is_pinned": False},
        {"created_at": (now - timedelta(days=4)).isoformat(), "is_pinned": False},
        {"created_at": (now - timedelta(days=5)).isoformat(), "is_pinned": False},
        {"created_at": (now - timedelta(days=100)).isoformat(), "is_pinned": True},
    ]
    activity = recent_activity_from_posts(posts, now=now)
    assert activity.status == "active_recently"
    assert activity.latest_visible_post_at == (now - timedelta(days=1)).isoformat()
    assert "average age 3.0 days" in activity.evidence


def test_unverified_static_timestamp_gets_no_recency_boost():
    activity = RecentActivity(
        status="unknown_unverified_static_timestamp",
        latest_visible_post_at="2026-08-11T00:00:00+00:00",
        evidence="Timestamp was visible in static HTML but ownership is unknown.",
    )
    assert recent_activity_score(activity) == 0


def test_score_candidate_uses_recent_activity_and_engagement_as_supporting_signals():
    profile = XProfile(
        name="Jane Doe",
        handle="janedoe",
        profile_url="https://x.com/janedoe",
        bio="Marketing educator",
        followers=CountValue("100K", 100000),
        recent_activity=RecentActivity("active_recently", "2026-08-08T00:00:00+00:00", "Latest 5 posts average age 2 days."),
    )
    posts = [{"likes": 100, "reposts": 20, "replies": 5, "views": 10000, "created_at": "2026-08-08T00:00:00+00:00"} for _ in range(5)]
    scored = score_candidate(profile, query="Marketing", source_count=2, recent_posts=posts)
    assert scored.recent_posts == posts
    assert scored.engagement_metrics["posts_count"] == 5
    assert scored.score_breakdown.recent_activity <= 10
    assert scored.score_breakdown.topic_relevance > scored.score_breakdown.recent_activity
    assert scored.score_breakdown.engagement > 0
