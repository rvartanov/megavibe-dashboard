"""The page and its scripts under an address per release.

A browser may keep a script for as long as it likes, whatever a header asks: Safari on a phone
put scripts it still had next to new ones after an update, and showed an empty page. So the page
names its scripts and styles as ``/static/v-<hash>/...``, and so do the scripts among
themselves. Another release has other addresses, so two releases never meet in one page.

The files are read once, when MVD starts: an update puts new files on the disk while the old
MVD still answers, and those must not go out under the old address.

``/static/...`` without a hash stays for icons, and for a page from before an update that a
browser still shows: it asks for the plain ``app.js`` and gets this release's, which names the
rest by their address here. So such a page repairs itself.
"""

from __future__ import annotations

import hashlib
import html
import re
from pathlib import Path

from fastapi import HTTPException, Response
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.types import Scope

from mvd.core import i18n

TYPES = {".js": "text/javascript", ".css": "text/css"}
FOREVER = "public, max-age=31536000, immutable"
_NAMED = re.compile(r"""(?<=["'`])/static/([A-Za-z0-9_./-]+\.(?:js|css))(?=["'`])""")
_TEXT = re.compile(r"\{\{([a-z.]+):(nl|en)\}\}")


class Release:
    """The page, scripts and styles of this release, as they were at the start."""

    def __init__(self, folder: Path) -> None:
        files = {
            path.relative_to(folder).as_posix(): path.read_text(encoding="utf-8")
            for path in sorted(folder.rglob("*"))
            if path.suffix in TYPES
        }
        page = (folder / "index.html").read_text(encoding="utf-8")
        digest = hashlib.sha256()
        for name, text in {**files, "index.html": page}.items():
            digest.update(f"{name}\0{len(text)}\0{text}".encode())
        self.version = digest.hexdigest()[:16]
        self.base = f"/static/v-{self.version}/"

        def own(text: str) -> str:
            return _NAMED.sub(lambda m: self.base + m[1] if m[1] in files else m[0], text)

        self._files = {name: own(text) for name, text in files.items()}
        self._page = _TEXT.sub(lambda m: html.escape(i18n.translate(m[1], m[2])), own(page))

    def index(self) -> HTMLResponse:
        """The page itself, never kept: it says which release is running."""
        return HTMLResponse(self._page, headers={"Cache-Control": "no-store"})

    def plain(self, name: str, known: str) -> Response | None:
        """A script or style by its plain name, for the browser to ask for every time;
        ``known`` is the ``If-None-Match`` it sent. None for any other file."""
        text = self._files.get(name)
        if text is None:
            return None
        headers = {"Cache-Control": "no-cache", "ETag": f'"{self.version}"'}
        if headers["ETag"] in known:
            return Response(status_code=304, headers=headers)
        return Response(text, media_type=TYPES[Path(name).suffix], headers=headers)

    def file(self, version: str, name: str) -> Response:
        text = self._files.get(name) if version == self.version else None
        if text is None:
            # Also for another release: better no file than one that does not fit.
            raise HTTPException(404, "not found", headers={"Cache-Control": "no-store"})
        return Response(
            text,
            media_type=TYPES[Path(name).suffix],
            headers={"Cache-Control": FOREVER},
        )


class Static(StaticFiles):
    """``/static``: scripts and styles from the release, icons and the like from the disk."""

    def __init__(self, release: Release, folder: Path) -> None:
        super().__init__(directory=folder)
        self._release = release

    async def get_response(self, path: str, scope: Scope) -> Response:
        if scope["method"] in ("GET", "HEAD"):
            sent = dict(scope["headers"]).get(b"if-none-match", b"").decode("latin-1")
            found = self._release.plain(path, sent)
            if found is not None:
                return found
        return await super().get_response(path, scope)
