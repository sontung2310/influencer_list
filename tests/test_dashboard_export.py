from datetime import datetime, timezone

import pytest

import x_influencer_discovery.dashboard_export as dashboard_export
from x_influencer_discovery.dashboard_export import (
    DashboardExportError,
    build_dashboard_mongodb_url,
    map_candidates_to_dashboard_rows,
    publish_dashboard_influencers,
)


def _candidate(handle="janedoe", *, image="https://images.example/jane.jpg", followers=12_000):
    return {
        "account": {"handle": handle},
        "profile": {"avatar_url": image, "followers": followers},
    }


def test_dashboard_uri_uses_localhost_without_credentials():
    assert build_dashboard_mongodb_url(
        host="localhost",
        database="dashboard",
        username="ignored",
        password="ignored",
    ) == "mongodb://localhost/dashboard"


def test_dashboard_uri_url_encodes_remote_credentials():
    assert build_dashboard_mongodb_url(
        host="cluster.example.mongodb.net",
        database="dashboard",
        username="user+name",
        password="p@ss word/with:chars",
    ) == (
        "mongodb+srv://user%2Bname:p%40ss+word%2Fwith%3Achars"
        "@cluster.example.mongodb.net/dashboard?retryWrites=true&w=majority"
    )


def test_dashboard_uri_requires_credentials_for_remote_host():
    with pytest.raises(DashboardExportError, match="DATABASE_USERNAME"):
        build_dashboard_mongodb_url(host="cluster.example.mongodb.net", database="dashboard")


def test_mapping_normalizes_handles_and_preserves_existing_flags():
    rows = map_candidates_to_dashboard_rows(
        [_candidate("@JaneDoe"), _candidate("newcreator", followers=50)],
        existing_rows=[
            {
                "name": "janedoe",
                "status": "contacted",
                "relevancy": "relevant",
            }
        ],
    )

    assert rows == [
        {
            "name": "janedoe",
            "img": "https://images.example/jane.jpg",
            "followers": 12_000,
            "status": "contacted",
            "relevancy": "relevant",
        },
        {
            "name": "newcreator",
            "img": "https://images.example/jane.jpg",
            "followers": 50,
            "status": "uncontacted",
            "relevancy": "",
        },
    ]


def test_mapping_rejects_invalid_required_fields():
    with pytest.raises(DashboardExportError, match="profile image URL"):
        map_candidates_to_dashboard_rows([_candidate(image=None)])

    with pytest.raises(DashboardExportError, match="numeric follower count"):
        map_candidates_to_dashboard_rows([_candidate(followers={"raw": "12K"})])


class _UpdateResult:
    matched_count = 1
    modified_count = 1


class _DashboardCollection:
    def __init__(self, document=None):
        self.document = document
        self.update_calls = []

    def find_one(self, selector, projection):
        assert selector == {"company_domain_id": "example.com"}
        assert projection == {"influencers.0.data.influencers": 1}
        return self.document

    def update_one(self, selector, update):
        self.update_calls.append((selector, update))
        return _UpdateResult()


class _DashboardDatabase:
    def __init__(self, collection):
        self.collection = collection

    def __getitem__(self, name):
        assert name == "dashboard_companydashboard"
        return self.collection


class _DashboardClient:
    def __init__(self, collection, url, **kwargs):
        self.collection = collection
        self.url = url
        self.kwargs = kwargs
        self.closed = False

    def get_default_database(self):
        return _DashboardDatabase(self.collection)

    def close(self):
        self.closed = True


def test_publish_replaces_nested_array_and_preserves_other_dashboard_data(monkeypatch):
    collection = _DashboardCollection(
        {
            "influencers": [
                {
                    "data": {
                        "keywords": ["marketing"],
                        "hashtags": ["#marketing"],
                        "influencers": [
                            {
                                "name": "@JaneDoe",
                                "status": "contacted",
                                "relevancy": "relevant",
                            }
                        ],
                    }
                }
            ]
        }
    )
    clients = []

    def client_factory(url, **kwargs):
        client = _DashboardClient(collection, url, **kwargs)
        clients.append(client)
        return client

    monkeypatch.setattr(dashboard_export, "MongoClient", client_factory)
    timestamp = datetime(2026, 8, 27, tzinfo=timezone.utc)

    report = publish_dashboard_influencers(
        "mongodb://dashboard.test/dashboard",
        "example.com",
        [_candidate("janedoe")],
        now=timestamp,
    )

    assert report.to_dict() == {
        "company_domain": "example.com",
        "rows_written": 1,
        "matched_count": 1,
        "modified_count": 1,
        "dry_run": False,
    }
    assert report.rows == [
        {
            "name": "janedoe",
            "img": "https://images.example/jane.jpg",
            "followers": 12_000,
            "status": "contacted",
            "relevancy": "relevant",
        }
    ]
    selector, update = collection.update_calls[0]
    assert selector == {"company_domain_id": "example.com"}
    assert update["$set"]["influencers.0.data.influencers"] == report.rows
    assert update["$set"]["influencers.0.date"] == timestamp
    assert "hashtags" not in update["$set"]
    assert clients[0].closed is True


def test_publish_dry_run_does_not_update(monkeypatch):
    collection = _DashboardCollection({"influencers": []})
    monkeypatch.setattr(
        dashboard_export,
        "MongoClient",
        lambda _url, **_kwargs: _DashboardClient(collection, _url),
    )

    report = publish_dashboard_influencers(
        "mongodb://dashboard.test/dashboard",
        "example.com",
        [_candidate()],
        dry_run=True,
    )

    assert report.dry_run is True
    assert report.rows_written == 1
    assert collection.update_calls == []


def test_publish_refuses_empty_candidates_without_connecting(monkeypatch):
    def fail_client(*_args, **_kwargs):
        raise AssertionError("empty export must not connect")

    monkeypatch.setattr(dashboard_export, "MongoClient", fail_client)

    with pytest.raises(DashboardExportError, match="no fresh leaderboard candidates"):
        publish_dashboard_influencers("mongodb://dashboard.test/dashboard", "example.com", [])


def test_publish_requires_existing_company_document(monkeypatch):
    collection = _DashboardCollection(None)
    monkeypatch.setattr(
        dashboard_export,
        "MongoClient",
        lambda _url, **_kwargs: _DashboardClient(collection, _url),
    )

    with pytest.raises(DashboardExportError, match="no dashboard company document"):
        publish_dashboard_influencers(
            "mongodb://dashboard.test/dashboard",
            "example.com",
            [_candidate()],
        )
