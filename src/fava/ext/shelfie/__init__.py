"""Shelfie extension for Fava.

The bc repository's file manager (Marvin, 2026-12-12: a
full-featured file management system for the repo, as its
own extension rather than part of Nest). It grows one
capability at a time; the first is browse the folders and search any file in the
repo by name and rename/move it in place -- including a
clean tracked document. Since 2026-12-28 the page opens
on the current book's payee folders (f/<book>/), grouped
A-Z, with a document previewer below the existing layout
(desktop and mobile), modeled on fava's documents page;
browsing the
whole repo tree is an explicit mode. Renaming covers a
clean tracked document, which neither Nest's change
cards nor a phone git client could rename without cloning
the whole repo.

The mechanics live in ``fava.ext.nest.core`` (shared with
Nest and Muse's staging scripts): path validation,
collision refusal, git mv staging for tracked files, and
doc-n reference rewriting in the bean files. This module
is only the page and its endpoints.

Endpoints:

- ``files`` (GET): every file in the repo, tracked plus
  untracked, for the search box.
- ``file`` (GET, ?path=, &download=1): one listed file's
  working-tree bytes, to open in the browser or download
  (Marvin, 2026-12-15: search found the file but offered no
  way to open it). Serving matches Nest's ``file`` endpoint
  through the shared core helpers, HEIC-to-JPEG included.
- ``file-rename`` (POST, {"path", "new_path"}): rename/move
  one file; returns the doc references updated and any
  warnings (ambiguous references left unchanged, bean files
  left unstaged because they already had unstaged edits).

Enable in a beancount file with::

    2026-01-01 custom "fava-extension" "fava.ext.shelfie"
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import quote

from flask import Response
from flask import jsonify
from flask import request

from fava.ext import extension_endpoint
from fava.ext import FavaExtensionBase
from fava.ext.nest import core

if TYPE_CHECKING:  # pragma: no cover
    from typing import Any


class Shelfie(FavaExtensionBase):
    """Search and browse the repo's files by name; rename/move in place."""

    report_title = "Shelfie"

    has_js_module = True

    def repo_path(self) -> Path:
        """Git repository that contains the ledger file."""
        if isinstance(self.config, dict) and self.config.get("repo_path"):
            return Path(self.config["repo_path"])
        return Path(self.ledger.beancount_file_path).resolve().parent.parent

    def shelfie_data(self) -> dict[str, Any]:
        """Template data: the current branch, for context,
        and this book's prefix (ledger stem minus the year,
        e.g. mb26 -> mb) so the page can open on the book's
        payee folders f/<book>/ (Marvin, 2026-12-28)."""
        stem = Path(self.ledger.beancount_file_path).stem
        book = stem.removesuffix("All").rstrip("0123456789")
        return {
            "branch": core.current_branch(self.repo_path()),
            "book": book,
        }

    @extension_endpoint
    def files(self) -> Response:
        """GET endpoint: every file in the repo (tracked plus
        untracked), for the search box."""
        return jsonify(
            {"ok": True, "files": core.all_repo_files(self.repo_path())}
        )

    @extension_endpoint
    def file(self) -> Response:
        """GET endpoint: one listed file's bytes, to open or
        download. Only paths the ``files`` list carries may
        be served (core.repo_file_bytes enforces it)."""
        path = request.args.get("path", "")
        try:
            data = core.repo_file_bytes(self.repo_path(), path)
        except core.BranchError as err:
            return Response(str(err), status=400)
        if data is None:
            return Response("not found", status=404)
        data, mimetype, name = core.file_serve_parts(
            path, data, request.args.get("download") == "1"
        )
        if name is not None:
            fallback = (
                name.encode("ascii", "ignore").decode().replace('"', "")
            )
            return Response(
                data,
                mimetype=mimetype,
                headers={
                    "Content-Disposition": (
                        f'attachment; filename="{fallback}"; '
                        f"filename*=UTF-8''{quote(name)}"
                    )
                },
            )
        return Response(data, mimetype=mimetype)

    @extension_endpoint("file-rename", ["POST"])
    def file_rename(self) -> Response:
        """POST endpoint: rename/move one file in the working
        tree; doc references are updated with it."""
        data = request.get_json(force=True)
        try:
            result = core.rename_file(
                self.repo_path(),
                str(data.get("path", "")),
                str(data.get("new_path", "")),
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})
