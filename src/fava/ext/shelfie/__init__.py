"""Shelfie extension for Fava.

The bc repository's file manager (Marvin, 2026-12-12: a
full-featured file management system for the repo, as its
own extension rather than part of Nest). It grows one
capability at a time; the first is browse the folders and search any file in the
repo by name and rename/move it in place -- including a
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
        """Template data: the current branch, for context."""
        return {"branch": core.current_branch(self.repo_path())}

    @extension_endpoint
    def files(self) -> Response:
        """GET endpoint: every file in the repo (tracked plus
        untracked), for the search box."""
        return jsonify(
            {"ok": True, "files": core.all_repo_files(self.repo_path())}
        )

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
