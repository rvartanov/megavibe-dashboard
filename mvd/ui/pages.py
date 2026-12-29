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

import gzip
import hashlib
import html
import json
import re
from pathlib import Path

from fastapi import HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import Headers
from starlette.types import Scope

from mvd.core import i18n

TYPES = {".js": "text/javascript", ".css": "text/css", ".json": "application/json"}
CODE = (".js", ".css")
FOREVER = "public, max-age=31536000, immutable"
_NAMED = re.compile(r"""(?<=["'`])/static/([A-Za-z0-9_./-]+\.(?:js|css|json))(?=["'`])""")
_TEXT = re.compile(r"\{\{([a-z.]+):(nl|en)\}\}")


class Release:
    """The page, scripts, styles and texts of this release, as they were at the start."""

    def __init__(self, folder: Path) -> None:
        files = {
            path.relative_to(folder).as_posix(): path.read_text(encoding="utf-8")
            for path in sorted(folder.rglob("*"))
            if path.suffix in CODE
        }
        for language in i18n.LANGUAGES:
            files[f"i18n/{language}.json"] = _texts(folder, language)
        page = (folder / "index.html").read_text(encoding="utf-8")
        digest = hashlib.sha256()
        for name, text in {**files, "index.html": page}.items():
            digest.update(f"{name}\0{len(text)}\0{text}".encode())
        self.version = digest.hexdigest()[:16]
        self.base = f"/static/v-{self.version}/"

        def own(text: str) -> str:
            return _NAMED.sub(lambda m: self.base + m[1] if m[1] in files else m[0], text)

        self._files = {name: own(text).encode("utf-8") for name, text in files.items()}
        # Packed once here. Only these public files: an answer with something secret in it is
        # never packed, because its size could then tell about the secret.
        self._packed = {name: gzip.compress(raw, 9, mtime=0) for name, raw in self._files.items()}
        self._page = _TEXT.sub(lambda m: html.escape(i18n.translate(m[1], m[2])), own(page))

    def index(self) -> HTMLResponse:
        """The page itself, never kept: it says which release is running."""
        return HTMLResponse(self._page, headers={"Cache-Control": "no-store"})

    def _send(self, name: str, headers: dict[str, str], packed: bool) -> Response:
        headers = {**headers, "Vary": "Accept-Encoding"}
        body = self._files[name]
        if packed:
            headers["Content-Encoding"] = "gzip"
            body = self._packed[name]
        return Response(body, media_type=TYPES[Path(name).suffix], headers=headers)

    def plain(self, name: str, known: str, packed: bool = False) -> Response | None:
        """A script or style by its plain name, for the browser to ask for every time;
        ``known`` is the ``If-None-Match`` it sent. None for any other file."""
        if name not in self._files:
            return None
        # Weak: packed or not, it is the same file.
        headers = {
            "Cache-Control": "no-cache",
            "ETag": f'W/"{self.version}"',
            "Vary": "Accept-Encoding",
        }
        if f'"{self.version}"' in known:
            return Response(status_code=304, headers=headers)
        return self._send(name, headers, packed)

    def file(self, version: str, name: str, request: Request) -> Response:
        if version != self.version or name not in self._files:
            # Also for another release: better no file than one that does not fit.
            raise HTTPException(404, "not found", headers={"Cache-Control": "no-store"})
        packed = takes_gzip(request.headers.get("accept-encoding", ""))
        return self._send(name, {"Cache-Control": FOREVER}, packed)


def _texts(folder: Path, language: str) -> str:
    """Every text of a page in one language: the design system's and MVD's own."""
    shell = folder / "ds" / "i18n" / f"{language}.json"
    texts = json.loads(shell.read_text(encoding="utf-8")) if shell.is_file() else {}
    texts.update(i18n.catalogue(language))
    return json.dumps(texts, ensure_ascii=False, separators=(",", ":"))


def takes_gzip(accepted: str) -> bool:
    """Whether an ``Accept-Encoding`` header allows gzip (``q=0`` refuses it)."""
    for part in accepted.lower().split(","):
        name, _, rest = part.partition(";")
        if name.strip() == "gzip":
            return not re.fullmatch(r"\s*q\s*=\s*0(\.0*)?\s*", rest)
    return False


class Static(StaticFiles):
    """``/static``: scripts and styles from the release, icons and the like from the disk."""

    def __init__(self, release: Release, folder: Path) -> None:
        super().__init__(directory=folder)
        self._release = release

    async def get_response(self, path: str, scope: Scope) -> Response:
        if scope["method"] in ("GET", "HEAD"):
            headers = Headers(scope=scope)
            packed = takes_gzip(headers.get("accept-encoding", ""))
            found = self._release.plain(path, headers.get("if-none-match", ""), packed)
            if found is not None:
                return found
        return await super().get_response(path, scope)
