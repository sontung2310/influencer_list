from x_influencer_discovery.x_people_search import (
    build_people_search_url,
    parse_people_cards_from_html,
    people_search_queries,
    prepare_x_cookies,
)


def test_build_people_search_url_uses_people_filter():
    url = build_people_search_url("Graphic Design")
    assert url.startswith("https://x.com/search?")
    assert "q=Graphic+Design" in url
    assert "f=user" in url


def test_people_search_queries_use_input_only_without_handles():
    queries = people_search_queries("Marketing")
    assert queries == ["Marketing"]
    assert "randfish" not in " ".join(queries).lower()


def test_prepare_x_cookies_accepts_raw_auth_token():
    cookies = prepare_x_cookies("abc123")
    assert cookies == [
        {
            "name": "auth_token",
            "value": "abc123",
            "domain": ".x.com",
            "path": "/",
            "httpOnly": True,
            "secure": True,
            "sameSite": "Lax",
        }
    ]


def test_prepare_x_cookies_accepts_cookie_header():
    cookies = prepare_x_cookies("ct0=csrf; auth_token=secret; twid=u%3D123")
    by_name = {cookie["name"]: cookie["value"] for cookie in cookies}
    assert by_name["auth_token"] == "secret"
    assert by_name["ct0"] == "csrf"
    assert by_name["twid"] == "u%3D123"


def test_parse_people_cards_from_html_extracts_user_cells():
    html = '''
    <div data-testid="UserCell">
      <a href="/janedoe"><span>Jane Doe</span><span>@janedoe</span></a>
      <div>Designer and brand strategist</div>
    </div>
    <div data-testid="UserCell">
      <a href="/settings"><span>Settings</span></a>
    </div>
    <div data-testid="UserCell">
      <a href="/brandlab"><span>Brand Lab</span><span>@brandlab</span></a>
      <div>Marketing experiments</div>
    </div>
    '''
    cards = parse_people_cards_from_html(html)
    assert [card.handle for card in cards] == ["janedoe", "brandlab"]
    assert cards[0].name == "Jane Doe"
    assert "Designer" in cards[0].snippet
