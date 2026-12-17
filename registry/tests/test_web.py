import pytest
from fastapi.testclient import TestClient

from bright_registry.main import create_app


@pytest.fixture
def web(tmp_path, registry):
    (tmp_path / "index.html").write_text("<!doctype html>client")
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "app-1.js").write_text("js")
    with TestClient(create_app(registry, web_root=tmp_path)) as c:
        yield c


def test_serves_the_client_and_its_assets(web):
    r = web.get("/")
    assert r.text == "<!doctype html>client" and r.headers["cache-control"] == "no-cache"
    r = web.get("/assets/app-1.js")
    assert r.text == "js" and "immutable" in r.headers["cache-control"]


def test_client_routes_fall_back_to_the_client(web):
    assert web.get("/sessions/abc").text == "<!doctype html>client"


def test_api_and_health_are_not_shadowed(web):
    assert web.get("/healthz").json() == {"status": "ok"}
    assert web.get("/api/v1/inbox").status_code == 401
    assert web.get("/api/v1/nope").status_code == 404
