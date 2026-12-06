"""
Single Page App

Serves the built web app (frontend/dist). A page address that is not a file (the app's own routes) gets index.html, so
a reload on any screen works. The API's own addresses never get the page: an unknown /api, /ws or /health address stays
a plain 404, so a wrong API call is never answered with HTML and a 200.
"""

from starlette.exceptions import HTTPException
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

API_PREFIXES = ("api/", "ws/", "health", "internal/")


class SinglePageApp(StaticFiles):
    """StaticFiles that falls back to index.html for the web app's own addresses."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        if path.startswith(API_PREFIXES):
            raise HTTPException(status_code=404)
        try:
            return await super().get_response(path, scope)
        except HTTPException as error:
            if error.status_code != 404:
                raise
            return await super().get_response("index.html", scope)
