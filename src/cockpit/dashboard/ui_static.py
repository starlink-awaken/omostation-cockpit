"""Serve reviewed Cockpit UI build assets separately from the SPA shell."""

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

_PUBLIC_FILES = frozenset({"favicon.ico", "favicon.svg", "icons.svg", "robots.txt"})
_PUBLIC_DIRECTORIES = ("assets", "fonts")


def _public_file(dist: Path, name: str) -> Path | None:
    """Only the named top-level public file; never follow a site-bound symlink."""
    candidate = dist / name
    if candidate.is_symlink() or not candidate.is_file() or candidate.resolve().parent != dist.resolve():
        return None
    return candidate


def mount_ui(app: FastAPI, dist: Path) -> None:
    """Attach public static resources after the operator/API routes.

    Unmatched page routes intentionally keep SPA deep-link behavior. Missing API or
    public asset routes are genuine 404 responses, not HTML masquerading as data.
    The distribution can be absent on CLI-only installations.
    """
    if not dist.is_dir():
        return
    for name in _PUBLIC_DIRECTORIES:
        directory = dist / name
        if directory.is_dir() and not directory.is_symlink():
            app.mount(f"/{name}", StaticFiles(directory=str(directory)), name=f"cockpit_ui_{name}")

    @app.get("/{path:path}")
    async def spa_fallback(path: str):
        if path in _PUBLIC_FILES:
            resource = _public_file(dist, path)
            if resource is None:
                raise HTTPException(status_code=404, detail="Not Found")
            return FileResponse(str(resource))
        if path.split("/", 1)[0] in {"api", *_PUBLIC_DIRECTORIES}:
            raise HTTPException(status_code=404, detail="Not Found")
        index = _public_file(dist, "index.html")
        if index is None:
            raise HTTPException(status_code=404, detail="Not Found")
        return FileResponse(str(index))
