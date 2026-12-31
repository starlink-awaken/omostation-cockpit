"""Hermetic real HTTP responses for the static build / SPA boundary."""

from fastapi import FastAPI
from fastapi.testclient import TestClient

from cockpit.dashboard.ui_static import mount_ui


def app_with_ui(dist):
    app = FastAPI()

    @app.get("/api/health")
    def health():
        return {"ok": True}

    mount_ui(app, dist)
    return TestClient(app)


def test_root_public_assets_use_their_actual_bytes(tmp_path):
    (tmp_path / "index.html").write_text("<html>shell</html>")
    assets = {"favicon.svg": b"<svg/>", "icons.svg": b"<svg>icons</svg>", "robots.txt": b"User-agent: *\n"}
    for name, content in assets.items():
        (tmp_path / name).write_bytes(content)
    client = app_with_ui(tmp_path)
    for name, content in assets.items():
        result = client.get(f"/{name}")
        assert result.status_code == 200 and result.content == content
        assert "text/html" not in result.headers["content-type"]
    assert client.get("/favicon.ico").status_code == 404


def test_fonts_and_built_assets_are_static_with_real_404s(tmp_path):
    (tmp_path / "index.html").write_text("<html>shell</html>")
    for folder, name, content in (("fonts", "sample.woff2", b"font"), ("assets", "app.js", b"js")):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / name).write_bytes(content)
    client = app_with_ui(tmp_path)
    assert client.get("/fonts/sample.woff2").content == b"font"
    assert client.get("/assets/app.js").content == b"js"
    assert client.get("/fonts/missing.woff2").status_code == 404
    assert client.get("/assets/missing.js").status_code == 404


def test_missing_static_directories_do_not_fall_through(tmp_path):
    (tmp_path / "index.html").write_text("<html>shell</html>")
    client = app_with_ui(tmp_path)
    for path in ("/assets/missing.js", "/fonts/missing.woff2", "/favicon.svg", "/robots.txt", "/api/unknown", "/api"):
        result = client.get(path)
        assert result.status_code == 404
        assert "text/html" not in result.headers["content-type"]
    assert client.get("/api/health").json() == {"ok": True}
    assert client.get("/operator/deep-link").text == "<html>shell</html>"
    assert client.get("/").text == "<html>shell</html>"


def test_unregistered_top_level_files_and_site_bound_links_are_not_served(tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html>shell</html>")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "sample.svg").write_bytes(b"private fixture")
    (dist / "favicon.svg").symlink_to(outside / "sample.svg")
    (dist / "fonts").symlink_to(outside, target_is_directory=True)
    (dist / "not-public.txt").write_bytes(b"not public")
    client = app_with_ui(dist)
    assert client.get("/favicon.svg").status_code == 404
    assert client.get("/fonts/sample.svg").status_code == 404
    assert client.get("/not-public.txt").text == "<html>shell</html>"


def test_symlink_inside_public_folder_cannot_escape(tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html>shell</html>")
    (dist / "assets").mkdir()
    outside = tmp_path / "outside.js"
    outside.write_bytes(b"outside fixture")
    (dist / "assets" / "link.js").symlink_to(outside)
    assert app_with_ui(dist).get("/assets/link.js").status_code == 404


def test_missing_or_incomplete_distribution_reports_404(tmp_path):
    client = app_with_ui(tmp_path)
    assert client.get("/").status_code == 404
    assert client.get("/deep-link").status_code == 404
    assert client.get("/api/health").status_code == 200
    absent = app_with_ui(tmp_path / "absent")
    assert absent.get("/").status_code == 404
    assert absent.get("/api/health").status_code == 200
