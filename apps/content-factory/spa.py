"""Serve the built web app (apps/factory-web -> dist) at /app/ with SPA fallback.

Mounted by ``main.py`` with ``app.include_router(spa.router)``. The auth middleware in main.py
runs first, so /app/* is never served without the key: an HTML page view without the cookie is
redirected to /login, any other request (JS, CSS, fonts) gets 401.

* ``/app``                 -> 307 to ``/app/``
* ``/app/assets/<file>``   -> the hashed build file, cached for a year (immutable)
* ``/app/<other file>``    -> that file from dist when it exists (favicon etc.)
* ``/app/<route>``         -> index.html (client-side routing), never cached
* a missing ``assets/`` file is a real 404, never index.html (a stale tab must not get HTML as JS)
"""
from __future__ import annotations

import os
import pathlib

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, RedirectResponse

router = APIRouter()

DIST = pathlib.Path(os.environ.get("FACTORY_WEB_DIST", str(pathlib.Path(__file__).parent / "web")))
_IMMUTABLE = "public, max-age=31536000, immutable"
_NO_CACHE = "no-cache"


def _inside(path: pathlib.Path, root: pathlib.Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _index() -> FileResponse:
    index = DIST / "index.html"
    if not index.is_file():
        raise HTTPException(503, "the new app is not built into this image")
    return FileResponse(index, media_type="text/html", headers={"Cache-Control": _NO_CACHE})


@router.get("/app", include_in_schema=False)
def app_root_redirect():
    return RedirectResponse("/app/", status_code=307)


@router.get("/app/{path:path}", include_in_schema=False)
def app_file(path: str):
    if not path or path.endswith("/"):
        return _index()
    if "\\" in path or "\x00" in path or ".." in path.split("/"):
        raise HTTPException(404)
    root = DIST.resolve()
    try:
        target = (root / path).resolve()
    except (OSError, ValueError):
        raise HTTPException(404)
    if _inside(target, root) and target.is_file():
        cache = _IMMUTABLE if path.startswith("assets/") else _NO_CACHE
        return FileResponse(target, headers={"Cache-Control": cache})
    if path.startswith("assets/") or "." in path.rsplit("/", 1)[-1]:
        raise HTTPException(404)  # a missing file, not a client route
    return _index()
