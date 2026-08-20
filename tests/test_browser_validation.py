from x_influencer_discovery.browser import _response_problem


PROFILE_HTML = '''
<title>Jane Doe (@janedoe) / X</title>
<meta property="og:url" content="https://x.com/janedoe">
'''


def test_x_profile_response_validates_status_redirect_and_identity():
    url = "https://x.com/janedoe"
    assert _response_problem(url, url, 200, PROFILE_HTML) is None
    assert _response_problem(url, url, 429, PROFILE_HTML) == "rate_limited"
    assert _response_problem(url, "https://x.com/login", 200, PROFILE_HTML) == "profile_redirected"
    assert _response_problem(url, url, 200, "<title>Log in / X</title>") == "profile_identity_mismatch"


def test_regular_source_page_only_requires_successful_http_status():
    assert _response_problem("https://example.com/list", "https://example.com/list", 200, "ok") is None
    assert _response_problem("https://example.com/list", "https://example.com/list", 403, "blocked") == "http_error"
