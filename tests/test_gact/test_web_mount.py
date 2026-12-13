"""The web UI mount: SPA history routes get the shell, unknown API paths stay JSON 404s."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from clio_agent.gact.error_middleware import install_error_envelope
from clio_agent.gact.web_mount import mount_web_ui


def _client(web_dir: Path | None) -> TestClient:
    app = FastAPI()
    install_error_envelope(app)

    @app.get("/v1/health")
    def health() -> dict[str, bool]:
        return {"healthy": True}

    mount_web_ui(app, str(web_dir) if web_dir else None)
    return TestClient(app)


def _bundle(tmp_path: Path) -> Path:
    (tmp_path / "index.html").write_text("<html>shell</html>")
    (tmp_path / "app.js").write_text("console.log(1)")
    return tmp_path


def test_spa_routes_and_assets_are_served(tmp_path: Path) -> None:
    client = _client(_bundle(tmp_path))

    assert client.get("/").text == "<html>shell</html>"
    assert client.get("/sessions/abc").text == "<html>shell</html>"
    assert client.get("/app.js").text == "console.log(1)"
    assert client.get("/v1/health").json() == {"healthy": True}


def test_unknown_api_path_is_a_json_404_not_the_shell(tmp_path: Path) -> None:
    client = _client(_bundle(tmp_path))

    response = client.get("/v1/no-such-route")

    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/json")


def test_nothing_is_mounted_without_a_built_bundle(tmp_path: Path) -> None:
    assert _client(None).get("/").status_code == 404
    assert _client(tmp_path).get("/").status_code == 404


def test_a_windows_style_api_path_is_still_a_json_404(tmp_path: Path) -> None:
    """Starlette hands the static mount the path in the system's form: ``v1\\...`` on Windows."""
    import asyncio

    import pytest
    from starlette.exceptions import HTTPException

    from clio_agent.gact.web_mount import SPAStaticFiles

    files = SPAStaticFiles(directory=str(_bundle(tmp_path)), html=True)
    scope = {"type": "http", "method": "GET", "headers": []}
    for path in ("v1\\no-such-route", "v1/no-such-route", "v1"):
        with pytest.raises(HTTPException) as refused:
            asyncio.run(files.get_response(path, scope))
        assert refused.value.status_code == 404
    shell = asyncio.run(files.get_response("sessions\\abc", scope))
    assert Path(shell.path).name == "index.html"


def test_routes_mounted_after_boot_stay_ahead_of_the_web_ui(tmp_path: Path) -> None:
    """The web UI is a Mount at "/" (stored path ""), and a route added later must still win."""
    from clio_agent.gact.lazy_routes import DeferredRoutes

    app = FastAPI()
    install_error_envelope(app)
    mount_web_ui(app, str(_bundle(tmp_path)))

    @app.get("/v1/late")
    def late() -> dict[str, bool]:
        return {"late": True}

    DeferredRoutes(app, deps=None, session_store_path=tmp_path / "sessions.json")._keep_spa_last()

    assert app.router.routes[-1].name == "web"
    client = TestClient(app)
    assert client.get("/v1/late").json() == {"late": True}
    assert client.get("/sessions/abc").text == "<html>shell</html>"
