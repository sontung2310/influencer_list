from x_influencer_discovery.discovery import query_patterns
from x_influencer_discovery.x_people_search import people_search_queries
from x_influencer_discovery.config import Settings, load_settings
from x_influencer_discovery.pipeline import GracefulShutdownRequested, run
import sys
from contextlib import contextmanager

import x_influencer_discovery.__main__ as cli
from x_influencer_discovery.__main__ import _output_stem, _related_terms

import pytest


def test_x_people_search_uses_input_query_only():
    assert people_search_queries("Marketing") == ["Marketing"]
    assert people_search_queries(" AI ") == ["AI", "artificial intelligence", "machine learning", "ml"]


def test_public_web_search_uses_three_x_only_queries_with_number():
    patterns = query_patterns("Marketing", num_queries=3)
    assert patterns == [
        "top Marketing influencers X",
        "top 10 Marketing influencers X",
        "best Marketing experts to follow on X",
    ]
    assert all("Twitter" not in p and "twitter" not in p for p in patterns)


def test_pipeline_rejects_invalid_input_before_network_calls():
    with pytest.raises(ValueError, match="query must not be empty"):
        run("  ", 5, Settings())
    with pytest.raises(ValueError, match="n must be at least 1"):
        run("Marketing", 0, Settings())


def test_related_terms_are_one_comma_separated_argument():
    assert _related_terms("Marketing Strategy, AI in Marketing, Social Media Marketing") == [
        "Marketing Strategy",
        "AI in Marketing",
        "Social Media Marketing",
    ]


def test_default_output_stem_is_safe_and_predictable():
    assert _output_stem("Digital Marketing & AI") == "digital_marketing_ai"


def test_settings_reject_multiple_x_browser_workers(monkeypatch):
    monkeypatch.setenv("PLAYWRIGHT_CONCURRENCY", "2")

    with pytest.raises(ValueError, match="exactly 1"):
        load_settings()


def test_settings_enforces_the_one_delivery_fast_fail_policy(monkeypatch):
    monkeypatch.setenv("SQS_MAX_RECEIVE_COUNT", "3")

    with pytest.raises(ValueError, match="must be exactly 1"):
        load_settings()


def test_settings_reads_the_x_fetch_outcome_report_directory(monkeypatch, tmp_path):
    report_dir = tmp_path / "run-logs"
    monkeypatch.setenv("X_FETCH_LOG_DIR", str(report_dir))

    assert load_settings().x_fetch_log_dir == report_dir


def test_settings_defaults_and_allows_configuring_the_profile_refresh_interval(monkeypatch):
    monkeypatch.delenv("PROFILE_REFRESH_AFTER_HOURS", raising=False)
    assert load_settings().profile_refresh_after_hours == 24

    monkeypatch.setenv("PROFILE_REFRESH_AFTER_HOURS", "48")
    assert load_settings().profile_refresh_after_hours == 48


def test_settings_defaults_and_allows_configuring_leaderboard_freshness(monkeypatch):
    monkeypatch.delenv("LEADERBOARD_MAX_AGE_DAYS", raising=False)
    assert load_settings().leaderboard_max_age_days == 30

    monkeypatch.setenv("LEADERBOARD_MAX_AGE_DAYS", "45")
    assert load_settings().leaderboard_max_age_days == 45


def test_settings_reads_dashboard_database_credentials_from_environment(monkeypatch):
    monkeypatch.setenv("DATABASE_HOST", "dashboard.example.test")
    monkeypatch.setenv("DATABASE_NAME", "dashboard")
    monkeypatch.setenv("DATABASE_USERNAME", "dashboard-user")
    monkeypatch.setenv("DATABASE_PASSWORD", "dashboard-password")

    loaded = load_settings()

    assert loaded.database_host == "dashboard.example.test"
    assert loaded.database_name == "dashboard"
    assert loaded.database_username == "dashboard-user"
    assert loaded.database_password == "dashboard-password"


def test_load_settings_uses_settings_dataclass_defaults_for_fallbacks(monkeypatch, tmp_path):
    for name in (
        "GOOD_HYBRID_RELEVANCE_THRESHOLD",
        "ENABLE_SNOWBALL",
        "FOLLOWING_MAX_SCROLLS",
        "ACCOUNT_ATTEMPT_TIMEOUT_SECONDS",
        "X_HANDLE_DELAY_MIN_SECONDS",
        "X_HANDLE_DELAY_MAX_SECONDS",
        "X_SCROLL_DELAY_MIN_SECONDS",
        "X_SCROLL_DELAY_MAX_SECONDS",
    ):
        monkeypatch.delenv(name, raising=False)
    empty_env = tmp_path / "empty.env"
    empty_env.write_text("")

    loaded = load_settings(str(empty_env))
    defaults = Settings()

    assert loaded.good_hybrid_relevance_threshold == defaults.good_hybrid_relevance_threshold
    assert loaded.enable_snowball == defaults.enable_snowball
    assert loaded.following_max_scrolls == defaults.following_max_scrolls
    assert loaded.account_attempt_timeout_seconds == defaults.account_attempt_timeout_seconds
    assert loaded.x_handle_delay_min_seconds == defaults.x_handle_delay_min_seconds
    assert loaded.x_handle_delay_max_seconds == defaults.x_handle_delay_max_seconds
    assert loaded.x_scroll_delay_min_seconds == defaults.x_scroll_delay_min_seconds
    assert loaded.x_scroll_delay_max_seconds == defaults.x_scroll_delay_max_seconds


def test_settings_reads_and_validates_x_pacing_ranges(monkeypatch, tmp_path):
    monkeypatch.setenv("X_HANDLE_DELAY_MIN_SECONDS", "4")
    monkeypatch.setenv("X_HANDLE_DELAY_MAX_SECONDS", "7")
    monkeypatch.setenv("X_SCROLL_DELAY_MIN_SECONDS", "1.25")
    monkeypatch.setenv("X_SCROLL_DELAY_MAX_SECONDS", "2.75")
    empty_env = tmp_path / "empty.env"
    empty_env.write_text("")

    loaded = load_settings(str(empty_env))

    assert loaded.x_handle_delay_min_seconds == 4
    assert loaded.x_handle_delay_max_seconds == 7
    assert loaded.x_scroll_delay_min_seconds == 1.25
    assert loaded.x_scroll_delay_max_seconds == 2.75

    monkeypatch.setenv("X_SCROLL_DELAY_MIN_SECONDS", "4")
    monkeypatch.setenv("X_SCROLL_DELAY_MAX_SECONDS", "3")
    with pytest.raises(ValueError, match="X_SCROLL_DELAY_MAX_SECONDS"):
        load_settings(str(empty_env))


def test_settings_bound_the_x_access_failure_streak_to_one_receive_batch(monkeypatch):
    monkeypatch.setenv("SQS_RECEIVE_BATCH_SIZE", "3")
    monkeypatch.setenv("X_ACCESS_FAILURE_STREAK_LIMIT", "4")

    with pytest.raises(ValueError, match="must not exceed SQS_RECEIVE_BATCH_SIZE"):
        load_settings()


def test_cli_resume_drains_without_producing_duplicate_discovery(monkeypatch, tmp_path):
    calls = {}

    monkeypatch.setattr(cli, "load_settings", lambda _env_file: Settings(company_summary="Marketing consultancy"))

    def fake_run(*_args, **kwargs):
        calls.update(kwargs)
        return {"results": []}

    monkeypatch.setattr(cli, "run", fake_run)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "x_influencer_discovery",
            "run",
            "--company-name", "Marketing Eye",
            "--company-domain", "marketingeye.com.au",
            "--company-summary", "Marketing consultancy",
            "--field", "Marketing",
            "--related-terms", "marketing strategy",
            "--limit", "5",
            "--resume",
            "--output", str(tmp_path / "results.json"),
        ],
    )

    cli.main()

    assert calls["produce_discovery"] is False


def test_cli_enable_snowball_overrides_the_loaded_setting(monkeypatch, tmp_path):
    calls = {}
    monkeypatch.setattr(
        cli,
        "load_settings",
        lambda _env_file: Settings(company_summary="Marketing consultancy", enable_snowball=False),
    )

    def fake_run(*args, **kwargs):
        calls["settings"] = args[2]
        calls.update(kwargs)
        return {"results": []}

    monkeypatch.setattr(cli, "run", fake_run)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "x_influencer_discovery",
            "run",
            "--company-name", "Marketing Eye",
            "--company-domain", "marketingeye.com.au",
            "--company-summary", "Marketing consultancy",
            "--field", "Marketing",
            "--related-terms", "marketing strategy",
            "--limit", "5",
            "--enable-snowball",
            "--output", str(tmp_path / "results.json"),
        ],
    )

    cli.main()

    assert calls["settings"].enable_snowball is True


def test_cli_reports_a_safe_interruption_without_a_traceback(monkeypatch, tmp_path, caplog):
    caplog.set_level("INFO")
    monkeypatch.setattr(cli, "load_settings", lambda _env_file: Settings(company_summary="Marketing consultancy"))

    def interrupted_run(*_args, **_kwargs):
        raise GracefulShutdownRequested("SIGTERM")

    monkeypatch.setattr(cli, "run", interrupted_run)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "x_influencer_discovery",
            "run",
            "--company-name", "Marketing Eye",
            "--company-domain", "marketingeye.com.au",
            "--company-summary", "Marketing consultancy",
            "--field", "Marketing",
            "--related-terms", "marketing strategy",
            "--limit", "5",
            "--output", str(tmp_path / "results.json"),
        ],
    )

    with pytest.raises(SystemExit) as exit_status:
        cli.main()

    assert exit_status.value.code == 130
    assert "stopped safely" in caplog.text
    assert "--resume" in caplog.text


def test_cli_export_writes_the_current_durable_leaderboard(monkeypatch, tmp_path):
    @contextmanager
    def fake_store(_mongodb_url, *, company_id, platform):
        assert company_id == "company_marketing_eye"
        assert platform == "x"

        class Store:
            def leaderboard(self, *, limit):
                assert limit == 5
                return [{"profile_url": "https://x.com/janedoe", "handle": "janedoe", "profile": {"bio": "Marketing strategist"}}]

        yield Store()

    from x_influencer_discovery.dashboard_export import DashboardPublishReport

    monkeypatch.setattr(
        cli,
        "load_settings",
        lambda _env_file: Settings(
            mongodb_url="mongodb://example.test",
            database_host="dashboard.example.test",
            database_name="dashboard",
            database_username="user",
            database_password="password",
        ),
    )
    monkeypatch.setattr(cli, "open_company_candidate_store", fake_store)
    monkeypatch.setattr(cli, "build_dashboard_mongodb_url", lambda **_kwargs: "mongodb://dashboard.test")
    monkeypatch.setattr(
        cli,
        "publish_dashboard_influencers",
        lambda _url, company_domain, results, *, dry_run: DashboardPublishReport(
            company_domain=company_domain,
            rows_written=len(results),
            matched_count=1,
            modified_count=1,
            dry_run=dry_run,
            rows=[{"name": "janedoe", "img": "https://images.example/jane.jpg", "followers": 1}],
        ),
    )
    output_path = tmp_path / "leaderboard.json"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "x_influencer_discovery",
            "export",
            "--company-id", "company_marketing_eye",
            "--company-domain", "marketingeye.com.au",
            "--limit", "5",
            "--output", str(output_path),
        ],
    )

    cli.main()

    output = __import__("json").loads(output_path.read_text())
    assert output["company_id"] == "company_marketing_eye"
    assert output["results"][0]["profile"]["bio"] == "Marketing strategist"
