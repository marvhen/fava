"""Markdown extension for Fava.

A page to view and edit the Markdown files kept beside a book --
notes, plans and other .md files in the ledger's own folder --
with a real Markdown editor instead of the Beancount source
editor. The editor is EasyMDE (vendored in this extension's
static/ folder together with the Font Awesome 4 icons its
toolbar uses, so nothing is loaded from a CDN): toolbar, syntax
highlighting, and a live or side-by-side rendered preview.

Endpoints:

- ``files`` (GET): the .md files in the ledger folder.
- ``read`` (GET, ?name=): one file's contents and its sha256.
- ``save`` (POST): write a file, guarded by that sha256 -- a
  save whose sha no longer matches the file on disk is refused,
  so an outside edit is never clobbered. A new file is created
  when the sha is empty and the name does not exist yet.
- ``asset`` (GET, ?name=): the vendored EasyMDE/Font Awesome
  files, whitelisted by name.

Only bare .md file names directly in the ledger folder are
reachable -- no subfolders, no other extensions, nothing outside
the folder.

Enable in a beancount file with::

    2026-01-01 custom "fava-extension" "fava.ext.markdown"
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from flask import Response
from flask import jsonify
from flask import request as http_request
from flask import send_from_directory

from fava.ext import extension_endpoint
from fava.ext import FavaExtensionBase

if TYPE_CHECKING:  # pragma: no cover
    from typing import Any

STATIC_DIR = Path(__file__).parent / "static"

ASSETS = {
    "easymde.min.js": "text/javascript",
    "easymde.min.css": "text/css",
    "font-awesome.min.css": "text/css",
    "fontawesome-webfont.woff2": "font/woff2",
    "fontawesome-webfont.woff": "font/woff",
}


def _sha256_str(source: str) -> str:
    return hashlib.sha256(source.encode("utf-8")).hexdigest()


def _size_text(size: int) -> str:
    if size >= 1_000_000:
        return f"{size / 1_000_000:.1f} MB"
    return f"{size / 1_000:.0f} KB"


class Markdown(FavaExtensionBase):
    """View and edit the Markdown files beside the book."""

    report_title = "Markdown"

    has_js_module = True

    def _folder(self) -> Path:
        return Path(self.ledger.beancount_file_path).parent

    def _md_path(self, name: object) -> Path | None:
        """The path for a bare .md file name in the ledger folder.

        Anything else -- path separators, other extensions, a
        name that resolves outside the folder -- is refused.
        """
        if not isinstance(name, str) or not name:
            return None
        if Path(name).name != name or name.lower().endswith(".md") is False:
            return None
        folder = self._folder().resolve()
        path = (folder / name).resolve()
        if path.parent != folder:
            return None
        return path

    def _file_list(self) -> list[dict[str, Any]]:
        folder = self._folder()
        files: list[dict[str, Any]] = []
        if folder.is_dir():
            for path in sorted(folder.glob("*.md")) + sorted(
                folder.glob("*.MD")
            ):
                if not path.is_file():
                    continue
                stat = path.stat()
                files.append(
                    {
                        "name": path.name,
                        "size_text": _size_text(stat.st_size),
                        "mtime_text": datetime.fromtimestamp(
                            stat.st_mtime
                        ).strftime("%b %d, %H:%M"),
                    }
                )
        files.sort(key=lambda entry: entry["name"].lower())
        return files

    def files_data(self) -> dict[str, Any]:
        """The .md files, for the template's initial render."""
        return {"files": self._file_list()}

    @extension_endpoint
    def files(self) -> Response:
        """GET endpoint: the .md files in the ledger folder."""
        return jsonify({"ok": True, "files": self._file_list()})

    @extension_endpoint
    def read(self) -> Response:
        """GET endpoint: one file's contents and sha256."""
        path = self._md_path(http_request.args.get("name"))
        if path is None:
            return jsonify({"ok": False, "error": "Not a Markdown file here."})
        if not path.is_file():
            return jsonify({"ok": False, "error": "No such file."})
        try:
            source = path.read_text("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            return jsonify({"ok": False, "error": f"Could not read it: {exc}"})
        return jsonify(
            {
                "ok": True,
                "name": path.name,
                "source": source,
                "sha256sum": _sha256_str(source),
            }
        )

    @extension_endpoint("save", ["POST"])
    def save(self) -> Response:
        """POST endpoint: write a file, guarded by its sha256."""
        body = http_request.get_json(silent=True) or {}
        path = self._md_path(body.get("name"))
        if path is None:
            return jsonify({"ok": False, "error": "Not a Markdown file here."})
        source = body.get("source")
        if not isinstance(source, str):
            return jsonify({"ok": False, "error": "Nothing to save."})
        sha = body.get("sha256sum") or ""
        if path.is_file():
            try:
                current = path.read_text("utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                return jsonify(
                    {"ok": False, "error": f"Could not read it: {exc}"}
                )
            if _sha256_str(current) != sha:
                return jsonify(
                    {
                        "ok": False,
                        "error": "The file changed on disk since you "
                        "opened it -- reload before saving.",
                    }
                )
        elif sha:
            return jsonify(
                {"ok": False, "error": "That file no longer exists."}
            )
        try:
            path.write_text(source, "utf-8")
        except OSError as exc:
            return jsonify({"ok": False, "error": f"Could not save: {exc}"})
        return jsonify({"ok": True, "sha256sum": _sha256_str(source)})

    @extension_endpoint
    def asset(self) -> Response:
        """GET endpoint: the vendored EasyMDE/Font Awesome files."""
        name = http_request.args.get("name") or ""
        if name not in ASSETS:
            return Response("not found", status=404)
        response = send_from_directory(STATIC_DIR, name)
        response.headers["Content-Type"] = ASSETS[name]
        return response
