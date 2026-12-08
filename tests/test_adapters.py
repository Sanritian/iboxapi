import pytest

from app.adapters import configuration_api


@pytest.mark.parametrize(("url", "expected"), [
    ("https://example.com/api?ac=list", "https://example.com/api"),
    ("https://example.com/api?ac=detail", "https://example.com/api"),
    ("https://example.com/api?ac=list&token=a%2Fb%2Bz&empty=", "https://example.com/api?token=a%2Fb%2Bz&empty="),
    ("https://example.com/api?token=secret&%61c=list", "https://example.com/api?token=secret"),
    ("https://example.com/api?ac=list&ac=detail", "https://example.com/api"),
    ("https://example.com/api?ac=custom", "https://example.com/api?ac=custom"),
    ("https://example.com/api", "https://example.com/api"),
])
def test_configuration_api_removes_fixed_actions_without_reencoding_credentials(url, expected):
    assert configuration_api(url) == expected


def test_publication_normalizes_action_but_keeps_source_draft(admin, source_body):
    source_body["api"] = "https://example.com/api?ac=list&token=a%2Fb"
    assert admin.post("/api/sources", json=source_body).status_code == 201
    assert admin.post("/api/publication").status_code == 200
    path = admin.get("/api/publication").json()["path"]
    assert admin.get(path).json()["sites"][0]["api"] == "https://example.com/api?token=a%2Fb"
    assert admin.get("/api/sources").json()["items"][0]["api"] == source_body["api"]
