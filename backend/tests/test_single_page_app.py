"""The built web app is served on the API's own address; the API's own addresses are never answered with the page."""

from fastapi import FastAPI
from fastapi.testclient import TestClient

import config
from utils.single_page_app import SinglePageApp


def _site(tmp_path) -> TestClient:
    (tmp_path / "index.html").write_text("<html>the app</html>")
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "app.js").write_text("console.log(1)")
    app = FastAPI()

    @app.get("/api/ping")
    def ping():
        return {"pong": True}

    app.mount("/", SinglePageApp(directory=tmp_path, html=True), name="web")
    return TestClient(app)


def test_the_page_and_its_files_are_served(tmp_path):
    client = _site(tmp_path)

    assert "the app" in client.get("/").text
    assert client.get("/assets/app.js").text == "console.log(1)"


def test_a_screen_of_the_app_gets_the_page_so_a_reload_works(tmp_path):
    response = _site(tmp_path).get("/admin/salesmen")

    assert response.status_code == 200 and "the app" in response.text


def test_an_api_route_still_answers_and_an_unknown_api_address_is_a_404_not_the_page(tmp_path):
    client = _site(tmp_path)

    assert client.get("/api/ping").json() == {"pong": True}
    for address in ("/api/nothing-here", "/health/nothing", "/ws/nothing", "/internal/x"):
        assert client.get(address).status_code == 404, address


def test_the_real_app_mounts_the_page_only_when_there_is_a_build():
    """Development without a build: Vite serves the page, so the API mounts nothing."""
    import main

    mounted = any(getattr(route, "name", "") == "web" for route in main.app.routes)

    assert mounted == config.FRONTEND_DIST.joinpath("index.html").is_file()


def test_the_allowed_origins_come_from_the_environment_without_spaces_or_a_trailing_slash(monkeypatch):
    monkeypatch.setenv("ALLOWED_ORIGINS", "https://a.run.app/, https://b.example ,")

    assert config._addresses("ALLOWED_ORIGINS") == ["https://a.run.app", "https://b.example"]
    monkeypatch.delenv("ALLOWED_ORIGINS")
    assert config._addresses("ALLOWED_ORIGINS") == []
