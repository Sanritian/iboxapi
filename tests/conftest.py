import pytest
from fastapi.testclient import TestClient

from app.main import create_app


PASSWORD = "test-password-for-boxapi"


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(str(tmp_path), PASSWORD)) as instance:
        instance.headers["X-BoxAPI"] = "1"
        yield instance


@pytest.fixture
def admin(client):
    response = client.post("/auth/login", json={"password": PASSWORD})
    assert response.status_code == 200
    return client


@pytest.fixture
def source_body():
    return {"key": "demo", "name": "测试纪录片源", "api": "https://example.com/api", "group": "纪录片", "type": 1}
