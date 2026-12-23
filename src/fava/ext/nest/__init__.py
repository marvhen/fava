"""Nest extension for Fava.

Shows the bc repository's branches on their own page and switches
between them under Marvin's branch rules (see
``fava.ext.nest.core`` for the rules and the shared
implementation, which Muse's staging scripts also use):

* fava displays the branch checked out in the single bc clone, so
  switching branches here changes everything fava shows, with parse
  errors reported the normal fava way.
* Creating a branch names it ``b<N>`` (the highest existing b
  number + 1) and keeps it local; a branch is pushed, and its PR
  opened, only when the user pushes it from this page.
* Switching checks a branch out as it is; commits accumulate on a
  branch, and entries can be committed one at a time, together
  with the files their doc-n metadata points at.

The page also carries a change viewer: every file the current
branch changes relative to main, with its full unified diff for
text files; PDFs and images render inline instead, and anything
else is offered as a download.

Enable in a beancount file with::

    2026-01-01 custom "fava-extension" "fava.ext.nest"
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


class Nest(FavaExtensionBase):
    """Change or create the branch fava is displaying."""

    report_title = "Nest"

    has_js_module = True

    def repo_path(self) -> Path:
        """Git repository that contains the ledger file."""
        if isinstance(self.config, dict) and self.config.get("repo_path"):
            return Path(self.config["repo_path"])
        return Path(self.ledger.beancount_file_path).resolve().parent.parent

    def picker_repo(self) -> Path:
        """The repo the picker operates on: always the clone fava
        displays. (Worktree targeting was removed when Marvin
        stopped using side worktrees.)"""
        return self.repo_path()

    def picker_data(self) -> dict[str, Any]:
        """Everything the report template needs (local reads only)."""
        repo = self.picker_repo()
        merging = core.merge_in_progress(repo)
        stashes = core.stash_list(repo)
        links = core.stash_links()["links"]
        for entry in stashes:
            entry["files"] = core.stash_files(repo, entry["commit"])
            # Committed documents the stash's bean changes link
            # to, previewed inline in the stash (Marvin,
            # 2026-12-12) instead of copied under t/.
            entry["linked_docs"] = core.stash_linked_docs(
                repo, entry["commit"], entry["files"]
            )
            entry["links"] = core.stash_links_for(
                entry["name"], links
            )
            # The hierarchical checklist that replaced the
            # message list and heading badges (Marvin,
            # 2026-12-21).
            entry["checks"] = core.stash_checks(
                repo, entry, entry["files"], entry["linked_docs"]
            )
            # The message log itself stays (Send to Muse
            # writes it, queue order reads it); it is just
            # no longer displayed. Rendering backfills the
            # creation entry if missing.
            entry["log"] = core.stash_log_for_stash(repo, entry)
        # Revolving-door queue: oldest activity on top, any
        # change (message, result, rebuild) to the bottom.
        stashes = core.sort_stashes_queue(repo, stashes)
        return {
            "check_definitions": core.stash_check_definitions(),
            "stashes": stashes,
            "stash_links": links,
            "current": core.current_branch(repo),
            "dirty": core.is_dirty(repo),
            "merge_in_progress": merging,
            "conflicts": core.conflicted_files(repo) if merging else [],
            "branches": core.branch_info(repo),
            "commits": core.branch_commits(repo),
            "changes": core.uncommitted_files(repo),
            "staged": core.staged_files(repo),
            "submitted": core.submitted_files(repo),
            "stash_submitted": core.submitted_stash_files(repo),
            "payees": core.payee_folders(repo),
            "narratives": core.payee_narratives(repo),
            "books": core.book_names(repo),
            "accounts": {
                book: core.book_accounts(repo, book)
                for book in core.book_names(repo)
            },
        }

    @extension_endpoint
    def current(self) -> Response:
        """GET endpoint: the checked-out branch (for the header link)."""
        repo = self.repo_path()
        return jsonify(
            {
                "branch": core.current_branch(repo),
                "branches": core.local_branches(repo),
                "branch_worktrees": core.branch_worktrees(repo),
                "current_deletable": core.current_deletable(repo),
            }
        )

    @extension_endpoint
    def state(self) -> Response:
        """GET endpoint: the full picker state."""
        return jsonify(self.picker_data())

    @extension_endpoint
    def stash_order(self) -> Response:
        """GET endpoint: stash commit hashes in revolving-door
        queue order, so the page can re-sort its stash cards
        in place after a message send (Marvin, 2026-12-13)
        without reloading -- picker_data() would recompute
        every book's accounts and every stash's files just to
        learn the order."""
        repo = self.picker_repo()
        stashes = core.sort_stashes_queue(
            repo, core.stash_list(repo)
        )
        return jsonify(
            {
                "ok": True,
                "order": [entry["commit"] for entry in stashes],
            }
        )

    @extension_endpoint
    def plaid_transactions(self) -> Response:
        """GET endpoint: the saved Plaid transactions file's
        text, for the stash cards' browse button."""
        return jsonify(
            {
                "ok": True,
                "text": core.plaid_transactions_text(self.picker_repo()),
            }
        )

    @extension_endpoint("switch", ["POST"])
    def switch(self) -> Response:
        """POST endpoint: switch to the named branch."""
        data = request.get_json(force=True)
        name = str(data.get("branch", ""))
        if name not in core.local_branches(self.picker_repo()):
            return jsonify({"ok": False, "error": f"no such branch: {name}"})
        try:
            result = core.switch_to(self.picker_repo(), name)
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("delete-current", ["POST"])
    def delete_current(self) -> Response:
        """POST endpoint: delete the checked-out branch if empty."""
        try:
            result = core.delete_current_branch(self.picker_repo())
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("create", ["POST"])
    def create(self) -> Response:
        """POST endpoint: create the next b<N> branch (local only)."""
        try:
            result = core.create_branch(self.picker_repo())
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("push", ["POST"])
    def push(self) -> Response:
        """POST endpoint: push the current branch and open its PR."""
        try:
            result = core.push_branch(self.picker_repo())
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("delete", ["POST"])
    def delete(self) -> Response:
        """POST endpoint: delete a branch that has no changes."""
        data = request.get_json(force=True)
        name = str(data.get("branch", ""))
        try:
            result = core.delete_branch(self.picker_repo(), name)
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("file-delete", ["POST"])
    def file_delete(self) -> Response:
        """POST endpoint: delete a changed file from this branch."""
        data = request.get_json(force=True)
        try:
            result = core.delete_file(self.picker_repo(), str(data.get("path", "")))
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("file-rename", ["POST"])
    def file_rename(self) -> Response:
        """POST endpoint: rename a changed file on this branch."""
        data = request.get_json(force=True)
        try:
            result = core.rename_file(
                self.picker_repo(),
                str(data.get("path", "")),
                str(data.get("new_path", "")),
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("file-move", ["POST"])
    def file_move(self) -> Response:
        """POST endpoint: move a changed file to another pr branch."""
        data = request.get_json(force=True)
        try:
            result = core.move_file(
                self.picker_repo(),
                str(data.get("path", "")),
                str(data.get("target", "")),
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("file-submit", ["POST"])
    def file_submit(self) -> Response:
        """POST endpoint: submit a changed file to Muse to decipher."""
        data = request.get_json(force=True)
        try:
            result = core.submit_file(
                self.picker_repo(), str(data.get("path", ""))
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("send-to-Muse", ["POST"])
    def send_to_claude(self) -> Response:
        """POST endpoint: send Marvin's message, with the
        context of the stash/file he sent it from, to Muse
        through the file-submit queue (kind context-message)."""
        data = request.get_json(force=True)
        context = data.get("context") or {}
        if not isinstance(context, dict):
            context = {}
        # The ledger this page belongs to is server-known;
        # trust it over anything the page sent.
        context = {
            **context,
            "book": Path(self.ledger.beancount_file_path).stem,
        }
        try:
            result = core.send_context_message(
                self.picker_repo(),
                str(data.get("message", "")),
                context,
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint
    def quick_fill(self) -> Response:
        """GET endpoint: the Send to Muse form's quick fill
        messages. The config file lives beside the file-submit
        queue on mhm; its path rides along so the editor can
        show where to edit it directly."""
        return jsonify({"ok": True, **core.quick_fill_messages()})

    @extension_endpoint("quick-fill-save", ["POST"])
    def quick_fill_save(self) -> Response:
        """POST endpoint: rewrite the quick fill messages from
        the inline editor (one message per line)."""
        data = request.get_json(force=True)
        try:
            result = core.save_quick_fill_messages(
                str(data.get("text", ""))
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint
    def stash_links(self) -> Response:
        """GET endpoint: the stash action-row links (label,
        url, match) from the config file beside the
        file-submit queue; its path rides along so the
        editor can show where to edit it directly."""
        return jsonify({"ok": True, **core.stash_links()})

    @extension_endpoint("stash-links-save", ["POST"])
    def stash_links_save(self) -> Response:
        """POST endpoint: rewrite the stash links from the
        inline editor (one label | url | match per line)."""
        data = request.get_json(force=True)
        try:
            result = core.save_stash_links(
                str(data.get("text", ""))
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("bulk-delete", ["POST"])
    def bulk_delete(self) -> Response:
        """POST endpoint: delete several changed files at once."""
        data = request.get_json(force=True)
        paths = [str(p) for p in data.get("paths", [])]
        result = core.bulk_delete_files(self.picker_repo(), paths)
        return jsonify({"ok": True, **result})

    @extension_endpoint("bulk-submit", ["POST"])
    def bulk_submit(self) -> Response:
        """POST endpoint: submit several files to Muse at once."""
        data = request.get_json(force=True)
        paths = [str(p) for p in data.get("paths", [])]
        result = core.bulk_submit_files(self.picker_repo(), paths)
        return jsonify({"ok": True, **result})

    @extension_endpoint("bulk-submit-together", ["POST"])
    def bulk_submit_together(self) -> Response:
        """POST endpoint: submit several files to Muse as one
        entry with all of them as its documents."""
        data = request.get_json(force=True)
        paths = [str(p) for p in data.get("paths", [])]
        try:
            result = core.submit_files_together(self.picker_repo(), paths)
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("commits", ["POST"])
    def commits(self) -> Response:
        """POST endpoint: the current branch's commits ahead of
        main, newest first, each with the files it touched."""
        try:
            result = core.branch_commits(self.picker_repo())
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("commit-diff", ["POST"])
    def commit_diff(self) -> Response:
        """POST endpoint: the diff one of the current branch's
        commits made to one file."""
        data = request.get_json(force=True)
        try:
            result = core.commit_file_diff(
                self.picker_repo(),
                str(data.get("hash", "")),
                str(data.get("path", "")),
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("soft-reset", ["POST"])
    def soft_reset(self) -> Response:
        """POST endpoint: undo the given commit and every commit
        after it on the current branch, keeping their changes as
        uncommitted changes (git reset --soft to its parent)."""
        data = request.get_json(force=True)
        try:
            result = core.soft_reset(
                self.picker_repo(), str(data.get("hash", ""))
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("move-tip", ["POST"])
    def move_tip(self) -> Response:
        """POST endpoint: move the current branch's tip commit
        to another branch, where its changes land as staged
        changes, and delete the commit from this branch."""
        data = request.get_json(force=True)
        try:
            result = core.move_tip_commit(
                self.picker_repo(),
                str(data.get("hash", "")),
                str(data.get("target", "")),
                str(data.get("mode", "pick")),
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("create-entry", ["POST"])
    def create_entry(self) -> Response:
        """POST endpoint: create one entry for the given files,
        filing them under the entry's canonical name and appending
        the entry to the book's bean file for the entry's year."""
        data = request.get_json(force=True)
        paths = [str(p) for p in data.get("paths", [])]
        try:
            result = core.create_entry(
                self.picker_repo(),
                paths,
                str(data.get("book", "")),
                str(data.get("date", "")),
                str(data.get("amount", "")),
                str(data.get("payee", "")),
                str(data.get("narrative", "")),
                str(data.get("from_account", "")),
                str(data.get("to_account", "")),
                [str(s) for s in data.get("doc_styles", [])] or None,
                plaid_lines=data.get("plaid_lines", ""),
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        # The created entry and its documents are staged at
        # once, so they land in the staged changes section for
        # review and committing. A staging failure does not undo
        # the creation; it is reported alongside it.
        try:
            result["staged_entry"] = core.stage_created_entry(
                self.picker_repo(), result
            )
        except core.BranchError as err:
            result["stage_error"] = str(err)
        return jsonify({"ok": True, **result})

    @extension_endpoint("create-balance", ["POST"])
    def create_balance(self) -> Response:
        """POST endpoint: create one balance directive for
        the given files, filing them under the account's
        folder and inserting the directive into the
        account's ;#region section of the book's bean
        file for the date's year."""
        data = request.get_json(force=True)
        paths = [str(p) for p in data.get("paths", [])]
        try:
            result = core.create_balance(
                self.picker_repo(),
                paths,
                str(data.get("book", "")),
                str(data.get("date", "")),
                str(data.get("amount", "")),
                str(data.get("account", "")),
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        # The created directive and its documents are staged
        # at once, as create-entry's are; a staging failure
        # does not undo the creation.
        try:
            result["staged_entry"] = core.stage_created_entry(
                self.picker_repo(), result
            )
        except core.BranchError as err:
            result["stage_error"] = str(err)
        return jsonify({"ok": True, **result})

    @extension_endpoint("stash-create-balance", ["POST"])
    def stash_create_balance(self) -> Response:
        """POST endpoint: create one balance directive
        inside a stash from documents the stash holds,
        filing them under the account's folder in the
        stash and inserting the directive into the
        account's ;#region section of the bean file in
        the stash."""
        data = request.get_json(force=True)
        docs = [
            {
                "path": str(d.get("path", "")),
                "style": str(d.get("style", "full")),
            }
            for d in data.get("docs", [])
            if isinstance(d, dict)
        ]
        try:
            result = core.stash_create_balance(
                self.picker_repo(),
                str(data.get("hash", "")),
                book=str(data.get("book", "")),
                date=str(data.get("date", "")),
                amount=str(data.get("amount", "")),
                account=str(data.get("account", "")),
                docs=docs,
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("stage", ["POST"])
    def stage(self) -> Response:
        """POST endpoint: stage files (a bean file stages whole)."""
        data = request.get_json(force=True)
        paths = [str(p) for p in data.get("paths", [])]
        try:
            result = core.stage_files(self.picker_repo(), paths)
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("stash-selected", ["POST"])
    def stash_selected(self) -> Response:
        """POST endpoint: stash the selected files' changes
        under a chosen name. unstaged=True takes the
        working-tree content instead of the staged layer."""
        data = request.get_json(force=True)
        paths = [str(p) for p in data.get("paths", [])]
        try:
            result = core.stash_selected(
                self.picker_repo(),
                paths,
                str(data.get("name", "")),
                unstaged=bool(data.get("unstaged")),
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("stash-pop", ["POST"])
    def stash_pop(self) -> Response:
        """POST endpoint: apply a stash entry (by commit hash)
        and drop it."""
        data = request.get_json(force=True)
        try:
            result = core.stash_pop(
                self.picker_repo(), str(data.get("hash", ""))
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("stash-apply-commit", ["POST"])
    def stash_apply_commit(self) -> Response:
        """POST endpoint: apply a stash entry (by commit hash)
        and commit what it held, as one commit named after
        the stash; a failure at either step puts everything
        back into the stash."""
        data = request.get_json(force=True)
        try:
            result = core.stash_apply_commit(
                self.picker_repo(), str(data.get("hash", ""))
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("stash-drop", ["POST"])
    def stash_drop(self) -> Response:
        """POST endpoint: drop a stash entry (by commit hash)."""
        data = request.get_json(force=True)
        try:
            result = core.stash_drop(
                self.picker_repo(), str(data.get("hash", ""))
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("stash-add", ["POST"])
    def stash_add(self) -> Response:
        """POST endpoint: add the selected files' staged
        changes to an existing stash entry (the stash form's
        target dropdown) instead of a new one. unstaged=True
        takes the working-tree content instead."""
        data = request.get_json(force=True)
        paths = [str(p) for p in data.get("paths", [])]
        try:
            result = core.stash_add(
                self.picker_repo(),
                paths,
                str(data.get("target", "")),
                unstaged=bool(data.get("unstaged")),
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("stash-badge-cycle", ["POST"])
    def stash_badge_cycle(self) -> Response:
        """POST endpoint: advance a readiness badge's
        manual override one step in the tap cycle (auto ->
        red -> yellow -> green -> na -> auto; from auto
        red the first tap lands on yellow) for a stash
        (by name). A check change, so it touches the
        stash log and sends the stash to the bottom of
        the queue (Marvin, 2026-12-23)."""
        data = request.get_json(force=True)
        try:
            result = core.stash_badge_cycle(
                str(data.get("name", "")),
                str(data.get("badge", "")),
                str(data.get("base_state", "")) or None,
                repo=self.picker_repo(),
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("stash-badge-set", ["POST"])
    def stash_badge_set(self) -> Response:
        """POST endpoint: set a readiness badge's manual
        override to the explicit state the page settled
        on after debouncing taps (red/yellow/green/na, or
        auto to clear). A check change, so it touches
        the stash log and sends the stash to the bottom
        of the queue (Marvin, 2026-12-23)."""
        data = request.get_json(force=True)
        try:
            result = core.stash_badge_set(
                str(data.get("name", "")),
                str(data.get("badge", "")),
                str(data.get("state", "")) or None,
                repo=self.picker_repo(),
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint
    def stash_checks_config(self) -> Response:
        """GET endpoint: the configured check definitions
        (the global tree every stash's checklist uses)."""
        return jsonify(
            {"ok": True, "checks": core.stash_check_definitions()}
        )

    @extension_endpoint("stash-check-add", ["POST"])
    def stash_check_add(self) -> Response:
        """POST endpoint: add one check definition (name,
        description, parent; parent blank = top level)."""
        data = request.get_json(force=True)
        try:
            result = core.stash_check_add(
                str(data.get("name", "")),
                str(data.get("description", "")),
                str(data.get("parent_id", "")) or None,
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("stash-check-edit", ["POST"])
    def stash_check_edit(self) -> Response:
        """POST endpoint: edit one check definition's name,
        description, or parent."""
        data = request.get_json(force=True)
        try:
            result = core.stash_check_edit(
                str(data.get("check_id", "")),
                str(data.get("name", "")),
                str(data.get("description", "")),
                str(data.get("parent_id", "")) or None,
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("stash-check-delete", ["POST"])
    def stash_check_delete(self) -> Response:
        """POST endpoint: delete one check definition; its
        children move up to its parent."""
        data = request.get_json(force=True)
        try:
            result = core.stash_check_delete(
                str(data.get("check_id", ""))
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("stash-check-set-status", ["POST"])
    def stash_check_set_status(self) -> Response:
        """POST endpoint: set Marvin's status on one leaf
        check for one stash (by name), the explicit state
        the page settled on after debouncing taps. A
        check change, so it touches the stash log and
        sends the stash to the bottom of the queue
        (Marvin, 2026-12-23)."""
        data = request.get_json(force=True)
        try:
            result = core.stash_check_set_status(
                str(data.get("name", "")),
                str(data.get("check_id", "")),
                str(data.get("status", "")) or None,
                repo=self.picker_repo(),
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("stash-check-set-muse-status", ["POST"])
    def stash_check_set_muse_status(self) -> Response:
        """POST endpoint: set Muse's status on one leaf
        check for one stash (by name) -- the second badge.
        Muse changes only her own status, never Marvin's;
        his all-green makes a stash ready to apply/commit.
        No repo is passed: Muse's sets never touch the
        stash log, so they never reorder Marvin's queue."""
        data = request.get_json(force=True)
        try:
            result = core.stash_check_set_muse_status(
                str(data.get("name", "")),
                str(data.get("check_id", "")),
                str(data.get("status", "")) or None,
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("stash-check-set-message", ["POST"])
    def stash_check_set_message(self) -> Response:
        """POST endpoint: store one leaf check's short message
        (<= 200 characters) for one stash (by name). Save
        message / Send to Muse is a check change, so it
        touches the stash log and sends the stash to the
        bottom of the queue (Marvin, 2026-12-23)."""
        data = request.get_json(force=True)
        try:
            result = core.stash_check_set_message(
                str(data.get("name", "")),
                str(data.get("check_id", "")),
                str(data.get("message", "")),
                stamp=str(data.get("stamp", "")) or None,
                repo=self.picker_repo(),
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("stash-rename", ["POST"])
    def stash_rename(self) -> Response:
        """POST endpoint: rename a stash entry (by commit
        hash)."""
        data = request.get_json(force=True)
        try:
            result = core.stash_rename(
                self.picker_repo(),
                str(data.get("hash", "")),
                str(data.get("name", "")),
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("stash-file-delete", ["POST"])
    def stash_file_delete(self) -> Response:
        """POST endpoint: take one file out of a stash entry."""
        data = request.get_json(force=True)
        try:
            result = core.stash_file_delete(
                self.picker_repo(),
                str(data.get("hash", "")),
                str(data.get("path", "")),
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("stash-file-rename", ["POST"])
    def stash_file_rename(self) -> Response:
        """POST endpoint: rename one file inside a stash
        entry."""
        data = request.get_json(force=True)
        try:
            result = core.stash_file_rename(
                self.picker_repo(),
                str(data.get("hash", "")),
                str(data.get("path", "")),
                str(data.get("new_path", "")),
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("stash-file-move", ["POST"])
    def stash_file_move(self) -> Response:
        """POST endpoint: move one file from one stash entry
        to another."""
        data = request.get_json(force=True)
        try:
            result = core.stash_file_move(
                self.picker_repo(),
                str(data.get("hash", "")),
                str(data.get("path", "")),
                str(data.get("target", "")),
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("stash-file-submit", ["POST"])
    def stash_file_submit(self) -> Response:
        """POST endpoint: submit one file held in a stash to
        Muse to decipher, rename within the stash, and create
        or update its entry in the stash."""
        data = request.get_json(force=True)
        try:
            result = core.stash_file_submit(
                self.picker_repo(),
                str(data.get("hash", "")),
                str(data.get("path", "")),
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("stash-submit-all", ["POST"])
    def stash_submit_all(self) -> Response:
        """POST endpoint: submit every not-yet-submitted file
        in a stash to Muse (the ReceiptDrop stash's
        stash-level Submit to Muse button)."""
        data = request.get_json(force=True)
        try:
            result = core.stash_submit_all(
                self.picker_repo(),
                str(data.get("hash", "")),
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("stash-create-entry", ["POST"])
    def stash_create_entry(self) -> Response:
        """POST endpoint: create one entry inside a stash from
        documents the stash holds, filing them under the
        entry's canonical name in the stash and appending the
        entry to the book's bean file in the stash."""
        data = request.get_json(force=True)
        docs = [
            {
                "path": str(d.get("path", "")),
                "style": str(d.get("style", "full")),
            }
            for d in data.get("docs", [])
            if isinstance(d, dict)
        ]
        try:
            result = core.stash_create_entry(
                self.picker_repo(),
                str(data.get("hash", "")),
                book=str(data.get("book", "")),
                date=str(data.get("date", "")),
                amount=str(data.get("amount", "")),
                payee=str(data.get("payee", "")),
                narrative=str(data.get("narrative", "")),
                from_account=str(data.get("from_account", "")),
                to_account=str(data.get("to_account", "")),
                docs=docs,
                plaid_lines=data.get("plaid_lines", ""),
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("stash-entry-get", ["POST"])
    def stash_entry_get(self) -> Response:
        """POST endpoint: one changed entry of a bean file
        inside a stash, parsed for the entry editor."""
        data = request.get_json(force=True)
        try:
            result = core.stash_entry_get(
                self.picker_repo(),
                str(data.get("hash", "")),
                str(data.get("path", "")),
                str(data.get("entry_id", "")),
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("stash-entry-edit", ["POST"])
    def stash_entry_edit(self) -> Response:
        """POST endpoint: rewrite one changed transaction
        entry inside a stash, addressed and guarded like
        entry-edit."""
        data = request.get_json(force=True)
        docs = [
            {
                "path": str(d.get("path", "")),
                "value": str(d.get("value", "")),
                "style": str(d.get("style", "full")),
            }
            for d in data.get("docs", [])
            if isinstance(d, dict)
        ]
        postings = None
        if isinstance(data.get("postings"), list):
            postings = [
                {
                    "account": str(p.get("account", "")),
                    "amount": str(p.get("amount", "")),
                }
                for p in data["postings"]
                if isinstance(p, dict)
            ]
        try:
            start_line = int(data.get("start_line") or 0)
            end_line = int(data.get("end_line") or 0)
        except (TypeError, ValueError):
            return jsonify(
                {"ok": False, "error": "bad line numbers"}
            )
        try:
            result = core.stash_entry_edit(
                self.picker_repo(),
                str(data.get("hash", "")),
                str(data.get("path", "")),
                str(data.get("entry_id", "")),
                date=str(data.get("date", "")),
                payee=str(data.get("payee", "")),
                narrative=str(data.get("narrative", "")),
                amount=str(data.get("amount", "")),
                from_account=str(data.get("from_account", "")),
                to_account=str(data.get("to_account", "")),
                docs=docs,
                start_line=start_line,
                end_line=end_line,
                original_block=str(data.get("original_block", "")),
                postings=postings,
                plaid_lines=(
                    data["plaid_lines"]
                    if "plaid_lines" in data
                    else None
                ),
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("stash-open-edit", ["POST"])
    def stash_open_edit(self) -> Response:
        """POST endpoint: rewrite one changed open directive
        inside a stash, addressed and guarded like open-edit."""
        data = request.get_json(force=True)
        docs = [
            {
                "path": str(d.get("path", "")),
                "value": str(d.get("value", "")),
                "style": str(d.get("style", "full")),
            }
            for d in data.get("docs", [])
            if isinstance(d, dict)
        ]
        try:
            start_line = int(data.get("start_line") or 0)
            end_line = int(data.get("end_line") or 0)
        except (TypeError, ValueError):
            return jsonify(
                {"ok": False, "error": "bad line numbers"}
            )
        try:
            result = core.stash_open_edit(
                self.picker_repo(),
                str(data.get("hash", "")),
                str(data.get("path", "")),
                str(data.get("entry_id", "")),
                date=str(data.get("date", "")),
                account=str(data.get("account", "")),
                currency=str(data.get("currency", "")),
                docs=docs,
                start_line=start_line,
                end_line=end_line,
                original_block=str(data.get("original_block", "")),
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("stash-entry-undo", ["POST"])
    def stash_entry_undo(self) -> Response:
        """POST endpoint: reverse one changed entry's change
        inside a stash."""
        data = request.get_json(force=True)
        try:
            result = core.stash_entry_undo(
                self.picker_repo(),
                str(data.get("hash", "")),
                str(data.get("path", "")),
                str(data.get("entry_id", "")),
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("stash-entry-move-bottom", ["POST"])
    def stash_entry_move_bottom(self) -> Response:
        """POST endpoint: move one added transaction entry to
        the bottom of a bean file inside a stash."""
        data = request.get_json(force=True)
        try:
            result = core.stash_entry_move_bottom(
                self.picker_repo(),
                str(data.get("hash", "")),
                str(data.get("path", "")),
                str(data.get("entry_id", "")),
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("stash-diff", ["POST"])
    def stash_diff(self) -> Response:
        """POST endpoint: the diff one file in a stash entry
        carries."""
        data = request.get_json(force=True)
        try:
            result = core.stash_file_diff(
                self.picker_repo(),
                str(data.get("hash", "")),
                str(data.get("path", "")),
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("unstage", ["POST"])
    def unstage(self) -> Response:
        """POST endpoint: unstage files, back to uncommitted."""
        data = request.get_json(force=True)
        paths = [str(p) for p in data.get("paths", [])]
        try:
            result = core.unstage_files(self.picker_repo(), paths)
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("commit-staged", ["POST"])
    def commit_staged(self) -> Response:
        """POST endpoint: commit everything currently staged."""
        data = request.get_json(force=True, silent=True) or {}
        try:
            result = core.commit_staged(
                self.picker_repo(), str(data.get("message", ""))
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("commit-all", ["POST"])
    def commit_all(self) -> Response:
        """POST endpoint: commit every tracked change, staged
        and unstaged together (git commit -a); untracked
        files are not included."""
        data = request.get_json(force=True, silent=True) or {}
        try:
            result = core.commit_all(
                self.picker_repo(), str(data.get("message", ""))
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("entry-get", ["POST"])
    def entry_get(self) -> Response:
        """POST endpoint: one changed entry's parsed parts, for
        the entry editor in the diff view."""
        data = request.get_json(force=True)
        try:
            result = core.entry_get(
                self.picker_repo(),
                str(data.get("path", "")),
                str(data.get("entry_id", "")),
                bool(data.get("staged", False)),
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("entry-edit", ["POST"])
    def entry_edit(self) -> Response:
        """POST endpoint: rewrite one changed entry in place,
        in the layer (staged index / unstaged worktree) it was
        shown in. The entry is addressed by the line numbers
        the editor loaded it from, guarded by the original
        block's text."""
        data = request.get_json(force=True)
        docs = [
            {
                "path": str(d.get("path", "")),
                "value": str(d.get("value", "")),
                "style": str(d.get("style", "full")),
            }
            for d in data.get("docs", [])
            if isinstance(d, dict)
        ]
        postings = None
        if isinstance(data.get("postings"), list):
            postings = [
                {
                    "account": str(p.get("account", "")),
                    "amount": str(p.get("amount", "")),
                }
                for p in data["postings"]
                if isinstance(p, dict)
            ]
        try:
            start_line = int(data.get("start_line") or 0)
            end_line = int(data.get("end_line") or 0)
        except (TypeError, ValueError):
            return jsonify(
                {"ok": False, "error": "bad line numbers"}
            )
        try:
            result = core.entry_edit(
                self.picker_repo(),
                str(data.get("path", "")),
                str(data.get("entry_id", "")),
                bool(data.get("staged", False)),
                date=str(data.get("date", "")),
                payee=str(data.get("payee", "")),
                narrative=str(data.get("narrative", "")),
                amount=str(data.get("amount", "")),
                from_account=str(data.get("from_account", "")),
                to_account=str(data.get("to_account", "")),
                docs=docs,
                start_line=start_line,
                end_line=end_line,
                original_block=str(data.get("original_block", "")),
                postings=postings,
                plaid_lines=(
                    data["plaid_lines"]
                    if "plaid_lines" in data
                    else None
                ),
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("open-edit", ["POST"])
    def open_edit(self) -> Response:
        """POST endpoint: rewrite one changed open directive
        in place (date, account, currency, doc lines), in the
        layer it was shown in, addressed and guarded like
        entry-edit."""
        data = request.get_json(force=True)
        docs = [
            {
                "path": str(d.get("path", "")),
                "value": str(d.get("value", "")),
                "style": str(d.get("style", "full")),
            }
            for d in data.get("docs", [])
            if isinstance(d, dict)
        ]
        try:
            start_line = int(data.get("start_line") or 0)
            end_line = int(data.get("end_line") or 0)
        except (TypeError, ValueError):
            return jsonify(
                {"ok": False, "error": "bad line numbers"}
            )
        try:
            result = core.open_edit(
                self.picker_repo(),
                str(data.get("path", "")),
                str(data.get("entry_id", "")),
                bool(data.get("staged", False)),
                date=str(data.get("date", "")),
                account=str(data.get("account", "")),
                currency=str(data.get("currency", "")),
                docs=docs,
                start_line=start_line,
                end_line=end_line,
                original_block=str(data.get("original_block", "")),
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("entry-stage", ["POST"])
    def entry_stage(self) -> Response:
        """POST endpoint: stage one changed entry of the
        unstaged layer, leaving the file's other entries
        unstaged."""
        data = request.get_json(force=True)
        try:
            result = core.entry_stage(
                self.picker_repo(),
                str(data.get("path", "")),
                str(data.get("entry_id", "")),
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("entry-undo", ["POST"])
    def entry_undo(self) -> Response:
        """POST endpoint: reverse one changed entry's change
        within its layer."""
        data = request.get_json(force=True)
        try:
            result = core.entry_undo(
                self.picker_repo(),
                str(data.get("path", "")),
                str(data.get("entry_id", "")),
                bool(data.get("staged", False)),
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("entry-candidates", ["POST"])
    def entry_candidates(self) -> Response:
        """POST endpoint: the changed entries a document can
        be added to, for a file card's add-to-entry list."""
        return jsonify(
            {"ok": True, "candidates": core.entry_candidates(self.picker_repo())}
        )

    @extension_endpoint("entry-add-doc", ["POST"])
    def entry_add_doc(self) -> Response:
        """POST endpoint: append one changed file to one
        changed entry as its next doc-n line."""
        data = request.get_json(force=True)
        try:
            result = core.entry_add_doc(
                self.picker_repo(),
                str(data.get("bean_path", "")),
                str(data.get("entry_id", "")),
                bool(data.get("staged", False)),
                str(data.get("doc_path", "")),
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint("bulk-move", ["POST"])
    def bulk_move(self) -> Response:
        """POST endpoint: move several changed files to one branch."""
        data = request.get_json(force=True)
        paths = [str(p) for p in data.get("paths", [])]
        result = core.bulk_move_files(
            self.picker_repo(), paths, str(data.get("target", ""))
        )
        return jsonify({"ok": True, **result})

    @extension_endpoint("bulk-rename", ["POST"])
    def bulk_rename(self) -> Response:
        """POST endpoint: rename several files at once, by parts.

        The entity always applies; date, payee, amount and
        narrative apply only when given (a blank part keeps each
        file's own value). Duplicate targets get 2, 3, ...
        appended directly to the stem (no underscore).
        """
        data = request.get_json(force=True)
        paths = [str(p) for p in data.get("paths", [])]
        try:
            result = core.bulk_rename(
                self.picker_repo(),
                paths,
                str(data.get("book", "")),
                str(data.get("payee", "")),
                str(data.get("amount", "")),
                str(data.get("narrative", "")),
                str(data.get("date", "")),
            )
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        return jsonify({"ok": True, **result})

    @extension_endpoint
    def diff(self) -> Response:
        """GET endpoint: one changed file's diff. With staged=1,
        the staged changes (index against HEAD); otherwise the
        unstaged ones (worktree against the index)."""
        path = request.args.get("path", "")
        staged = request.args.get("staged") == "1"
        try:
            text = core.file_diff(self.picker_repo(), path, staged)
        except core.BranchError as err:
            return jsonify({"ok": False, "error": str(err)})
        abspath = str(self.picker_repo() / path)
        return jsonify({"ok": True, "diff": text, "abspath": abspath})

    @extension_endpoint
    def files(self) -> Response:
        """GET endpoint: the working tree's document files
        (under f/ and t/), for the rename form's file picker."""
        return jsonify(
            {"ok": True, "files": core.repo_files(self.picker_repo())}
        )

    @extension_endpoint
    def file(self) -> Response:
        """GET endpoint: a changed file's bytes, to render or
        download. With staged=1, the file's staged (index)
        version instead of the working tree's; with commit=<hash>,
        the version one of the branch's commits left."""
        path = request.args.get("path", "")
        staged = request.args.get("staged") == "1"
        commit = request.args.get("commit", "")
        stash = request.args.get("stash", "")
        committed = request.args.get("committed") == "1"
        try:
            if committed:
                # The file as committed at HEAD: inline preview
                # of a document a stash's bean changes link to.
                data = core.committed_file_bytes(
                    self.picker_repo(), path
                )
            elif stash:
                data = core.stash_file_bytes(
                    self.picker_repo(), stash, path
                )
            elif commit:
                data = core.commit_file_bytes(
                    self.picker_repo(), commit, path
                )
            elif staged:
                data = core.staged_file_bytes(self.picker_repo(), path)
            else:
                data = core.changed_file_bytes(self.picker_repo(), path)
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
