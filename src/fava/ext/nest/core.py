"""Shared branch operations for the bc repository.

This module is the single implementation of Marvin's branch rules
(2026-11-26). It is used by the Nest fava extension and by
Muse's staging scripts (through the command-line interface at the
bottom), so the two can never drift apart.

The rules:

* Fava loads the bc clone itself, so fava shows the branch checked
  out there. A branch may instead be parked in its own worktree
  (e.g. pr39 in ~/bc-pr39) so its uncommitted changes can sit
  without being committed on a switch; a parked branch cannot be
  checked out in the main clone until its worktree is removed.
  Branch lists name the folder a branch is checked out in.
* A new branch is named ``b<N>``, where N is one more than the
  highest b number among the existing branches. The branch is
  created from the current tip of main and lives only in this
  clone: creating, switching, committing, soft-resetting and
  moving commits never push. The user never chooses a branch name.
* Switching away from a branch silently commits any uncommitted
  changes with the branch's own name as the commit message.
  Nothing is pushed -- the remote is updated only when the user
  runs the push operation on a branch, which pushes it
  (force-with-lease, so locally rewritten history lands) and
  opens its PR if it does not have one yet. On main the push
  operation pushes main itself -- fast-forward only, no PR --
  and committing on main is allowed: direct-to-main is the
  normal path (Marvin, 2026-11-30).
* Switching to a branch checks it out as it is. Branch history is
  append-only (Marvin, 2026-11-27: the one-commit-per-branch rule
  is undone) -- commits accumulate on a branch, and the deliberate
  way to make them is the entry-level commit below: one bean entry
  together with the files its doc-n metadata points at, rather
  than whole files swept into a single commit.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import functools
import json
import os
import tempfile
import threading
import re
import subprocess
import sys
import time
import zlib
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_REPO = Path("/home/muse/bc")
GITEA_API = "https://gitea.marvhen.com/api/v1"
REPO_SLUG = "marvhen/bc"
MAIN = "main"


class BranchError(Exception):
    """A branch operation could not be carried out."""


# ---------------------------------------------------------------- git


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    # errors="replace": git's output is not guaranteed UTF-8.
    # It quotes file content back -- e.g. git apply's
    # trailing-whitespace warnings echo the offending lines,
    # and a PDF git treats as text carries binary JPEG lines
    # (Booking Amazon 175.92, 2026-12-13: strict decoding
    # crashed `stash pop --index` before the entry-by-entry
    # fallback could run, surfacing as "operation failed").
    res = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        errors="replace",
    )
    if check and res.returncode != 0:
        raise BranchError(
            f"git {' '.join(args)} failed: {res.stderr.strip() or res.stdout.strip()}"
        )
    return res


def _remotes(repo: Path) -> list[str]:
    return _git(repo, "remote").stdout.split()


def push_remote(repo: Path) -> str:
    """The read/write remote (``gitea-push`` when present)."""
    remotes = _remotes(repo)
    if "gitea-push" in remotes:
        return "gitea-push"
    if "origin" in remotes:
        return "origin"
    raise BranchError("repository has no remote")


def fetch(repo: Path) -> None:
    """Refresh remote-tracking refs for origin and the push remote."""
    for remote in dict.fromkeys(["origin", push_remote(repo)]):
        _git(repo, "fetch", remote, "--prune")


def current_branch(repo: Path) -> str:
    res = _git(repo, "symbolic-ref", "--short", "HEAD", check=False)
    name = res.stdout.strip()
    if res.returncode != 0 or not name:
        raise BranchError("HEAD is detached; cannot work with branches")
    return name


def is_dirty(repo: Path) -> bool:
    out = _git(
        repo, "status", "--porcelain", "--untracked-files=all"
    ).stdout
    for line in out.splitlines():
        path = line[3:].strip().strip('"')
        if path and not _is_stash_log_path(path):
            return True
    return False


def _git_dir(repo: Path) -> Path:
    return Path(_git(repo, "rev-parse", "--absolute-git-dir").stdout.strip())


def merge_in_progress(repo: Path) -> bool:
    return (_git_dir(repo) / "MERGE_HEAD").exists()


def conflicted_files(repo: Path) -> list[str]:
    out = _git(repo, "diff", "--name-only", "-z", "--diff-filter=U").stdout
    return sorted({path for path in out.split("\0") if path})


def local_branches(repo: Path) -> list[str]:
    out = _git(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads").stdout
    return [line for line in out.splitlines() if line]


def worktree_list(repo: Path) -> list[dict]:
    """Every worktree of this repository: its folder token (the
    folder's base name), its display label (~/bc-pr39), its
    absolute path, and the branch checked out there (None when
    detached)."""
    out = _git(repo, "worktree", "list", "--porcelain").stdout
    home = str(Path.home())
    result: list[dict] = []
    path = ""
    branch: str | None = None

    def flush() -> None:
        if path:
            shown = "~" + path[len(home):] if path.startswith(home) else path
            result.append(
                {
                    "token": Path(path).name,
                    "label": shown,
                    "path": path,
                    "branch": branch,
                }
            )

    for line in out.splitlines():
        if line.startswith("worktree "):
            flush()
            path = line[len("worktree "):]
            branch = None
        elif line.startswith("branch refs/heads/"):
            branch = line[len("branch refs/heads/"):]
    flush()
    return result


def branch_worktrees(repo: Path) -> dict[str, str]:
    """Branch name -> the folder it is checked out in, shown
    home-relative (~/bc-pr39), for every worktree of this repo."""
    return {
        wt["branch"]: wt["label"]
        for wt in worktree_list(repo)
        if wt["branch"]
    }


def resolve_worktree(repo: Path, token: str) -> Path | None:
    """The worktree folder named by a token (a folder base name
    from worktree_list), or None when no worktree matches."""
    if not token:
        return None
    for wt in worktree_list(repo):
        if wt["token"] == token:
            return Path(wt["path"])
    return None


def _ref(repo: Path, ref: str) -> str:
    return _git(repo, "rev-parse", ref).stdout.strip()


# ------------------------------------------------------------- gitea


def _token(repo: Path) -> str:
    url = _git(repo, "remote", "get-url", push_remote(repo)).stdout.strip()
    match = re.search(r"https://(?:[^:@/]+:)?([^:@/]+)@", url)
    if not match:
        raise BranchError("could not read a token from the push remote URL")
    return match.group(1)


def _api(
    repo: Path,
    method: str,
    path: str,
    payload: dict | None = None,
) -> tuple[int, object]:
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        f"{GITEA_API}{path}",
        data=data,
        method=method,
        headers={
            "Authorization": f"token {_token(repo)}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req) as res:
            return res.status, json.loads(res.read() or b"null")
    except urllib.error.HTTPError as err:
        body = err.read().decode("utf-8", "replace")
        try:
            parsed: object = json.loads(body)
        except json.JSONDecodeError:
            parsed = body
        return err.code, parsed


def next_number(repo: Path) -> int:
    """The next branch number: the highest existing b<N> number + 1.

    Local branches and the push remote's branches both count, so
    a number is never reused while its branch still exists
    anywhere. Branches are local-first (see create_branch), so
    this is a plain ref scan -- no API call.
    """
    highest = 0
    refs = _git(
        repo,
        "for-each-ref",
        "--format=%(refname:short)",
        "refs/heads",
        "refs/remotes",
    ).stdout
    for line in refs.splitlines():
        match = re.search(r"(?:^|/)b(\d+)$", line.strip())
        if match:
            highest = max(highest, int(match.group(1)))
    return highest + 1


def _create_pr(repo: Path, name: str) -> dict:
    """Create the PR for a branch, reserving its number.

    Gitea refuses a PR for a branch with no commits against main; in
    that case put one empty commit on the branch, push, and retry.
    The empty commit disappears in the squash merge.
    """
    status, body = _api(
        repo,
        "POST",
        f"/repos/{REPO_SLUG}/pulls",
        {"title": name, "head": name, "base": MAIN, "body": ""},
    )
    if status in (200, 201) and isinstance(body, dict):
        return body
    ahead = int(
        _git(repo, "rev-list", "--count", f"origin/{MAIN}..{name}").stdout.strip()
    )
    if ahead == 0:
        _git(repo, "commit", "--allow-empty", "-m", name)
        _push(repo, name, force=False)
        status, body = _api(
            repo,
            "POST",
            f"/repos/{REPO_SLUG}/pulls",
            {"title": name, "head": name, "base": MAIN, "body": ""},
        )
        if status in (200, 201) and isinstance(body, dict):
            return body
    raise BranchError(f"Gitea API: creating the PR failed ({status}): {body}")


# --------------------------------------------------------- operations


def _push(repo: Path, branch: str, force: bool) -> None:
    args = ["push"]
    if force:
        args.append("--force-with-lease")
    args += [push_remote(repo), branch]
    _git(repo, *args)


_STASH_TAG = "branchpicker"


def _stash_tag(branch: str) -> str:
    return f"{_STASH_TAG}:{branch}"


def _stash_push(repo: Path, branch: str) -> bool:
    """Stash the worktree's uncommitted changes -- tracked and
    untracked alike -- under the branch's tag. Untracked files
    are included because the books' in-progress documents are
    untracked. Returns False when there was nothing to stash."""
    if not is_dirty(repo):
        return False
    _git(repo, "stash", "push", "-u", "-m", _stash_tag(branch))
    return True


def _stash_entry_for(repo: Path, branch: str) -> str | None:
    """The newest stash entry tagged for this branch, as a
    stash@{n} selector, or None. The tag is the stash message's
    final token, so b1 never matches b11's stash."""
    tag = _stash_tag(branch)
    out = _git(repo, "stash", "list", "--format=%gd%x09%s").stdout
    for line in out.splitlines():
        selector, _, subject = line.partition("\t")
        if subject.split(": ")[-1] == tag:
            return selector
    return None


def _apply_stash_bean(
    repo: Path, path: str, base_text: str, stash_text: str
) -> None:
    """Apply one bean file's stashed staged entries to the
    current index and working file, entry by entry, through
    the staged-entry machinery: each restored entry lands
    staged and mirrored, wherever it sits now. An added entry
    goes back after the block that preceded it in the stash
    when that block is still here, else at the end."""
    entries = _block_diff(repo, path, base_text, stash_text)
    if not entries:
        return
    cur_index = _index_text(repo, path)
    if cur_index is None:
        if (repo / path).is_file():
            raise BranchError(f"{path} is not tracked right now")
        cur_index = ""
    stash_blocks = _split_blocks(stash_text)
    for entry in entries:
        cur_lines = cur_index.split("\n")
        if entry["change"] == "modified":
            hb, wb = entry["head"], entry["work"]
            b = _find_block(cur_index, hb["text"])
            new_index = "\n".join(
                cur_lines[: b["start"]]
                + wb["text"].split("\n")
                + cur_lines[b["end"] :]
            )
            blocks_now = _split_blocks(cur_index)
            if blocks_now and b["start"] == blocks_now[-1]["start"]:
                new_index = _match_ending(new_index, stash_text)
            _write_staged_edit(
                repo, path, new_index, replace=(hb["text"], wb["text"])
            )
        elif entry["change"] == "added":
            wb = entry["work"]
            block_lines = wb["text"].split("\n")
            at = entry["cur_index"]
            after_text = (
                stash_blocks[at - 1]["text"] if at is not None and at >= 1
                else None
            )
            anchor = None
            if after_text is not None:
                try:
                    anchor = _find_block(cur_index, after_text)
                except BranchError:
                    anchor = None
            if anchor is not None:
                # The entry goes back after its old neighbour
                # only when that neighbour is still the file's
                # last block; otherwise it appends at the end
                # like every new entry (Marvin, 2026-12-01:
                # entries created at the end of a file must
                # not be merged back in between entries that
                # landed there since).
                blocks_now = _split_blocks(cur_index)
                if blocks_now and \
                        anchor["start"] != blocks_now[-1]["start"]:
                    anchor = None
            if anchor is not None:
                new_index = "\n".join(
                    cur_lines[: anchor["end"]]
                    + [""]
                    + block_lines
                    + cur_lines[anchor["end"] :]
                )
                _write_staged_edit(
                    repo, path, new_index,
                    insert=(wb["text"], after_text, "after"),
                )
            elif not cur_index:
                new_index = "\n".join(block_lines + [""])
                _write_staged_edit(
                    repo, path, new_index,
                    insert=(wb["text"], None, "append"),
                )
            elif cur_lines[-1] == "":
                base_lines = cur_lines[:-1]
                sep = (
                    [] if (base_lines and not base_lines[-1].strip())
                    else [""]
                )
                new_index = "\n".join(
                    base_lines + sep + block_lines + [""]
                )
                _write_staged_edit(
                    repo, path, new_index,
                    insert=(wb["text"], None, "append"),
                )
            else:
                new_index = "\n".join(cur_lines + [""] + block_lines)
                _write_staged_edit(
                    repo, path, new_index,
                    insert=(wb["text"], None, "append"),
                )
        else:  # removed
            hb = entry["head"]
            b = _find_block(cur_index, hb["text"])
            end, start = b["end"], b["start"]
            if end < len(cur_lines) and not cur_lines[end].strip():
                end += 1
            elif start > 0 and not cur_lines[start - 1].strip():
                start -= 1
            new_index = "\n".join(cur_lines[:start] + cur_lines[end:])
            if (
                cur_index.endswith("\n")
                and new_index
                and not new_index.endswith("\n")
            ):
                new_index += "\n"
            _write_staged_edit(repo, path, new_index, remove=hb["text"])
        cur_index = new_index


def _smart_pop(repo: Path, selector: str) -> bool:
    """Apply a stash entry by entry, for the cases git's own
    pop refuses or conflicts on -- above all entries appended
    at the end of a bean file, which collide at line level
    with entries appended there since, though no entry is
    shared. Any stash shape qualifies whose bean changes can
    be applied entry by entry: the hand-built staged-only
    kind, and a plain `git stash push` entry whose changes
    ride in the worktree parent (with new files in an
    untracked-files parent). Restored entries land staged,
    as with the hand-built kind; untracked files come back
    untracked. Returns False when the entry does not qualify;
    raises (after restoring every file it touched) when it
    qualifies but cannot be applied."""
    w = _git(repo, "rev-parse", selector).stdout.strip()
    if (
        _git(repo, "rev-parse", "--verify", f"{w}^2",
             check=False).returncode != 0
    ):
        return False
    base = _git(repo, "rev-parse", f"{w}^1").stdout.strip()
    untracked: dict[str, tuple[str, str]] = {}
    if (
        _git(repo, "rev-parse", "--verify", f"{w}^3",
             check=False).returncode == 0
    ):
        for line in _git(
            repo, "ls-tree", "-r", f"{w}^3"
        ).stdout.splitlines():
            meta, path = line.split("\t", 1)
            mode, _, blob = meta.split(" ")
            untracked[path] = (mode, blob)
    # An untracked file qualifies only when the working tree
    # does not hold a different file at its path (an identical
    # one is already applied and is skipped below); a tracked
    # path never qualifies.
    for path, (_mode, blob) in untracked.items():
        out = _git(
            repo, "ls-files", "-s", "--", path
        ).stdout.strip()
        if out:
            return False
        target = repo / path
        if target.is_file():
            have = subprocess.run(
                ["git", "-C", str(repo), "hash-object", str(target)],
                capture_output=True, text=True, errors="replace",
            ).stdout.strip()
            if have != blob:
                return False

    def tree_entry(rev: str, path: str) -> tuple[str, str] | None:
        out = _git(repo, "ls-tree", rev, "--", path).stdout.strip()
        if not out:
            return None
        meta, _ = out.split("\t", 1)
        mode, _, blob = meta.split(" ")
        return mode, blob

    def index_entry(path: str) -> tuple[str, str] | None:
        out = _git(repo, "ls-files", "-s", "--", path).stdout.strip()
        if not out:
            return None
        meta, _ = out.split("\t", 1)
        mode, blob = meta.split(" ")[:2]
        return mode, blob

    def blob_bytes(blob: str) -> bytes:
        res = subprocess.run(
            ["git", "-C", str(repo), "cat-file", "blob", blob],
            capture_output=True,
        )
        return res.stdout

    diff_paths = [
        p
        for p in _git(
            repo, "diff", "--name-only", "-z", base, w
        ).stdout.split("\0")
        if p
    ]
    if not diff_paths and not untracked:
        return False
    paths = diff_paths + [p for p in untracked if p not in diff_paths]
    snapshot: dict[str, tuple[tuple[str, str] | None, bytes | None]] = {}
    for path in paths:
        target = repo / path
        snapshot[path] = (
            index_entry(path),
            target.read_bytes() if target.is_file() else None,
        )

    def rollback() -> None:
        for path, (idx_ent, work_bytes) in snapshot.items():
            if idx_ent is None:
                _plumbing(
                    repo, "update-index", "--force-remove", "--", path
                )
            else:
                _plumbing(
                    repo, "update-index", "--add", "--cacheinfo",
                    f"{idx_ent[0]},{idx_ent[1]},{path}",
                )
            target = repo / path
            if work_bytes is None:
                if target.is_file():
                    target.unlink()
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(work_bytes)

    try:
        for path in paths:
            if path in untracked and path not in diff_paths:
                # A file from the untracked parent: it comes
                # back untracked, exactly as git's pop would
                # restore it. One already present with the
                # same bytes (checked above) is left alone.
                mode, blob = untracked[path]
                target = repo / path
                if not target.is_file():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(blob_bytes(blob))
                continue
            b_ent = tree_entry(base, path)
            s_ent = tree_entry(w, path)
            base_bytes = blob_bytes(b_ent[1]) if b_ent else None
            stash_bytes = blob_bytes(s_ent[1]) if s_ent else None
            if path.endswith(".bean"):
                try:
                    _apply_stash_bean(
                        repo,
                        path,
                        (base_bytes or b"").decode("utf-8"),
                        (stash_bytes or b"").decode("utf-8"),
                    )
                except UnicodeDecodeError:
                    raise BranchError(f"not a readable bean file: {path}")
                continue
            cur_idx = index_entry(path)
            if (cur_idx[1] if cur_idx else None) != (
                b_ent[1] if b_ent else None
            ):
                raise BranchError(f"{path} has staged changes of its own")
            target = repo / path
            cur_work = target.read_bytes() if target.is_file() else None
            if cur_work != base_bytes:
                raise BranchError(f"{path} has unstaged changes of its own")
            if s_ent is None:
                _plumbing(
                    repo, "update-index", "--force-remove", "--", path
                )
                if target.is_file():
                    target.unlink()
            else:
                _plumbing(
                    repo, "update-index", "--add", "--cacheinfo",
                    f"{s_ent[0]},{s_ent[1]},{path}",
                )
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(stash_bytes)
    except BranchError as err:
        rollback()
        raise BranchError(
            f"the stashed changes no longer apply cleanly ({err}); "
            "the worktree was left as it was and the stash is kept"
        ) from err
    _git(repo, "stash", "drop", selector)
    return True


def _pop_selector(repo: Path, selector: str) -> None:
    """Pop one stash entry, restoring the staged/unstaged split
    with it. When git's own pop refuses or conflicts, a
    staged-only entry is retried entry by entry; when that
    cannot apply either, the worktree is reset back and the
    entry is kept -- nothing is lost."""
    res = _git(repo, "stash", "pop", "--index", selector, check=False)
    if res.returncode != 0:
        conflicts = _git(
            repo, "diff", "--name-only", "--diff-filter=U"
        ).stdout.strip()
        _git(repo, "reset", "--merge", check=False)
        if _smart_pop(repo, selector):
            return
        names = ", ".join(conflicts.splitlines()) or "some files"
        raise BranchError(
            f"the stashed changes no longer apply cleanly "
            f"(conflict in: {names}); the worktree was left as it "
            "was and the stash is kept"
        )


def _restore_stash(repo: Path, branch: str) -> bool:
    """Pop the branch's tagged stash back into the worktree."""
    selector = _stash_entry_for(repo, branch)
    if selector is None:
        return False
    try:
        _pop_selector(repo, selector)
    except BranchError as err:
        raise BranchError(f"switched to {branch}, but {err}") from err
    return True


def stash_list(repo: Path) -> list[dict]:
    """Every stash entry, newest first: its commit hash (the
    stable handle the page acts on -- stash@{n} selectors shift
    as entries come and go), its display name (the message
    without git's "On <branch>:" prefix), the branch it was
    made on, and when."""
    out = _git(
        repo, "stash", "list", "--format=%gd%x09%H%x09%ci%x09%s"
    ).stdout
    entries = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) < 4:
            continue
        selector, commit, date, subject = (
            parts[0], parts[1], parts[2], "\t".join(parts[3:]),
        )
        branch, name = "", subject
        m = re.match(r"^(?:WIP on|On) ([^:]+): (.*)$", subject)
        if m:
            branch, name = m.group(1), m.group(2)
        entries.append(
            {
                "selector": selector,
                "commit": commit,
                "date": date,
                "branch": branch,
                "name": name,
            }
        )
    return entries


def _stash_entry(repo: Path, commit: str) -> dict:
    for entry in stash_list(repo):
        if entry["commit"] == commit:
            return entry
    raise BranchError("that stash no longer exists")


def _selector_for_hash(repo: Path, commit: str) -> tuple[str, str]:
    entry = _stash_entry(repo, commit)
    return entry["selector"], entry["name"]


# Per-stash message log (Marvin, 2026-12-12): the conversation
# about a stash -- his Send to Muse messages and Muse's
# outcome for each -- kept with the stash while it is refined,
# since messages in the main chat are hard to track back to
# the stash they refer to. One text file per stash under
# t/stash-logs/, keyed by stash NAME (names survive rebuilds,
# hashes do not), newest entry on top. The log is never
# committed: the folder is in .git/info/exclude (local only)
# and filtered out of the picker's changed/unstaged lists.
# Applying-and-committing or dropping a stash deletes its
# log; a plain apply keeps it (the work may be re-stashed
# under the same name); renaming a stash renames its log.
# Every stash's log has a minimum of one message: its
# creation entry ("<stamp> — Created by orphan check"),
# the oldest entry, so always #1 (Marvin, 2026-12-12).
# Creation paths write it as they make the stash; rendering
# a stash whose log lacks one backfills it from the stash
# commit's date and a how inferred from the name.
STASH_LOG_DIR = "t/stash-logs"
# Log stamps carry seconds (Marvin, 2026-12-23) so two
# stashes touched in the same minute still order by
# recency; older minute-only stamps still parse.
_STASH_LOG_ENTRY = re.compile(
    r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}(?::\d{2})? \S+ — "
    r"(?:(?:Marvin|Muse): |Created\b)",
    re.M,
)
_STASH_LOG_CREATED = re.compile(
    r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}(?::\d{2})? \S+ — Created\b"
)


def _is_stash_log_path(path: str) -> bool:
    return path == STASH_LOG_DIR or path.startswith(
        STASH_LOG_DIR + "/"
    )


def stash_log_slug(name: str) -> str:
    """A stash name as a log filename: readable, with a short
    hash of the full name appended so names differing only
    in punctuation never collide."""
    import hashlib

    readable = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-.")
    readable = readable[:100].rstrip("-.") or "stash"
    digest = hashlib.sha1(name.encode()).hexdigest()[:8]
    return f"{readable}-{digest}.txt"


def stash_log_path(repo: Path, name: str) -> Path:
    return repo / STASH_LOG_DIR / stash_log_slug(name)



def _ensure_stash_logs_excluded(repo: Path) -> None:
    """Keep t/stash-logs/ out of git status (and so out of
    any commit) via the clone-local exclude file."""
    try:
        exclude = _git_dir(repo) / "info" / "exclude"
        text = (
            exclude.read_text(errors="replace")
            if exclude.is_file()
            else ""
        )
        if "/t/stash-logs/" not in text.splitlines():
            exclude.parent.mkdir(parents=True, exist_ok=True)
            with exclude.open("a") as fh:
                if text and not text.endswith("\n"):
                    fh.write("\n")
                fh.write("/t/stash-logs/\n")
    except (OSError, BranchError):
        pass  # the picker filters still hide the logs


def _stash_log_stamp(when=None, seconds: bool = False) -> str:
    from datetime import datetime

    if isinstance(when, str) and when:
        try:
            when = datetime.fromisoformat(when)
        except ValueError:
            when = None
    if when is None:
        when = datetime.now().astimezone()
    elif when.tzinfo is None:
        when = when.astimezone()
    try:
        from zoneinfo import ZoneInfo

        when = when.astimezone(ZoneInfo("America/New_York"))
    except Exception:  # noqa: BLE001
        pass
    # Log entries pass seconds=True: queue order reads
    # these stamps, and minute precision would tie two
    # stashes touched in the same minute (Marvin,
    # 2026-12-23). Check-message stamps stay minute-only.
    fmt = "%Y-%m-%d %H:%M:%S %Z" if seconds else "%Y-%m-%d %H:%M %Z"
    return when.strftime(fmt)


def stash_log_prepend(
    repo: Path, name: str, who: str, message: str, when=None
) -> str:
    """Prepend one timestamped entry to a stash's message
    log (newest on top), creating the log if needed.
    Returns the log's repo-relative path."""
    message = message.strip()
    if not name or not message:
        return ""
    _ensure_stash_logs_excluded(repo)
    target = stash_log_path(repo, name)
    target.parent.mkdir(parents=True, exist_ok=True)
    old = (
        target.read_text(encoding="utf-8", errors="replace")
        if target.is_file()
        else ""
    )
    entry = (
        f"{_stash_log_stamp(when, seconds=True)}"
        f" — {who}: {message}\n"
    )
    body = entry + ("\n" + old if old.strip() else "")
    tmp = target.with_suffix(".txt.tmp")
    tmp.write_text(body, encoding="utf-8")
    tmp.replace(target)
    return f"{STASH_LOG_DIR}/{target.name}"


def stash_touch(repo: Path, name: str, message: str) -> None:
    """Record activity on a stash in its log, which is
    what queue order reads (sort_stashes_queue): the
    newest log stamp is the stash's last activity, so a
    touch sends it to the bottom of the revolving-door
    queue. Used for Marvin's check changes (badge taps,
    Save message, Send to Muse on a check; Marvin,
    2026-12-23) -- his reviewing activity reorders his
    queue. Muse's own programmatic check-status sets do
    not touch, so a batch of her fixes never shuffles
    the queue under him."""
    stash_log_prepend(repo, name, "Marvin", message)


def stash_log_entries(repo: Path, name: str) -> list[str]:
    """A stash log's entries, newest first, each the full
    "timestamp — who: message" block."""
    target = stash_log_path(repo, name)
    if not target.is_file():
        return []
    text = target.read_text(encoding="utf-8", errors="replace")
    starts = [m.start() for m in _STASH_LOG_ENTRY.finditer(text)]
    entries = []
    for i, start in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else len(text)
        block = text[start:end].strip()
        if block:
            entries.append(block)
    return entries


def infer_created_how(name: str) -> str:
    """How a stash was created, inferred from its name --
    the backfill fallback for stashes made outside the
    wired creation paths. "" when the name says nothing:
    the entry then reads just "Created", no fabricated
    precision."""
    if name.startswith("Orphan "):
        return "by orphan check"
    if name == "ReceiptDrop":
        return "by ReceiptDrop sync"
    if name.startswith("Booking "):
        return "as a placeholder"
    if name.startswith("Submit "):
        return "by file submission"
    return ""


def stash_log_ensure_created(
    repo: Path, name: str, how: str | None = None, when=None
) -> bool:
    """Guarantee a stash log's creation entry (its oldest,
    #1): "<stamp> — Created <how>". Appended at the end of
    the newest-first file, creating the log if needed.
    Idempotent: a log that already has a creation entry is
    left alone. Returns True when an entry was added."""
    if not name:
        return False
    entries = stash_log_entries(repo, name)
    if any(_STASH_LOG_CREATED.match(e) for e in entries):
        return False
    if how is None:
        how = infer_created_how(name)
    entry = f"{_stash_log_stamp(when, seconds=True)} — Created"
    if how:
        entry += f" {how}"
    _ensure_stash_logs_excluded(repo)
    target = stash_log_path(repo, name)
    target.parent.mkdir(parents=True, exist_ok=True)
    blocks = entries + [entry]
    tmp = target.with_suffix(".txt.tmp")
    tmp.write_text("\n\n".join(blocks) + "\n", encoding="utf-8")
    tmp.replace(target)
    return True


def stash_log_for_stash(repo: Path, entry: dict) -> dict:
    """The log block for a stash that exists: backfill its
    creation entry first (timestamp from the stash commit's
    date, how inferred from the name), so every stash shows
    at least its creation message."""
    stash_log_ensure_created(
        repo, entry["name"], when=entry.get("date") or None
    )
    log = stash_log(repo, entry["name"])
    assert log is not None  # creation entry just ensured
    return log


_STASH_LOG_STAMP = re.compile(
    r"^(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}(?::\d{2})?) \S+ — "
)


def _parse_activity_stamp(text: str):
    """A log entry's timestamp as an aware datetime, or None.
    Log stamps are America/New_York wall time ("2026-12-23
    07:12:34 EST — ..."; older entries minute-only); the
    zone abbreviation is ignored and the wall time read
    in that zone."""
    from datetime import datetime

    m = _STASH_LOG_STAMP.match(text)
    if not m:
        return None
    try:
        fmt = (
            "%Y-%m-%d %H:%M:%S"
            if m.group(2).count(":") == 2
            else "%Y-%m-%d %H:%M"
        )
        naive = datetime.strptime(
            f"{m.group(1)} {m.group(2)}", fmt
        )
    except ValueError:
        return None
    try:
        from zoneinfo import ZoneInfo

        return naive.replace(tzinfo=ZoneInfo("America/New_York"))
    except Exception:  # noqa: BLE001
        return naive.astimezone()


def stash_last_activity(repo: Path, entry: dict):
    """When a stash last changed: the later of its commit
    date (creation/rebuild) and its newest log entry
    (Marvin's message or Muse's result). Missing or
    unparseable log stamps fall back to the commit date."""
    from datetime import datetime, timezone

    activity = None
    date = entry.get("date") or ""
    try:
        activity = datetime.fromisoformat(date)
    except ValueError:
        activity = None
    if activity is not None and activity.tzinfo is None:
        activity = activity.replace(tzinfo=timezone.utc)
    for block in stash_log_entries(repo, entry["name"]):
        stamp = _parse_activity_stamp(block)
        if stamp is not None and (
            activity is None or stamp > activity
        ):
            activity = stamp
    return activity



def sort_stashes_queue(repo: Path, stashes: list[dict]) -> list[dict]:
    """Display order (Marvin, 2026-12-12): a revolving-door
    queue, oldest last-activity at the top, so he works the
    top stash and any change -- a message, a check change
    by Marvin, Muse's result, a rebuild -- sends it to
    the bottom while he works the next. Attaches
    "last_activity" (ISO) to each entry.
    stash_list itself stays git's newest-first for its other
    callers; only the page sorts. Ties break by name then
    commit so the order never jitters between loads."""
    from datetime import datetime, timezone

    epoch = datetime.min.replace(tzinfo=timezone.utc)
    decorated = []
    for entry in stashes:
        activity = stash_last_activity(repo, entry)
        entry["last_activity"] = (
            activity.isoformat() if activity else ""
        )
        decorated.append(
            (activity or epoch, entry["name"], entry["commit"], entry)
        )
    decorated.sort(key=lambda item: item[:3])
    return [item[3] for item in decorated]


def backfill_creation_entries(repo: Path) -> dict:
    """Creation entry for every current stash lacking one.
    Idempotent; returns {stash name: creation entry} for
    the ones added."""
    added = {}
    for entry in stash_list(repo):
        if stash_log_ensure_created(
            repo, entry["name"], when=entry.get("date") or None
        ):
            added[entry["name"]] = stash_log_entries(
                repo, entry["name"]
            )[-1]
    return added


def stash_log(repo: Path, name: str) -> dict | None:
    """What the stash card shows: collapsed, only the latest
    entry; expanded, every entry oldest to newest with the
    edit controls after the last message (Marvin,
    2026-12-12). Entries are numbered at render time,
    oldest #1 and most recent highest (= the count), so the
    number on the latest entry tells Marvin whether there
    are more; the log file itself stays newest-on-top and
    unnumbered. None when there is no log."""
    entries = stash_log_entries(repo, name)
    if not entries:
        return None
    count = len(entries)
    numbered = [
        f"#{i} {entry}"
        for i, entry in enumerate(reversed(entries), start=1)
    ]
    return {
        "latest": numbered[-1],
        "messages": "\n\n".join(numbered),
        # Per-entry, oldest first: the template/JS wrap each
        # in its own link element (autosizing exemption,
        # Marvin 2026-12-12).
        "entries": numbered,
        "count": count,
    }


def stash_log_delete(repo: Path, name: str) -> None:
    try:
        stash_log_path(repo, name).unlink(missing_ok=True)
    except OSError:
        pass



def stash_log_rename(repo: Path, old_name: str, new_name: str) -> None:
    """Carry a stash's log across a rename. If a log already
    exists under the new name (the name was used before),
    merge the two newest-first rather than losing either."""
    if old_name == new_name:
        return
    src = stash_log_path(repo, old_name)
    if not src.is_file():
        return
    _ensure_stash_logs_excluded(repo)
    dst = stash_log_path(repo, new_name)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not dst.is_file():
        src.replace(dst)
        return
    merged = stash_log_entries(repo, new_name) + stash_log_entries(
        repo, old_name
    )
    seen: set[str] = set()
    unique = []
    for block in sorted(merged, reverse=True):
        if block not in seen:
            seen.add(block)
            unique.append(block)
    tmp = dst.with_suffix(".txt.tmp")
    tmp.write_text("\n\n".join(unique) + "\n", encoding="utf-8")
    tmp.replace(dst)
    src.unlink(missing_ok=True)


def backfill_stash_logs(
    repo: Path, log_path: Path | None = None
) -> dict:
    """Seed stash logs from the file-submit log
    (~/.branch-review/file-submit-log.jsonl): every finished
    pass whose result names a stash that still exists
    becomes a Muse entry in that stash's log, at its
    original finished_at time. Marvin's original messages
    were not recorded there, so backfilled history is
    Muse's outcomes only. Idempotent: an entry already in
    the log is not added again."""
    source = log_path or (
        Path.home() / ".branch-review" / "file-submit-log.jsonl"
    )
    names = [e["name"] for e in stash_list(repo)]
    # Longest first, so "Booking Amazon 10.79" wins over any
    # shorter name it contains. An Orphan stash's name is
    # "Orphan <filename>"; results usually carry just the
    # filename, so that form matches too.
    probes = []
    for name in sorted(names, key=len, reverse=True):
        probes.append((name, name))
        if name.startswith("Orphan "):
            probes.append((name[len("Orphan "):], name))
    added: dict[str, int] = {}
    rows = 0
    if source.is_file():
        for line in source.read_text(errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            rows += 1
            result = str(row.get("result") or "").strip()
            if not result:
                continue
            explicit = str(row.get("stash") or "")
            match = explicit if explicit in names else None
            if match is None:
                for probe, name in probes:
                    if probe and probe in result:
                        match = name
                        break
            if match is None:
                continue
            entry = (
                f"{_stash_log_stamp(row.get('finished_at'), seconds=True)}"
                f" — Muse: {result}"
            )
            if entry in stash_log_entries(repo, match):
                continue
            # Insert keeping newest-first order: backfilled
            # entries are older than anything already logged
            # live, but several may land in one log.
            existing = stash_log_entries(repo, match)
            blocks = sorted(
                existing + [entry], reverse=True
            )
            _ensure_stash_logs_excluded(repo)
            target = stash_log_path(repo, match)
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(".txt.tmp")
            tmp.write_text(
                "\n\n".join(blocks) + "\n", encoding="utf-8"
            )
            tmp.replace(target)
            added[match] = added.get(match, 0) + 1
    return {"rows": rows, "added": added}


def stash_files(repo: Path, commit: str) -> list[dict]:
    """The files a stash entry holds: its tracked changes (the
    stash commit against its first parent) plus its untracked
    files (the tree of its third parent, which only a stash
    made with -u has)."""
    _stash_entry(repo, commit)
    files = []
    out = _git(repo, "diff", "--name-status", f"{commit}^1", commit).stdout
    for line in out.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        files.append({"status": parts[0], "path": parts[-1]})
    res = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--verify", "--quiet",
         f"{commit}^3"],
        capture_output=True,
    )
    if res.returncode == 0:
        tracked = {f["path"] for f in files}
        for path in _git(
            repo, "ls-tree", "-r", "--name-only", f"{commit}^3"
        ).stdout.splitlines():
            if path and path not in tracked:
                files.append({"status": "U", "path": path})
    return files


def _stash_file_match(repo: Path, commit: str, path: str) -> dict:
    match = next(
        (f for f in stash_files(repo, commit) if f["path"] == path),
        None,
    )
    if match is None:
        raise BranchError(f"{path} is not in that stash")
    return match


def _full_entry_lines(entry: dict) -> list[dict]:
    """One touched bean entry's every line, for the stash
    preview (Marvin, 2026-12-18): the unified diff only shows
    changed lines with a little context, so an edited entry
    looked like it had a single posting. The full entry is
    the stash version (the base version for a removed entry),
    with each line marked added, removed, or unchanged; a
    modified entry's removed lines sit where they were, so
    the whole entry reads top to bottom. Numbers are the
    stash version's line numbers (the base's for a removal)."""
    import difflib

    head = entry["head"]
    work = entry["work"]
    if entry["change"] == "added":
        return [
            {"text": line, "status": "add",
             "number": work["start"] + i + 1}
            for i, line in enumerate(work["text"].split("\n"))
        ]
    if entry["change"] == "removed":
        return [
            {"text": line, "status": "del",
             "number": head["start"] + i + 1}
            for i, line in enumerate(head["text"].split("\n"))
        ]
    head_lines = head["text"].split("\n")
    work_lines = work["text"].split("\n")
    lines: list[dict] = []
    matcher = difflib.SequenceMatcher(
        None, head_lines, work_lines, autojunk=False
    )
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag in ("delete", "replace"):
            lines += [
                {"text": head_lines[i], "status": "del",
                 "number": None}
                for i in range(i1, i2)
            ]
        if tag in ("insert", "replace"):
            lines += [
                {"text": work_lines[j], "status": "add",
                 "number": work["start"] + j + 1}
                for j in range(j1, j2)
            ]
        if tag == "equal":
            lines += [
                {"text": work_lines[j], "status": "context",
                 "number": work["start"] + j + 1}
                for j in range(j1, j2)
            ]
    return lines


def stash_file_diff(repo: Path, commit: str, path: str) -> dict:
    """One stashed file's diff, mirroring commit_file_diff: a
    document kind renders from the stash's bytes instead of a
    text diff. A bean file also carries every touched entry
    in full (see _full_entry_lines), shown above the diff."""
    match = _stash_file_match(repo, commit, path)
    kind = file_kind(path)
    if kind != "text":
        return {"hash": commit, "path": path, "kind": kind, "diff": ""}
    if match["status"] == "U":
        # An untracked file has no earlier version to diff
        # against; the preview is the file itself.
        data = stash_file_bytes(repo, commit, path)
        text = data.decode(errors="replace") if data else "(empty)"
        return {"hash": commit, "path": path, "kind": kind, "diff": text}
    diff = _git(repo, "diff", f"{commit}^1", commit, "--", path).stdout
    entries: list[dict] = []
    if path.endswith(".bean") and diff:
        # Bean files carry the entry markers, so the preview
        # offers the same per-entry edit and undo as the change
        # cards (the page wires them to the stash endpoints).
        texts = _stash_texts(repo, commit, path)
        diff = _annotate_diff(repo, path, diff, False, texts=texts)
        entries = [
            {
                "change": entry["change"],
                "kind": entry["kind"],
                "summary": entry["summary"],
                "lines": _full_entry_lines(entry),
            }
            for entry in _block_diff(repo, path, texts[0], texts[1])
        ]
    return {
        "hash": commit,
        "path": path,
        "kind": kind,
        "diff": diff or "(no diff)",
        "entries": entries,
    }


def stash_file_bytes(repo: Path, commit: str, path: str) -> bytes | None:
    """Bytes of one file as a stash entry left it: the stash
    commit's tree for tracked files, its third parent's tree
    for untracked ones, and its first parent's tree for a file
    the stash deleted. None when no version exists."""
    _stash_file_match(repo, commit, path)
    for ref in (f"{commit}:{path}", f"{commit}^3:{path}", f"{commit}^1:{path}"):
        res = subprocess.run(
            ["git", "-C", str(repo), "show", ref],
            capture_output=True,
        )
        if res.returncode == 0:
            return res.stdout
    return None


def _committed_at_head(repo: Path, path: str) -> bool:
    res = subprocess.run(
        ["git", "-C", str(repo), "cat-file", "-e", f"HEAD:{path}"],
        capture_output=True,
    )
    return res.returncode == 0


def _head_magic(repo: Path, path: str) -> bytes:
    """First bytes of a file at HEAD, without reading the whole
    blob (documents can be megabytes; the preview kind only
    needs the magic number)."""
    proc = subprocess.Popen(
        ["git", "-C", str(repo), "show", f"HEAD:{path}"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    try:
        return proc.stdout.read(16) if proc.stdout else b""
    finally:
        proc.kill()
        proc.wait()


def sniff_mimetype(data: bytes) -> str | None:
    """Content type from magic bytes for the previewable kinds,
    or None when the bytes say nothing. A misnamed file (a PDF
    called .png, seen 2026-12-12) previews by what it is, not
    by its extension."""
    if data.startswith(b"%PDF"):
        return "application/pdf"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _preview_kind(repo: Path, path: str) -> str:
    """How a committed file previews: magic bytes first (a PDF
    named .png is a pdf), then the extension via file_kind."""
    mime = sniff_mimetype(_head_magic(repo, path))
    if mime == "application/pdf":
        return "pdf"
    if mime and mime.startswith("image/"):
        return "image"
    return file_kind(path)


def _resolve_doc_value(
    bean_path: str, payee: str, value: str
) -> str | None:
    """Resolve one doc-n value to a repo path, strictly by form:

    * leading slash: rooted at f/ (``/sb/Payee/file.pdf``),
    * full repo path (``f/sb/Payee/file.pdf``, or ``t/...``),
    * f/-relative (``sb/Payee/file.pdf``),
    * bare filename: f/<book>/<payee>/<filename>, the book from
      the bean file's name and the payee exactly as written on
      the entry. No payee (open/balance directives) means a bare
      name cannot resolve -- those carry leading-slash values.
    """
    value = value.strip()
    if not value:
        return None
    if value.startswith("/"):
        candidate = "f" + value
    elif "/" in value:
        candidate = (
            value if value.startswith(("f/", "t/")) else "f/" + value
        )
    elif payee:
        book = Path(bean_path).name[:2]
        candidate = f"f/{book}/{payee}/{value}"
    else:
        return None
    try:
        candidate = _normalize_rel_path(candidate)
    except BranchError:
        return None
    if candidate == ".git" or candidate.startswith(".git/"):
        return None
    return candidate


def stash_linked_docs(
    repo: Path, commit: str, files: list[dict] | None = None
) -> list[dict]:
    """Committed documents a stash's bean changes link to.

    Scope: every doc-n reference in a bean block the stash
    touches -- a block whose text in the stash's version of
    the file differs from the base version (added, modified,
    or shrunk by a removal), count-aware so an unchanged twin
    of a modified block stays untouched. References come from
    the stash-version block, so a removed doc line does not
    resurrect, while an unchanged doc-01 on an entry the
    stash edits some other way (Marvin's "Fix" stash,
    2026-12-13: only an empty doc-02 added) still previews.
    Untouched blocks in the same file contribute nothing.
    References resolve by form (see _resolve_doc_value, payee
    from the touched block). Only files actually committed at
    HEAD qualify -- the point (Marvin, 2026-12-12) is
    previewing the real committed document inline instead of
    copying it under t/ into the stash. Documents already in
    the stash diff (including a t/ copy of the same file) are
    not duplicated.
    """
    if files is None:
        files = stash_files(repo, commit)
    in_stash = {f["path"] for f in files}
    # A t/ preview copy stands for the file under f/.
    in_stash |= {
        f["path"][2:]
        for f in files
        if f["path"].startswith("t/f/")
    }
    linked: list[dict] = []
    seen: set[str] = set()
    for f in files:
        bean_path = f["path"]
        if not bean_path.endswith(".bean") or f["status"] == "D":
            continue
        # The stash's version of the bean file: the stash
        # commit's tree, or its third parent for an untracked
        # file. The base version is the first parent's, under
        # the old name for a rename/copy.
        text = _rev_text(repo, commit, bean_path)
        if text is None and f["status"] == "U":
            text = _rev_text(repo, f"{commit}^3", bean_path)
        if not text:
            continue
        base_path = bean_path
        if f["status"][:1] in ("R", "C"):
            out = _git(
                repo, "diff", "--name-status", "-M",
                f"{commit}^1", commit, "--", bean_path,
            ).stdout
            for line in out.splitlines():
                parts = line.split("\t")
                if len(parts) == 3 and parts[2] == bean_path:
                    base_path = parts[1]
        base = (
            None
            if f["status"] in ("A", "U")
            else _rev_text(repo, f"{commit}^1", base_path)
        )
        # Touched blocks: stash blocks with no identical twin
        # left in the base, consuming twins one for one.
        untouched: dict[tuple[str, bool], int] = {}
        if base is not None:
            for b in _split_blocks(base):
                key = (b["text"], b["eol"])
                untouched[key] = untouched.get(key, 0) + 1
        for block in _split_blocks(text):
            key = (block["text"], block["eol"])
            if untouched.get(key):
                untouched[key] -= 1
                continue
            summary = _block_summary(block["text"])
            for line in block["text"].split("\n"):
                m = _DOC_META_RE.match(line)
                if not m or not m.group(3).strip():
                    continue
                path = _resolve_doc_value(
                    bean_path, summary["payee"], m.group(3)
                )
                if (
                    path is None
                    or path in seen
                    or path in in_stash
                    or not _committed_at_head(repo, path)
                ):
                    continue
                seen.add(path)
                linked.append(
                    {
                        "path": path,
                        "kind": _preview_kind(repo, path),
                        "bean": bean_path,
                        "entry": summary["summary"],
                    }
                )
    return linked

# Stash readiness badges (Marvin, 2026-12-17, revised
# 2026-12-18): after each stash's name, small oval badges
# say whether the stash looks ready to commit, traffic-
# signal style, in lifecycle order: bill/alert,
# receipt/payment, plaid (full words, Marvin 2026-12-18;
# the bill badge renamed bill/alert and the payment badge
# renamed receipt/payment 2026-12-19, display labels only
# -- internal keys stay "bill"/"payment"). Green = complete,
# yellow = partially completed (slow down), red = not
# satisfied (stop):
#   bill green: a bill/invoice/statement/assessment
#     document (filename marker, or a due phrase such as
#     "amount due" in the document text); yellow: only an
#     alert document; red: no bill document.
#   receipt/payment green: a real receipt/document (former R
#     badge); yellow: only an alert document; red: no
#     document.
#   plaid green: a plaid-n line without [pending] in a
#     bean block the stash touches; yellow: only [pending]
#     plaid lines; red: no plaid line.
# Alert vs receipt is a heuristic (no marker exists in the
# books): a document counts as an alert when its filename
# contains "alert" or its bytes carry a known alert-sender
# marker (Ally/Privacy alert mail). Anything else with a
# document counts as a receipt, so an alert from an
# unlisted sender with no "alert" in its filename will
# show green -- flag for Marvin if that bites. Bill
# detection is likewise heuristic: a bill whose filename
# carries none of the markers and whose text has no due
# phrase (e.g. a scanned bill) shows red until Marvin
# taps it.
# Tapping a badge cycles a manual override through every
# state (Marvin, 2026-12-17; cycle revised 2026-12-19):
# red -> yellow -> green -> na (does-not-apply, gray
# with white text) -> back to red. Gray goes to red,
# not back to auto, so once tapped a badge stays manual
# and no tap returns it to auto. The cycle is entered
# at the auto (computed) color's own position: auto red
# -> yellow, auto yellow -> green, auto green -> na, so
# every tap visibly changes the badge and green always
# follows yellow. The
# override persists per stash NAME (names survive
# rebuilds) in
# ~/.branch-review/stash-badge-na.json (the original
# does-not-apply file; its old {name: ["P"]} list form is
# read as an na override, and the old P/R keys migrate to
# plaid/payment). A tap changes a check, so it touches
# the stash log and sends the stash to the bottom of
# the revolving-door queue (Marvin, 2026-12-23).
# Manual vs auto is told apart only by the badge title in
# the page; no ring/border (Marvin, 2026-12-17). Taps are
# debounced in the page and land here as one explicit
# stash_badge_set per badge once clicks go quiet
# (Marvin, 2026-12-18); stash_badge_cycle remains for a
# stale page.
BADGE_NA_PATH = (
    Path.home() / ".branch-review" / "stash-badge-na.json"
)

# The check/badge JSON files are read-modify-written by
# several processes at once (fava serving Marvin's taps,
# Muse's CLI workers setting her badges/messages). Two
# writers sharing one ".tmp" name interleaved into a
# shorter document plus the tail of a longer one --
# "check state is unreadable" (2026-12-23). So: one
# cross-process lock around every read-modify-write of
# these files, and a private temp file per write.
_check_lock_local = threading.local()


@contextlib.contextmanager
def _check_files_lock():
    depth = getattr(_check_lock_local, "depth", 0)
    if depth:
        _check_lock_local.depth = depth + 1
        try:
            yield
        finally:
            _check_lock_local.depth = depth
        return
    lock_path = (
        Path.home() / ".branch-review" / "stash-checks.lock"
    )
    # Tests repoint the state path; lock beside it so a
    # test never contends with the live files.
    lock_path = CHECK_STATE_PATH.with_name(
        "stash-checks.lock"
    ) if "CHECK_STATE_PATH" in globals() else lock_path
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        _check_lock_local.depth = 1
        try:
            yield
        finally:
            _check_lock_local.depth = 0
            fcntl.flock(handle, fcntl.LOCK_UN)


def _locked(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with _check_files_lock():
            return fn(*args, **kwargs)
    return wrapper


def _write_json_atomic(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=path.name + ".",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(json.dumps(data, indent=2) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise

_BADGE_KEYS = ("bill", "payment", "plaid")
# Display labels (Marvin, 2026-12-19): the bill badge
# reads bill/alert and the payment badge reads
# receipt/payment; keys (and stored overrides) unchanged.
_BADGE_LABELS = {
    "bill": "bill/alert",
    "payment": "receipt/payment",
    "plaid": "plaid",
}
# Pre-2026-12-18 badge keys, migrated on read (and accepted
# from a stale page): P was plaid, R was receipt/payment.
_BADGE_LEGACY_KEYS = {"P": "plaid", "R": "payment"}
_BADGE_CYCLE = ("red", "yellow", "green", "na")
_PLAID_META_RE = re.compile(r'^\s+plaid-\d+:\s*"(.*)"\s*$')
_ALERT_MARKERS = (
    b"alert.ally.com",
    b"@alert.",
    b"privacy.com",
    b"bank alert",
    b"transaction notification",
)
_doc_text_cache: dict[tuple[str, str], str] = {}


def _badge_override_map() -> dict[str, dict[str, str]]:
    try:
        data = json.loads(
            BADGE_NA_PATH.read_text(errors="replace")
        )
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, dict[str, str]] = {}
    for name, value in data.items():
        if not isinstance(name, str):
            continue
        kept: dict[str, str] = {}
        if isinstance(value, list):
            # Original form: letters marked does-not-apply.
            items = [(letter, "na") for letter in value]
        elif isinstance(value, dict):
            items = list(value.items())
        else:
            items = []
        # Legacy P/R keys first, so a current key for the
        # same badge wins when both are present.
        for key, state in sorted(
            items,
            key=lambda kv: kv[0] in _BADGE_KEYS,
        ):
            if not isinstance(key, str):
                continue
            badge = _BADGE_LEGACY_KEYS.get(key, key)
            if badge in _BADGE_KEYS and state in _BADGE_CYCLE:
                kept[badge] = state
        if kept:
            out[name] = kept
    return out


def _write_badge_override_map(
    data: dict[str, dict[str, str]],
) -> None:
    _write_json_atomic(BADGE_NA_PATH, data)


@_locked
def stash_badge_cycle(
    name: str,
    badge: str,
    base_state: str | None = None,
    repo: Path | None = None,
) -> dict:
    """Advance one badge's manual override to the next
    state in the tap cycle: red -> yellow -> green ->
    na -> red (gray wraps to red, never back to auto).
    Returns the new override (always a state, never
    None).

    base_state is the badge's computed (auto) color, as
    shown on the page; the cycle is entered at its
    position, so auto red -> yellow, auto yellow ->
    green, auto green -> na. A missing or unrecognized
    base_state enters at red, so a stale page still
    works."""
    badge = _BADGE_LEGACY_KEYS.get(badge, badge)
    if badge not in _BADGE_KEYS:
        raise BranchError(f"unknown badge: {badge}")
    data = _badge_override_map()
    overrides = data.get(name, {})
    current = overrides.get(badge)
    start = current if current is not None else base_state
    idx = (
        _BADGE_CYCLE.index(start)
        if start in _BADGE_CYCLE
        else -1
    )
    nxt = _BADGE_CYCLE[(idx + 1) % len(_BADGE_CYCLE)]
    overrides[badge] = nxt
    if overrides:
        data[name] = overrides
    else:
        data.pop(name, None)
    _write_badge_override_map(data)
    _sync_check_state_from_badge(name, badge, nxt)
    if repo is not None:
        stash_touch(
            repo,
            name,
            f"Check '{_BADGE_LABELS[badge]}' set to {nxt}",
        )
    return {
        "name": name,
        "badge": badge,
        "override": nxt,
        "manual": True,
    }


@_locked
def stash_badge_set(
    name: str,
    badge: str,
    state: str | None,
    repo: Path | None = None,
) -> dict:
    """Set one badge's manual override to an explicit
    state (red/yellow/green/na), or clear it back to
    auto when state is None or "auto".

    The page debounces taps locally (Marvin, 2026-12-18)
    and sends only the final desired state once clicks
    go quiet, so this is idempotent where the cycle
    endpoint is not: a retried or reordered send cannot
    advance the badge past where Marvin left it. A real
    change touches the stash (stash log) when ``repo``
    is given, like a check tap (Marvin, 2026-12-23)."""
    badge = _BADGE_LEGACY_KEYS.get(badge, badge)
    if badge not in _BADGE_KEYS:
        raise BranchError(f"unknown badge: {badge}")
    if state == "auto":
        state = None
    if state is not None and state not in _BADGE_CYCLE:
        raise BranchError(f"unknown badge state: {state}")
    data = _badge_override_map()
    overrides = data.get(name, {})
    changed = overrides.get(badge) != state
    if state is None:
        overrides.pop(badge, None)
    else:
        overrides[badge] = state
    if overrides:
        data[name] = overrides
    else:
        data.pop(name, None)
    _write_badge_override_map(data)
    _sync_check_state_from_badge(name, badge, state)
    if changed and repo is not None:
        stash_touch(
            repo,
            name,
            f"Check '{_BADGE_LABELS[badge]}' set to "
            f"{state or 'auto'}",
        )
    return {
        "name": name,
        "badge": badge,
        "override": state,
        "manual": state is not None,
    }


@_locked
def stash_badge_na_rename(old_name: str, new_name: str) -> None:
    data = _badge_override_map()
    if old_name in data and old_name != new_name:
        data[new_name] = data.pop(old_name)
        try:
            _write_badge_override_map(data)
        except OSError:
            pass


def _doc_flat_text(repo: Path, commit: str, path: str) -> str:
    """A document's text, alphanumeric-only and lowercased,
    for marker searches. Mailprint/screenshot PDFs compress
    their text streams, so decompress those too; PDF text
    arrives split into TJ fragments ("ema" "il@a" "ler"
    "t." ...), so compare alphanumeric-only forms of both
    sides. Cached per (commit, path); "" when unreadable."""
    key = (commit, path)
    if key in _doc_text_cache:
        return _doc_text_cache[key]
    flat = ""
    for rev in (commit, f"{commit}^3", "HEAD"):
        res = subprocess.run(
            ["git", "-C", str(repo), "show", f"{rev}:{path}"],
            capture_output=True,
        )
        if res.returncode == 0:
            data = res.stdout.lower()
            for chunk in res.stdout.split(b"stream"):
                body = chunk.split(b"endstream")[0].strip(b"\r\n")
                try:
                    data += zlib.decompress(body).lower()
                except zlib.error:
                    pass
            flat = re.sub(rb"[^a-z0-9]", b"", data).decode(
                errors="ignore"
            )
            break
    _doc_text_cache[key] = flat
    return flat


def _flat_marker(marker: str) -> str:
    return re.sub(r"[^a-z0-9]", "", marker.lower())


def _doc_is_alert(repo: Path, commit: str, path: str) -> bool:
    """Alert-document heuristic (see above)."""
    if "alert" in Path(path).name.lower():
        return True
    flat = _doc_flat_text(repo, commit, path)
    return any(
        _flat_marker(m.decode()) in flat
        for m in _ALERT_MARKERS
    )


_BILL_FILENAME_MARKERS = (
    "bill",
    "invoice",
    "statement",
    "assessment",
    "balancedue",
    "amountdue",
    "paymentdue",
)
_BILL_TEXT_MARKERS = (
    "amount due",
    "balance due",
    "payment due",
    "total due",
    "please pay",
    "pay by",
    "due date",
    "billing period",
)


def _doc_is_bill(repo: Path, commit: str, path: str) -> bool:
    """Bill-document heuristic for the bill badge (see
    above): a filename marker, or a due phrase in the
    document text."""
    name = re.sub(
        r"[^a-z0-9]", "", Path(path).name.lower()
    )
    if any(marker in name for marker in _BILL_FILENAME_MARKERS):
        return True
    flat = _doc_flat_text(repo, commit, path)
    return any(
        _flat_marker(marker) in flat
        for marker in _BILL_TEXT_MARKERS
    )


def stash_badges(
    repo: Path,
    entry: dict,
    files: list[dict],
    linked_docs: list[dict],
) -> list[dict]:
    """The bill/alert, receipt/payment and plaid badges.

    Each badge's state is its manual override when Marvin
    tapped one in (red/yellow/green/na), else the computed
    traffic color; base_state keeps the computed color so
    the page can show it again when the cycle returns to
    auto, and manual says whether an override is in force.
    """
    plaid_level = 0  # 0 none, 1 pending only, 2 posted
    doc_paths: list[str] = []
    for f in files:
        if not f["path"].endswith(".bean") and f["status"] != "D":
            doc_paths.append(f["path"])
    doc_paths += [d["path"] for d in linked_docs]
    in_stash = {f["path"] for f in files}
    in_stash |= {
        f["path"][2:]
        for f in files
        if f["path"].startswith("t/f/")
    }
    commit = entry["commit"]
    for f in files:
        bean_path = f["path"]
        if not bean_path.endswith(".bean") or f["status"] == "D":
            continue
        text = _rev_text(repo, commit, bean_path)
        if text is None and f["status"] == "U":
            text = _rev_text(repo, f"{commit}^3", bean_path)
        if not text:
            continue
        base_path = bean_path
        if f["status"][:1] in ("R", "C"):
            out = _git(
                repo, "diff", "--name-status", "-M",
                f"{commit}^1", commit, "--", bean_path,
            ).stdout
            for line in out.splitlines():
                parts = line.split("\t")
                if len(parts) == 3 and parts[2] == bean_path:
                    base_path = parts[1]
        base = (
            None
            if f["status"] in ("A", "U")
            else _rev_text(repo, f"{commit}^1", base_path)
        )
        untouched: dict[tuple[str, bool], int] = {}
        if base is not None:
            for b in _split_blocks(base):
                key = (b["text"], b["eol"])
                untouched[key] = untouched.get(key, 0) + 1
        for block in _split_blocks(text):
            key = (block["text"], block["eol"])
            if untouched.get(key):
                untouched[key] -= 1
                continue
            summary = _block_summary(block["text"])
            for line in block["text"].split("\n"):
                m = _PLAID_META_RE.match(line)
                if m:
                    level = (
                        1 if "[pending]" in m.group(1) else 2
                    )
                    plaid_level = max(plaid_level, level)
                d = _DOC_META_RE.match(line)
                if d and d.group(3).strip():
                    path = _resolve_doc_value(
                        bean_path, summary["payee"], d.group(3)
                    )
                    if path and (
                        path in in_stash
                        or _committed_at_head(repo, path)
                    ):
                        doc_paths.append(path)
    # bill: green when any document is a bill/invoice/
    # statement, yellow when the only documents are alerts,
    # red otherwise. receipt/payment (former R): green when any
    # document is a real receipt, yellow when documents
    # exist but every one is an alert, red when none.
    bill_level = 0
    receipt_level = 0
    for path in dict.fromkeys(doc_paths):
        # A t/ preview copy stands for the file under f/.
        real = path[2:] if path.startswith("t/f/") else path
        alert = _doc_is_alert(repo, commit, path) or (
            real != path
            and _doc_is_alert(repo, commit, real)
        )
        if alert:
            bill_level = max(bill_level, 1)
            receipt_level = max(receipt_level, 1)
        else:
            receipt_level = 2
        if _doc_is_bill(repo, commit, path) or (
            real != path
            and _doc_is_bill(repo, commit, real)
        ):
            bill_level = 2
    overrides = _badge_override_map().get(entry["name"], {})
    states = {0: "red", 1: "yellow", 2: "green"}

    def badge(key: str, level: int) -> dict:
        base_state = states[level]
        override = overrides.get(key)
        return {
            "key": key,
            "label": _BADGE_LABELS[key],
            "state": override or base_state,
            "base_state": base_state,
            "manual": override is not None,
            "satisfied": level == 2,
        }

    return [
        badge("bill", bill_level),
        badge("payment", receipt_level),
        badge("plaid", plaid_level),
    ]


# Stash checks (Marvin, 2026-12-21): the stash card's
# message list is replaced by a hierarchical checklist.
# Check DEFINITIONS are global -- one configured tree
# (name, description, parent) applied to every stash --
# while each stash keeps its own status and short message
# (<= 200 characters) per leaf check, keyed by stash name
# like the badge overrides were. The three readiness
# badges became auto leaf checks under a "ready" parent;
# their computed state still comes from stash_badges
# above, and a manual status on one is the old badge
# override (mirrored to the legacy badge file so a stale
# page keeps working). A parent check has no status or
# message of its own: its badge aggregates its immediate
# children -- all n/a -> n/a (gray), all non-n/a green ->
# green, all non-n/a red -> red, anything else (any
# mixture, or all yellow) -> yellow. A manual leaf with
# no status set is red (not satisfied). Definitions live
# in ~/.branch-review/stash-checks.json (absent = the
# defaults below, so deleting every check sticks: an
# existing empty list is respected); per-stash state in
# ~/.branch-review/stash-check-state.json. Marvin
# changing a check (tap, Save message, Send to Muse)
# touches the stash log, sending the stash to the
# bottom of the queue (Marvin, 2026-12-23); Muse's
# programmatic status/message sets do not.
CHECKS_CONFIG_PATH = (
    Path.home() / ".branch-review" / "stash-checks.json"
)
CHECK_STATE_PATH = (
    Path.home() / ".branch-review" / "stash-check-state.json"
)
CHECK_MESSAGE_MAX = 200
# A check message saved from the page carries a trailing
# date/time stamp (Marvin, 2026-12-23), in the stash log's
# format ("2026-12-23 04:46 EST", America/New_York):
# "Save message" appends just the stamp, "Send to Muse"
# appends "Sent to Muse <stamp>". The 200 cap applies to
# the typed text; the stamp rides on top of it, so a stored
# message may run this much longer.
CHECK_MESSAGE_STAMP_MAX = len(
    " Sent to Muse 2026-12-23 04:46 EST"
)
_CHECK_MESSAGE_STAMP_RE = re.compile(
    r"(?:^|\s)(?:Sent to Muse )?"
    r"\d{4}-\d{2}-\d{2} \d{2}:\d{2} [A-Z]{2,5}$"
)


def _strip_check_message_stamp(message: str) -> str:
    """A check message without its trailing stamp(s), so
    re-saving a stamped message refreshes the stamp instead
    of stacking another one."""
    message = message.strip()
    while True:
        stripped = _CHECK_MESSAGE_STAMP_RE.sub(
            "", message
        ).strip()
        if stripped == message:
            return message
        message = stripped
_CHECK_DEFAULTS = [
    {
        "id": "ready",
        "name": "ready",
        "description": "Overall stash readiness",
        "parent_id": None,
        "auto": None,
    },
    {
        "id": "bill",
        "name": "bill/alert",
        "description": (
            "Green: a bill, invoice, or statement document "
            "is present. Yellow: only an alert. Red: neither."
        ),
        "parent_id": "ready",
        "auto": "bill",
    },
    {
        "id": "payment",
        "name": "receipt/payment",
        "description": (
            "Green: a real receipt or payment document is "
            "present. Yellow: only an alert. Red: no document."
        ),
        "parent_id": "ready",
        "auto": "payment",
    },
    {
        "id": "plaid",
        "name": "plaid",
        "description": (
            "Green: a posted Plaid line is on the entry. "
            "Yellow: pending only. Red: no Plaid line."
        ),
        "parent_id": "ready",
        "auto": "plaid",
    },
]
_CHECK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")


def _clean_check_definitions(raw) -> list[dict]:
    """Definitions from parsed JSON, keeping only well-formed
    entries: unique ids, non-empty names, parents that exist
    (a missing/self/cyclic parent becomes top-level rather
    than breaking the page)."""
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        check_id = str(item.get("id") or "")
        name = str(item.get("name") or "").strip()
        if (
            not _CHECK_ID_RE.match(check_id)
            or check_id in seen
            or not name
        ):
            continue
        seen.add(check_id)
        parent_id = item.get("parent_id")
        parent_id = (
            str(parent_id)
            if isinstance(parent_id, str) and parent_id
            else None
        )
        auto = item.get("auto")
        out.append(
            {
                "id": check_id,
                "name": name,
                "description": str(
                    item.get("description") or ""
                ).strip(),
                "parent_id": parent_id,
                "auto": auto if auto in _BADGE_KEYS else None,
            }
        )
    by_id = {d["id"]: d for d in out}
    for definition in out:
        parent_id = definition["parent_id"]
        if parent_id == definition["id"] or (
            parent_id is not None and parent_id not in by_id
        ):
            definition["parent_id"] = None
    # Break cycles deterministically: walking up from a node
    # that revisits a node detaches the starting node.
    for definition in out:
        chain = {definition["id"]}
        cursor = definition["parent_id"]
        while cursor is not None:
            if cursor in chain:
                definition["parent_id"] = None
                break
            chain.add(cursor)
            cursor = by_id[cursor]["parent_id"]
    return out


def _load_check_definitions(strict: bool = False) -> list[dict]:
    if not CHECKS_CONFIG_PATH.is_file():
        return [dict(d) for d in _CHECK_DEFAULTS]
    try:
        data = json.loads(
            CHECKS_CONFIG_PATH.read_text(errors="replace")
        )
    except (OSError, ValueError) as err:
        if strict:
            raise BranchError(
                f"check config is unreadable: {CHECKS_CONFIG_PATH}"
            ) from err
        return [dict(d) for d in _CHECK_DEFAULTS]
    raw = data.get("checks") if isinstance(data, dict) else data
    return _clean_check_definitions(raw)


def stash_check_definitions() -> list[dict]:
    """The configured check tree, flat, in display order
    (siblings keep list order)."""
    return _load_check_definitions()


def _check_children_map(
    definitions: list[dict],
) -> dict[str | None, list[dict]]:
    children: dict[str | None, list[dict]] = {}
    for definition in definitions:
        children.setdefault(definition["parent_id"], []).append(
            definition
        )
    return children


def _clean_check_state(raw) -> dict[str, dict[str, dict]]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict[str, dict]] = {}
    for name, per_check in raw.items():
        if not isinstance(name, str) or not isinstance(
            per_check, dict
        ):
            continue
        kept: dict[str, dict] = {}
        for check_id, entry in per_check.items():
            if not isinstance(check_id, str) or not isinstance(
                entry, dict
            ):
                continue
            clean: dict = {}
            status = entry.get("status")
            if status in _BADGE_CYCLE:
                clean["status"] = status
            muse_status = entry.get("muse_status")
            if muse_status in _BADGE_CYCLE:
                clean["muse_status"] = muse_status
            message = entry.get("message")
            if isinstance(message, str) and message.strip():
                clean["message"] = message.strip()[
                    : CHECK_MESSAGE_MAX
                    + CHECK_MESSAGE_STAMP_MAX
                ]
            if clean:
                kept[check_id] = clean
        if kept:
            out[name] = kept
    return out


def _load_check_state(strict: bool = False) -> dict:
    """Per-stash check state, with legacy badge overrides
    folded in for auto checks that have no state entry yet
    (the migration path from the badge file)."""
    data: dict = {}
    if CHECK_STATE_PATH.is_file():
        try:
            text = CHECK_STATE_PATH.read_text(
                errors="replace"
            )
            try:
                parsed = json.loads(text)
            except ValueError:
                # Salvage a complete first document with
                # trailing garbage (the 2026-12-23 shared-
                # tmp corruption) instead of blanking the
                # page; the next write rewrites it clean.
                parsed, _ = json.JSONDecoder().raw_decode(
                    text
                )
            data = _clean_check_state(parsed)
        except (OSError, ValueError) as err:
            if strict:
                raise BranchError(
                    f"check state is unreadable: {CHECK_STATE_PATH}"
                ) from err
            data = {}
    for name, overrides in _badge_override_map().items():
        per_check = data.setdefault(name, {})
        for badge, state in overrides.items():
            per_check.setdefault(badge, {"status": state})
    return {
        name: per_check
        for name, per_check in data.items()
        if per_check
    }


def _write_check_state(data: dict) -> None:
    _write_json_atomic(
        CHECK_STATE_PATH,
        {
            name: per_check
            for name, per_check in data.items()
            if per_check
        },
    )


def stash_check_aggregate(states: list[str]) -> str:
    """A parent check's status from its immediate children:
    all n/a -> na; all non-n/a green -> green; all non-n/a
    red -> red; any other mixture (or all yellow) -> yellow."""
    live = [s for s in states if s != "na"]
    if not live:
        return "na"
    if all(s == "green" for s in live):
        return "green"
    if all(s == "red" for s in live):
        return "red"
    return "yellow"


def stash_checks(
    repo: Path,
    entry: dict,
    files: list[dict],
    linked_docs: list[dict],
) -> list[dict]:
    """The check tree for one stash: roots with nested
    children, each carrying two effective states -- Marvin's
    (``state``) and Muse's (``muse_state``). Each is set
    only by its owner: Marvin taps his badge, Muse sets
    hers through stash_check_set_muse_status. Auto leaves
    default to their computed badge state (an owner's
    override wins for that owner); manual leaves default
    red; parents aggregate per owner. Marvin's all green
    means the stash is ready to apply and commit."""
    definitions = stash_check_definitions()
    children = _check_children_map(definitions)
    state = _load_check_state().get(entry["name"], {})
    auto_badges = {
        badge["key"]: badge
        for badge in stash_badges(repo, entry, files, linked_docs)
    }

    def build(definition: dict, depth: int) -> dict:
        kids = [
            build(child, depth + 1)
            for child in children.get(definition["id"], [])
        ]
        saved = state.get(definition["id"], {})
        node = {
            "id": definition["id"],
            "name": definition["name"],
            "description": definition["description"],
            "parent_id": definition["parent_id"],
            "auto": definition["auto"],
            "depth": depth,
            "children": kids,
            "is_parent": bool(kids),
            "message": "",
            "manual": False,
            "muse_manual": False,
        }
        if kids:
            node["state"] = stash_check_aggregate(
                [kid["state"] for kid in kids]
            )
            node["muse_state"] = stash_check_aggregate(
                [kid["muse_state"] for kid in kids]
            )
            node["base_state"] = node["state"]
            return node
        node["message"] = saved.get("message", "")
        override = saved.get("status")
        if definition["auto"] in auto_badges:
            badge = auto_badges[definition["auto"]]
            node["base_state"] = badge["base_state"]
            if override is None and badge["manual"]:
                override = badge["state"]
        else:
            node["base_state"] = "red"
        node["manual"] = override is not None
        node["state"] = override or node["base_state"]
        muse_override = saved.get("muse_status")
        node["muse_manual"] = muse_override is not None
        node["muse_state"] = muse_override or node["base_state"]
        return node

    return [build(root, 0) for root in children.get(None, [])]


def _check_definition_or_raise(
    definitions: list[dict], check_id: str
) -> dict:
    for definition in definitions:
        if definition["id"] == check_id:
            return definition
    raise BranchError(f"unknown check: {check_id}")


def _validate_check_fields(
    definitions: list[dict],
    name: str,
    description: str,
    parent_id: str | None,
    exclude_id: str | None = None,
) -> tuple[str, str, str | None]:
    name = name.strip()
    description = description.strip()
    if not name:
        raise BranchError("a check name is required")
    if len(name) > 80:
        raise BranchError("check name is over 80 characters")
    if len(description) > 500:
        raise BranchError(
            "check description is over 500 characters"
        )
    parent_id = parent_id or None
    if parent_id is not None:
        _check_definition_or_raise(definitions, parent_id)
        if parent_id == exclude_id:
            raise BranchError("a check cannot be its own parent")
        # The new parent must not sit under the check itself.
        by_id = {d["id"]: d for d in definitions}
        cursor: str | None = parent_id
        while cursor is not None:
            if cursor == exclude_id:
                raise BranchError(
                    "a check cannot move under its own child"
                )
            cursor = by_id[cursor]["parent_id"]
    return name, description, parent_id


def _new_check_id(definitions: list[dict], name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    base = base[:48].strip("-") or "check"
    taken = {d["id"] for d in definitions}
    candidate = base
    suffix = 2
    while candidate in taken:
        candidate = f"{base}-{suffix}"
        suffix += 1
    return candidate


@_locked
def stash_check_add(
    name: str, description: str, parent_id: str | None
) -> dict:
    definitions = _load_check_definitions(strict=True)
    name, description, parent_id = _validate_check_fields(
        definitions, name, description, parent_id
    )
    definition = {
        "id": _new_check_id(definitions, name),
        "name": name,
        "description": description,
        "parent_id": parent_id,
        "auto": None,
    }
    definitions.append(definition)
    _write_json_atomic(
        CHECKS_CONFIG_PATH, {"checks": definitions}
    )
    return {"check": definition, "checks": definitions}


@_locked
def stash_check_edit(
    check_id: str,
    name: str,
    description: str,
    parent_id: str | None,
) -> dict:
    definitions = _load_check_definitions(strict=True)
    definition = _check_definition_or_raise(definitions, check_id)
    name, description, parent_id = _validate_check_fields(
        definitions, name, description, parent_id, check_id
    )
    definition["name"] = name
    definition["description"] = description
    definition["parent_id"] = parent_id
    _write_json_atomic(
        CHECKS_CONFIG_PATH, {"checks": definitions}
    )
    return {"check": definition, "checks": definitions}


@_locked
def stash_check_delete(check_id: str) -> dict:
    """Delete one check definition. Its children move up to
    its parent (their state and messages survive); the
    deleted check's per-stash state goes with it."""
    definitions = _load_check_definitions(strict=True)
    definition = _check_definition_or_raise(definitions, check_id)
    for child in definitions:
        if child["parent_id"] == check_id:
            child["parent_id"] = definition["parent_id"]
    definitions = [
        d for d in definitions if d["id"] != check_id
    ]
    _write_json_atomic(
        CHECKS_CONFIG_PATH, {"checks": definitions}
    )
    state = _load_check_state(strict=True)
    changed = False
    for per_check in state.values():
        if per_check.pop(check_id, None) is not None:
            changed = True
    if changed:
        _write_check_state(state)
    if definition["auto"] in _BADGE_KEYS:
        legacy = _badge_override_map()
        legacy_changed = False
        for overrides in legacy.values():
            if (
                overrides.pop(definition["auto"], None)
                is not None
            ):
                legacy_changed = True
        if legacy_changed:
            _write_badge_override_map(
                {
                    name: overrides
                    for name, overrides in legacy.items()
                    if overrides
                }
            )
    return {"deleted": check_id, "checks": definitions}


def _leaf_check_or_raise(check_id: str) -> dict:
    definitions = _load_check_definitions(strict=True)
    definition = _check_definition_or_raise(definitions, check_id)
    if any(d["parent_id"] == check_id for d in definitions):
        raise BranchError(
            "a parent check's status comes from its children"
        )
    return definition


@_locked
def stash_check_set_status(
    name: str,
    check_id: str,
    status: str | None,
    who: str = "marvin",
    repo: Path | None = None,
) -> dict:
    """Set one owner's status on one leaf check for one
    stash (red/yellow/green/na), or clear it to
    auto/default when status is None or "auto". ``who`` is
    "marvin" (the page's badge taps) or "muse" (Muse's own
    badge; Muse never changes Marvin's status, and the
    page never changes Muse's). Marvin's auto-check
    overrides mirror to the legacy badge file. When
    ``repo`` is given and Marvin's status actually
    changes, the stash is touched (stash log), sending
    it to the bottom of the queue (Marvin, 2026-12-23);
    Muse's sets never touch."""
    if who not in ("marvin", "muse"):
        raise BranchError(f"unknown check owner: {who}")
    key = "status" if who == "marvin" else "muse_status"
    definition = _leaf_check_or_raise(check_id)
    if status == "auto":
        status = None
    if status is not None and status not in _BADGE_CYCLE:
        raise BranchError(f"unknown check status: {status}")
    state = _load_check_state(strict=True)
    per_check = state.setdefault(name, {})
    entry = per_check.setdefault(check_id, {})
    changed = entry.get(key) != status
    if status is None:
        entry.pop(key, None)
    else:
        entry[key] = status
    if not entry:
        per_check.pop(check_id, None)
    _write_check_state(state)
    if who == "marvin" and definition["auto"] in _BADGE_KEYS:
        legacy = _badge_override_map()
        overrides = legacy.setdefault(name, {})
        if status is None:
            overrides.pop(definition["auto"], None)
        else:
            overrides[definition["auto"]] = status
        _write_badge_override_map(
            {
                stash: kept
                for stash, kept in legacy.items()
                if kept
            }
        )
    if changed and who == "marvin" and repo is not None:
        stash_touch(
            repo,
            name,
            f"Check '{definition['name']}' set to "
            f"{status or 'auto'}",
        )
    return {
        "name": name,
        "check_id": check_id,
        "who": who,
        "override": status,
        "manual": status is not None,
        "message": entry.get("message", ""),
    }


def stash_check_set_muse_status(
    name: str, check_id: str, status: str | None
) -> dict:
    """Set Muse's status on one leaf check for one stash.
    This is the only status Muse changes; Marvin's badge
    is his alone, and his all-green is what makes a stash
    ready to apply and commit."""
    return stash_check_set_status(name, check_id, status, who="muse")


@_locked
def stash_check_set_message(
    name: str,
    check_id: str,
    message: str,
    stamp: str | None = None,
    repo: Path | None = None,
) -> dict:
    """Store one leaf check's short message for one stash
    (at most 200 typed characters; blank clears it).

    ``stamp`` is "save" or "sent" when the page's Save
    message / Send to Muse button saved it (Marvin,
    2026-12-23): a date/time stamp in stash-log format is
    appended -- "Sent to Muse <stamp>" for a send, just
    "<stamp>" for a save -- replacing any stamp already on
    the message, so re-saving never stacks stamps. An
    empty send stores just "Sent to Muse <stamp>", so the
    check shows when it was sent; an empty save still
    clears. No stamp (programmatic callers, e.g. Muse
    setting her own message) stores the text as given.
    A page save/send that changes the stored message
    touches the stash (stash log) when ``repo`` is given,
    sending it to the bottom of the queue (Marvin,
    2026-12-23); a programmatic set never does. (A send
    also logs Marvin's message itself via
    send_context_message; this entry names the check and
    still lands if the send then fails.)"""
    definition = _leaf_check_or_raise(check_id)
    if stamp not in (None, "save", "sent"):
        raise BranchError(f"unknown check message stamp: {stamp}")
    message = message.strip()
    if stamp is not None:
        message = _strip_check_message_stamp(message)
    if len(message) > CHECK_MESSAGE_MAX:
        raise BranchError(
            f"check message is over {CHECK_MESSAGE_MAX} characters"
        )
    if stamp == "sent":
        sent = f"Sent to Muse {_stash_log_stamp()}"
        message = f"{message} {sent}" if message else sent
    elif stamp == "save" and message:
        message = f"{message} {_stash_log_stamp()}"
    state = _load_check_state(strict=True)
    per_check = state.setdefault(name, {})
    entry = per_check.setdefault(check_id, {})
    changed = entry.get("message", "") != message
    if message:
        entry["message"] = message
    else:
        entry.pop("message", None)
    if not entry:
        per_check.pop(check_id, None)
    _write_check_state(state)
    if changed and stamp is not None and repo is not None:
        stash_touch(
            repo,
            name,
            f"Check '{definition['name']}' message "
            + ("sent to Muse" if stamp == "sent" else "saved"),
        )
    return {
        "name": name,
        "check_id": check_id,
        "message": message,
        "override": entry.get("status"),
        "manual": entry.get("status") is not None,
    }


@_locked
def _sync_check_state_from_badge(
    name: str, badge: str, status: str | None
) -> None:
    """Keep check state in step when a stale page sets a
    badge through the old endpoint. Best-effort: the legacy
    file already holds the value and _load_check_state
    folds it in on read."""
    try:
        state = _load_check_state(strict=True)
        per_check = state.setdefault(name, {})
        entry = per_check.setdefault(badge, {})
        if status is None:
            entry.pop("status", None)
        else:
            entry["status"] = status
        if not entry:
            per_check.pop(badge, None)
        _write_check_state(state)
    except (BranchError, OSError):
        pass


@_locked
def stash_checks_rename(old_name: str, new_name: str) -> None:
    if old_name == new_name:
        return
    try:
        state = _load_check_state(strict=True)
    except BranchError:
        return
    if old_name not in state:
        return
    moved = state.pop(old_name)
    existing = state.setdefault(new_name, {})
    for check_id, entry in moved.items():
        # The moved entry wins field by field: the load above
        # may have seeded the new name from the legacy badge
        # file (renamed just before this runs), and that
        # status-only seed must not shadow the message.
        existing[check_id] = {**existing.get(check_id, {}), **entry}
    try:
        _write_check_state(state)
    except OSError:
        pass


@_locked
def stash_checks_delete(name: str) -> None:
    """A committed/dropped stash's check state (and legacy
    badge overrides) go with it, so a later stash reusing
    the name starts clean."""
    try:
        state = _load_check_state(strict=True)
        if state.pop(name, None) is not None:
            _write_check_state(state)
    except (BranchError, OSError):
        pass
    legacy = _badge_override_map()
    if legacy.pop(name, None) is not None:
        try:
            _write_badge_override_map(legacy)
        except OSError:
            pass


def committed_file_bytes(repo: Path, path: str) -> bytes:
    """Bytes of a file as committed at HEAD, for inline preview
    of a document a stash links to. Refuses anything that is
    not a plain repo-relative path to a file HEAD actually
    holds -- untracked, merely staged, or deleted files are
    not "the file that is actually committed"."""
    path = _normalize_rel_path(path)
    if path == ".git" or path.startswith(".git/"):
        raise BranchError(f"not a committed file: {path}")
    if not _committed_at_head(repo, path):
        raise BranchError(f"not committed at HEAD: {path}")
    res = subprocess.run(
        ["git", "-C", str(repo), "show", f"HEAD:{path}"],
        capture_output=True,
    )
    if res.returncode != 0:
        raise BranchError(f"not committed at HEAD: {path}")
    return res.stdout


def _worktree_without_staged(
    repo: Path, path: str, head_text: str, index_text: str, work_text: str
) -> str:
    """A bean file's working text with its staged layer taken
    back out, one entry at a time: each staged entry is reversed
    in the working text the way a staged undo mirrors it, so
    the unstaged entries survive untouched -- including entries
    appended right after a staged one at the end of the file,
    which a line-based merge treats as overlapping even though
    no line is shared. An entry that was changed again in the
    working file after being staged is a genuine overlap and
    refuses (BranchError from the mirror)."""
    cur_index = index_text
    cur_work = work_text
    for _ in range(10000):
        entries = _block_diff(repo, path, head_text, cur_index)
        if not entries:
            return cur_work
        entry = entries[0]
        cur_lines = cur_index.split("\n")
        if entry["change"] == "modified":
            hb, wb = entry["head"], entry["work"]
            new_index = "\n".join(
                cur_lines[: wb["start"]]
                + hb["text"].split("\n")
                + cur_lines[wb["end"] :]
            )
            if entry["cur_index"] == len(_split_blocks(cur_index)) - 1:
                new_index = _match_ending(new_index, head_text)
            elif (
                cur_index.endswith("\n")
                and new_index
                and not new_index.endswith("\n")
            ):
                new_index += "\n"
            cur_work = _mirror_text(
                cur_work,
                replace=(wb["text"], hb["text"]),
                eol_like=new_index,
            )
            cur_index = new_index
        elif entry["change"] == "added":
            wb = entry["work"]
            end, start = wb["end"], wb["start"]
            if end < len(cur_lines) and not cur_lines[end].strip():
                end += 1  # the blank separator after the block
            elif start > 0 and not cur_lines[start - 1].strip():
                start -= 1  # last block: the separator before it
            new_index = "\n".join(cur_lines[:start] + cur_lines[end:])
            if (
                cur_index.endswith("\n")
                and new_index
                and not new_index.endswith("\n")
            ):
                new_index += "\n"
            cur_work = _mirror_text(cur_work, remove=wb["text"])
            cur_index = new_index
        else:  # removed: put the committed block back in both
            block_lines = entry["head"]["text"].split("\n")
            cur_blocks = _split_blocks(cur_index)
            at = entry["cur_insert_at"]
            if at is not None and at < len(cur_blocks):
                line = cur_blocks[at]["start"]
                new_index = "\n".join(
                    cur_lines[:line] + block_lines + [""] + cur_lines[line:]
                )
                if at >= 1:
                    ins = (
                        entry["head"]["text"],
                        cur_blocks[at - 1]["text"],
                        "after",
                    )
                else:
                    ins = (entry["head"]["text"], None, "first")
            elif not cur_index:
                new_index = "\n".join(block_lines + [""])
                ins = (entry["head"]["text"], None, "append")
            elif cur_lines[-1] == "":
                base = cur_lines[:-1]
                sep = [] if (base and not base[-1].strip()) else [""]
                new_index = "\n".join(base + sep + block_lines + [""])
                ins = (entry["head"]["text"], None, "append")
            else:
                new_index = "\n".join(cur_lines + [""] + block_lines)
                ins = (entry["head"]["text"], None, "append")
            cur_work = _mirror_text(cur_work, insert=ins)
            cur_index = new_index
    raise BranchError(f"could not separate the staged changes in {path}")


def stash_selected(
    repo: Path,
    paths: list[str],
    name: str,
    unstaged: bool = False,
    created_how: str | None = None,
) -> dict:
    """Stash only the named files' STAGED changes under a name
    Marvin chose (Marvin, 2026-11-30: the stash operator lives
    in the staged changes section and applies to what is staged
    there). Unstaged changes to the same files stay in the
    working tree. These manual stashes are never auto-restored
    by switching; they wait in the picker's Stashes section,
    and popping one restores its changes as staged.

    With unstaged=True the same operator works from the
    unstaged section (Marvin, 2026-12-11: "I shouldn't need to
    stage just to stash"): the files' working-tree content --
    modified, deleted or untracked -- is captured whole (any
    staged layer of the same files goes with it, since the
    worktree content already includes it), and the paths are
    cleaned back to HEAD in index and worktree alike, so they
    leave the unstaged list. Other files, staged or not, are
    untouched. The stash has the same staged-only structure
    either way, so popping restores the files as staged.

    The new stash's message log gets its creation entry
    here ("Created from staged/unstaged files in Nest"
    by default). created_how="" skips that -- for callers
    building the stash in a scratch worktree (ReceiptDrop
    sync), who ensure the entry in the real repo instead,
    with their own how."""
    name = name.strip()
    if not name:
        raise BranchError("a stash name is required")
    if not paths:
        raise BranchError("no files selected")
    if merge_in_progress(repo):
        raise BranchError("a merge is in progress; resolve it first")
    if unstaged:
        known = {c["path"] for c in uncommitted_files(repo)}
        for path in paths:
            if path not in known:
                raise BranchError(f"not an unstaged file: {path}")
    else:
        staged = {c["path"] for c in staged_files(repo)}
        for path in paths:
            if path not in staged:
                raise BranchError(f"not a staged file: {path}")
    # Built by hand rather than with `git stash push
    # --staged`: on this git (2.53) that command creates the
    # entry and then fails its worktree cleanup ("patch does
    # not apply") whenever a stashed file -- or any other
    # staged file -- also carries unstaged changes, leaving
    # the change in both places. The plumbing below makes the
    # same entry (an index commit and a worktree commit over
    # the staged tree, stored under the name) and removes the
    # staged layer file by file, merging it out of any
    # unstaged remainder; a remainder that overlaps the staged
    # part refuses before anything changes.
    if unstaged:
        entries = {path: _worktree_entry(repo, path) for path in paths}
        for path in paths:
            if entries[path] == _tree_entry(repo, "HEAD", path):
                raise BranchError(
                    f"nothing unstaged to stash in {path}; "
                    "its changes are already staged"
                )
        kept = {
            path: _blob_bytes(
                repo,
                (head[1] if (head := _tree_entry(repo, "HEAD", path))
                 else None),
            )
            for path in paths
        }
    else:
        entries = {path: _index_entry(repo, path) for path in paths}
        kept = _staged_kept(repo, paths)
    # The staged tree: HEAD with the selected paths' entries
    # applied, built in a throwaway index.
    tree = _tree_with(repo, "HEAD", entries)
    branch = current_branch(repo)
    head_short = _git(repo, "rev-parse", "--short", "HEAD").stdout.strip()
    head_subject = _git(repo, "log", "--format=%s", "-1", "HEAD").stdout.strip()
    head = _git(repo, "rev-parse", "HEAD").stdout.strip()
    index_commit = _git(
        repo, "commit-tree", tree, "-p", head,
        "-m", f"index on {branch}: {head_short} {head_subject}",
    ).stdout.strip()
    work_commit = _git(
        repo, "commit-tree", tree, "-p", head, "-p", index_commit,
        "-m", f"On {branch}: {name}",
    ).stdout.strip()
    _git(
        repo, "stash", "store", "-m", f"On {branch}: {name}", work_commit
    )
    _lift_staged(repo, paths, kept)
    if created_how != "":
        stash_log_ensure_created(
            repo,
            name,
            how=created_how
            or (
                "from unstaged files in Nest"
                if unstaged
                else "from staged files in Nest"
            ),
        )
    return {"name": name, "stashed": list(paths)}


def stash_pop(repo: Path, commit: str) -> dict:
    """Apply the stash entry named by its commit hash and drop
    it from the stack."""
    selector, name = _selector_for_hash(repo, commit)
    _pop_selector(repo, selector)
    return {"popped": name}


class _NewBeanErrors(BranchError):
    """The apply would give fava new bean errors. Apply &
    Commit leaves the changes applied for this failure (the
    commit simply does not happen), so the errors can be
    reviewed and fixed where they sit (Marvin, 2026-12-01)."""


def _bean_errors(repo: Path, paths: list[str]) -> dict[str, list[str]]:
    """Beancount load errors per bean file -- the same
    errors fava displays for that book (fava lists the
    loader's errors). Each file is loaded the way fava loads
    it and only errors whose source is that file itself are
    kept, formatted "line N: message". A file that does not
    exist has no errors. A load that cannot even run raises
    BranchError, so a caller can refuse to proceed on an
    unverified state."""
    from beancount import loader

    out: dict[str, list[str]] = {}
    for path in paths:
        target = repo / path
        if not target.is_file():
            out[path] = []
            continue
        try:
            _entries, errors, _options = loader.load_file(
                str(target)
            )
        except Exception as exc:  # noqa: BLE001
            raise BranchError(
                f"the error check could not load {path}: {exc}"
            ) from exc
        mine: list[str] = []
        for err in errors:
            src = getattr(err, "source", None)
            if isinstance(src, dict):
                fname = src.get("filename")
                if fname and Path(fname).resolve() != \
                        target.resolve():
                    continue
                line = src.get("lineno")
            else:
                line = None
            msg = getattr(err, "message", None) or str(err)
            mine.append(f"line {line}: {msg}" if line else msg)
        out[path] = mine
    return out


def stash_apply_commit(repo: Path, commit: str) -> dict:
    """Apply a stash and commit what it held, as one commit
    named after the stash (Marvin, 2026-12-01: the Apply &
    Commit button beside Apply). All or nothing: if the
    apply fails, the pop machinery has already left the
    worktree as it was and kept the stash; if the commit
    cannot be made -- the stash held unstaged changes a
    commit cannot take, or the commit itself errors -- the
    applied paths are restored to HEAD and the stash entry
    is stored back (the same commit under the same name),
    so the state is exactly what it was before the attempt.
    Refuses when anything is already staged, so the commit
    holds only what the stash held. Before the commit, the
    bean files the stash touches are loaded again and any
    NEW beancount error in them -- one fava was not already
    displaying before the apply -- blocks the commit. That
    one failure leaves the changes applied (the stash is
    consumed, nothing is committed) so the errors can be
    reviewed and fixed where they sit; every other failure
    rolls the apply back into the stash as before (Marvin,
    2026-12-01: fava runs its own bean check with every
    change, so make sure it shows no new errors before the
    commit proceeds)."""
    if merge_in_progress(repo):
        raise BranchError("a merge is in progress; resolve it first")
    if staged_files(repo):
        raise BranchError(
            "there are staged changes already; commit or stash "
            "them first, so this commit holds only the stash"
        )
    selector, name = _selector_for_hash(repo, commit)
    # The commit message is the stash name without its
    # leading reason code (Marvin, 2026-12-01): "Nr 72.60
    # Tmobile" commits as "72.60 Tmobile". Names that do not
    # start with a reason code keep their full text.
    message = re.sub(r"^(?:Nn|Nr|Ne|Np|Rdy) ", "", name)
    subject = _git(
        repo, "log", "-1", "--format=%s", commit
    ).stdout.strip()
    parents = _commit_parents(repo, commit)
    paths = {
        pth
        for pth in _git(
            repo, "diff", "--name-only", "-z", parents[0], commit
        ).stdout.split("\0")
        if pth
    }
    if len(parents) > 2:
        paths |= {
            pth
            for pth in _git(
                repo, "ls-tree", "-r", "--name-only", "-z", parents[2]
            ).stdout.split("\0")
            if pth
        }
    bean_paths = sorted(p for p in paths if p.endswith(".bean"))
    baseline = _bean_errors(repo, bean_paths)
    _pop_selector(repo, selector)
    try:
        unstaged = [
            pth
            for pth in _git(
                repo, "diff", "--name-only", "-z", "--",
                *sorted(paths),
            ).stdout.split("\0")
            if pth
        ]
        if unstaged:
            raise BranchError(
                "the stash holds unstaged changes to "
                + ", ".join(unstaged)
                + ", which a commit cannot take"
            )
        if bean_paths:
            after = _bean_errors(repo, bean_paths)
            new_errors = [
                f"{pth}: {err}"
                for pth in bean_paths
                for err in after.get(pth, [])
                if err not in baseline.get(pth, [])
            ]
            if new_errors:
                raise _NewBeanErrors(
                    "fava would show new errors: "
                    + "; ".join(new_errors)
                )
        result = commit_staged(repo, message)
    except _NewBeanErrors as err:
        raise BranchError(
            f"applied but not committed ({err}); the changes "
            "are left applied so the errors can be reviewed"
        ) from err
    except BranchError as err:
        for path in sorted(paths):
            if _tree_entry(repo, "HEAD", path) is not None:
                _git(
                    repo, "restore", "--source=HEAD", "--staged",
                    "--worktree", "--", path,
                )
            else:
                _plumbing(
                    repo, "update-index", "--force-remove", "--", path
                )
                target = repo / path
                if target.is_file():
                    target.unlink()
        _git(repo, "stash", "store", "-m", subject, commit)
        raise BranchError(
            f"applied but not committed ({err}); the changes "
            "were put back into the stash"
        ) from err
    # The stash is committed; its message log has served
    # its purpose (Marvin, 2026-12-12), and its check
    # state goes with it (Marvin, 2026-12-21).
    stash_log_delete(repo, name)
    stash_checks_delete(name)
    return {"name": name, **result}


def stash_drop(repo: Path, commit: str) -> dict:
    """Drop the stash entry named by its commit hash. Its
    message log goes with it -- the stash is gone, unlike a
    plain apply, which keeps the log in case the work is
    re-stashed under the same name."""
    selector, name = _selector_for_hash(repo, commit)
    _git(repo, "stash", "drop", selector)
    stash_log_delete(repo, name)
    stash_checks_delete(name)
    return {"dropped": name}


# ------------------------------------------------ stash rebuilding
#
# A stash entry is a pair (or trio) of commits, and git objects
# are immutable, so changing anything inside a stash -- an
# entry in a stashed bean file, a document's name, the stash's
# own name -- means building a replacement entry and swapping
# it into the stack. The helpers below do that with plumbing
# only: trees are assembled in a throwaway index, commits are
# made with commit-tree, and the swap is stash store + drop of
# the old entry. The working tree and the real index are never
# touched, and no folder of files is ever created.


def _blob_bytes(repo: Path, blob: str | None) -> bytes | None:
    if blob is None:
        return None
    res = subprocess.run(
        ["git", "-C", str(repo), "cat-file", "blob", blob],
        capture_output=True,
    )
    return res.stdout if res.returncode == 0 else None


def _tree_entry(repo: Path, rev: str, path: str) -> tuple[str, str] | None:
    """A path's (mode, blob) in a revision's tree, or None."""
    out = _git(repo, "ls-tree", rev, "--", path).stdout.strip()
    if not out:
        return None
    meta, _ = out.split("\t", 1)
    mode, _, blob = meta.split(" ")
    return mode, blob


def _index_entry(repo: Path, path: str) -> tuple[str, str] | None:
    """A path's (mode, blob) in the index, or None."""
    out = _git(repo, "ls-files", "-s", "--", path).stdout.strip()
    if not out:
        return None
    meta, _ = out.split("\t", 1)
    mode, blob = meta.split(" ")[:2]
    return mode, blob


def _worktree_entry(repo: Path, path: str) -> tuple[str, str] | None:
    """A path's (mode, blob) as it sits in the working tree,
    hashing its current content into the object store, or
    None when the file is gone (a worktree deletion)."""
    import os
    import stat

    target = repo / path
    try:
        st = target.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(st.st_mode):
        return "120000", _hash_object(
            repo, os.readlink(target).encode()
        )
    if not stat.S_ISREG(st.st_mode):
        raise BranchError(f"not a regular file: {path}")
    mode = "100755" if st.st_mode & 0o111 else "100644"
    return mode, _hash_object(repo, target.read_bytes())


def _tree_with(
    repo: Path,
    tree: str,
    updates: dict[str, tuple[str, str] | None],
) -> str:
    """A new tree: the given tree with the path updates applied
    -- a (mode, blob) pair sets a path, None removes it. Built
    in a throwaway index; nothing is checked out."""
    import os
    import tempfile

    with tempfile.TemporaryDirectory(prefix="bp-tree-") as td:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(td) / "index")}

        def tmp_git(*args: str) -> str:
            res = subprocess.run(
                ["git", "-C", str(repo), *args],
                capture_output=True, text=True, errors="replace",
                env=env,
            )
            if res.returncode != 0:
                raise BranchError(
                    f"git {' '.join(args)} failed: "
                    f"{res.stderr.strip() or res.stdout.strip()}"
                )
            return res.stdout.strip()

        tmp_git("read-tree", tree)
        for path, entry in updates.items():
            if entry is None:
                tmp_git("update-index", "--force-remove", "--", path)
            else:
                tmp_git(
                    "update-index", "--add", "--cacheinfo",
                    f"{entry[0]},{entry[1]},{path}",
                )
        return tmp_git("write-tree")


def _staged_kept(repo: Path, paths: list[str]) -> dict[str, bytes | None]:
    """The worktree content each named file keeps once its
    staged layer is lifted out: the HEAD version, plus whatever
    the unstaged remainder adds on top of the staged version.
    Refuses when a remainder overlaps the staged part. Shared
    by stash_selected and stash_add."""
    import tempfile

    kept: dict[str, bytes | None] = {}
    with tempfile.TemporaryDirectory(prefix="bp-staged-kept-") as td:
        tmp = Path(td)
        for path in paths:
            head = _tree_entry(repo, "HEAD", path)
            index = _index_entry(repo, path)
            head_bytes = _blob_bytes(repo, head[1] if head else None)
            staged_bytes = _blob_bytes(repo, index[1] if index else None)
            target = repo / path
            work_bytes = target.read_bytes() if target.is_file() else None
            if work_bytes == staged_bytes:
                kept[path] = head_bytes
                continue
            if staged_bytes is None:
                # A staged deletion whose file was recreated in
                # the working tree: the recreation is unstaged
                # work and simply stays.
                kept[path] = work_bytes
                continue
            if path.endswith(".bean"):
                # Bean files separate by entry, not by line: an
                # unstaged entry appended after a staged one
                # shares no lines with it, yet a line merge calls
                # them overlapping.
                try:
                    kept_text = _worktree_without_staged(
                        repo,
                        path,
                        (head_bytes or b"").decode("utf-8"),
                        staged_bytes.decode("utf-8"),
                        (work_bytes or b"").decode("utf-8"),
                    )
                except BranchError:
                    raise BranchError(
                        f"the unstaged changes to {path} overlap "
                        "its staged part; stage the whole file or "
                        "unstage it before stashing"
                    )
                except UnicodeDecodeError:
                    raise BranchError(f"not a readable bean file: {path}")
                kept[path] = kept_text.encode("utf-8")
                continue
            cur_f, base_f, other_f = (
                tmp / "cur",
                tmp / "base",
                tmp / "other",
            )
            cur_f.write_bytes(work_bytes or b"")
            base_f.write_bytes(staged_bytes or b"")
            other_f.write_bytes(head_bytes or b"")
            res = subprocess.run(
                ["git", "merge-file", "-p", str(cur_f), str(base_f),
                 str(other_f)],
                capture_output=True,
            )
            if res.returncode != 0:
                raise BranchError(
                    f"the unstaged changes to {path} overlap its "
                    "staged part; stage the whole file or unstage "
                    "it before stashing"
                )
            kept[path] = res.stdout
    return kept


def _lift_staged(
    repo: Path, paths: list[str], kept: dict[str, bytes | None]
) -> None:
    """Lift the named files' staged layer out of the index and
    working tree after it has been stashed: the index entries
    go back to HEAD's, and each worktree file takes its kept
    content (or goes away, for a newly added file with nothing
    left)."""
    for path in paths:
        head = _tree_entry(repo, "HEAD", path)
        if head is None:
            _plumbing(repo, "update-index", "--force-remove", "--", path)
        else:
            _plumbing(
                repo, "update-index", "--add", "--cacheinfo",
                f"{head[0]},{head[1]},{path}",
            )
        target = repo / path
        if kept[path] is None:
            target.unlink(missing_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(kept[path])


def _commit_parents(repo: Path, commit: str) -> list[str]:
    out = _git(
        repo, "rev-list", "--parents", "-n", "1", commit
    ).stdout.split()
    return out[1:]


def _commit_message(repo: Path, commit: str) -> str:
    return _git(
        repo, "log", "--format=%B", "-n", "1", commit
    ).stdout.strip()


def _replace_stash(
    repo: Path,
    old_commit: str,
    *,
    w_tree: str | None = None,
    i_tree: str | None = None,
    u_tree: str | None = None,
    message: str | None = None,
) -> str:
    """Replace a stash entry with a rebuilt one: the same base
    commit, the same index and untracked commits (rebuilt too
    when their trees are given and differ), the same message
    unless a new one is given. The rebuilt entry is stored on
    top of the stack and the old entry dropped, so the stack
    keeps one entry with the same name. Returns the new commit
    hash -- the old one when nothing actually changed."""
    _stash_entry(repo, old_commit)
    parents = _commit_parents(repo, old_commit)
    if len(parents) < 2:
        raise BranchError("that is not a stash entry")
    base, index_commit = parents[0], parents[1]
    untracked = parents[2] if len(parents) > 2 else None
    old_w_tree = _git(
        repo, "rev-parse", f"{old_commit}^{{tree}}"
    ).stdout.strip()
    old_message = _commit_message(repo, old_commit)
    new_index = index_commit
    if i_tree is not None:
        old_i_tree = _git(
            repo, "rev-parse", f"{index_commit}^{{tree}}"
        ).stdout.strip()
        if i_tree != old_i_tree:
            new_index = _git(
                repo, "commit-tree", i_tree, "-p", base,
                "-m", _commit_message(repo, index_commit),
            ).stdout.strip()
    new_untracked = untracked
    if u_tree is not None:
        if untracked is None:
            raise BranchError("that stash has no untracked files")
        old_u_tree = _git(
            repo, "rev-parse", f"{untracked}^{{tree}}"
        ).stdout.strip()
        if u_tree != old_u_tree:
            new_untracked = _git(
                repo, "commit-tree", u_tree,
                "-m", _commit_message(repo, untracked),
            ).stdout.strip()
    if (
        (w_tree is None or w_tree == old_w_tree)
        and new_index == index_commit
        and new_untracked == untracked
        and (message is None or message == old_message)
    ):
        return old_commit
    args = [
        "commit-tree", w_tree or old_w_tree,
        "-p", base, "-p", new_index,
    ]
    if new_untracked:
        args += ["-p", new_untracked]
    args += ["-m", message if message is not None else old_message]
    new_commit = _git(repo, *args).stdout.strip()
    subject = _git(
        repo, "log", "--format=%s", "-n", "1", new_commit
    ).stdout.strip()
    _git(repo, "stash", "store", "-m", subject, new_commit)
    # The rebuilt entry now sits on top of the stack; the
    # original is the next entry carrying the old hash.
    for entry in stash_list(repo):
        if entry["commit"] == old_commit:
            _git(repo, "stash", "drop", entry["selector"])
            break
    return new_commit


def _stash_texts(repo: Path, commit: str, path: str) -> tuple[str, str]:
    """A bean file's (base, stashed) texts inside a stash
    entry: the first parent's version against the stash
    commit's -- or, for a file the stash holds as untracked,
    an empty base against the untracked tree's version."""
    _stash_entry(repo, commit)
    base = _rev_text(repo, f"{commit}^1", path) or ""
    cur = _rev_text(repo, commit, path)
    if cur is None:
        cur = _rev_text(repo, f"{commit}^3", path) or ""
    return base, cur


def _stash_rewrite_file(
    repo: Path, commit: str, path: str, new_text: str
) -> str:
    """Replace one file's content inside a stash entry and
    return the rebuilt entry's commit hash. The index commit
    is updated too when it holds the same version of the file
    (a staged-only stash), left alone when it holds the base
    version (an unstaged-only change), and the rewrite refuses
    when the stash holds two different versions of the file.
    A file the stash holds as untracked is rewritten in the
    untracked tree instead."""
    match = _stash_file_match(repo, commit, path)
    if match["status"] == "D":
        raise BranchError(
            f"{path} is deleted in that stash; "
            "apply the stash to change it"
        )
    parents = _commit_parents(repo, commit)
    base, index_commit = parents[0], parents[1]
    untracked = parents[2] if len(parents) > 2 else None
    new_blob = _hash_object(repo, new_text)
    w_entry = _tree_entry(repo, commit, path)
    if w_entry is None:
        if untracked is None or _tree_entry(repo, untracked, path) is None:
            raise BranchError(f"{path} is not in that stash")
        mode = _tree_entry(repo, untracked, path)[0]
        u_tree = _tree_with(
            repo, f"{untracked}^{{tree}}", {path: (mode, new_blob)}
        )
        return _replace_stash(repo, commit, u_tree=u_tree)
    w_tree = _tree_with(
        repo, f"{commit}^{{tree}}", {path: (w_entry[0], new_blob)}
    )
    i_tree = None
    i_text = _rev_text(repo, index_commit, path)
    if i_text is not None:
        base_text = _rev_text(repo, base, path)
        w_text = _rev_text(repo, commit, path)
        if i_text != base_text:
            if i_text != w_text:
                raise BranchError(
                    f"that stash holds different staged and "
                    f"unstaged versions of {path}; apply the "
                    "stash to edit it"
                )
            i_entry = _tree_entry(repo, index_commit, path)
            i_tree = _tree_with(
                repo, f"{index_commit}^{{tree}}",
                {path: (i_entry[0], new_blob)},
            )
    return _replace_stash(repo, commit, w_tree=w_tree, i_tree=i_tree)


def _stash_block_entry(
    repo: Path, commit: str, path: str, entry_id: str
) -> tuple[dict, str, str]:
    """One changed entry of a bean file inside a stash, with
    the stash's (base, current) texts for the file."""
    base_text, cur_text = _stash_texts(repo, commit, path)
    entry = next(
        (
            e
            for e in _block_diff(repo, path, base_text, cur_text)
            if e["id"] == entry_id
        ),
        None,
    )
    if entry is None:
        raise BranchError("that entry is no longer a change in that stash")
    return entry, base_text, cur_text


def stash_file_move(
    repo: Path, commit: str, path: str, target: str
) -> dict:
    """Move one file from one stash entry to another: the
    target gains the file with the content the source stash
    holds for it, and the source loses it (stash_file_delete's
    rule). A source entry left holding nothing is dropped. A
    file the target already holds is refused, so a move never
    overwrites. Bean files are edited inside a stash, never
    moved between stashes."""
    if path.endswith(".bean"):
        raise BranchError(
            "bean files are edited in the stash, not moved between stashes"
        )
    if target == commit:
        raise BranchError("the file is already in that stash")
    match = _stash_file_match(repo, commit, path)
    if match["status"] == "D":
        raise BranchError(f"{path} is a deletion in that stash")
    _stash_entry(repo, target)
    if path in {f["path"] for f in stash_files(repo, target)}:
        raise BranchError(f"that stash already holds {path}")
    parents = _commit_parents(repo, commit)
    untracked = parents[2] if len(parents) > 2 else None
    w_entry = _tree_entry(repo, commit, path)
    u_entry = (
        _tree_entry(repo, untracked, path) if untracked else None
    )
    entry = w_entry if w_entry is not None else u_entry
    if entry is None:
        raise BranchError(f"{path} is not in that stash")
    t_parents = _commit_parents(repo, target)
    t_base, t_index = t_parents[0], t_parents[1]
    t_untracked = t_parents[2] if len(t_parents) > 2 else None
    t_kwargs: dict = {}
    if w_entry is None and t_untracked is not None:
        # An untracked file stays untracked when the target
        # has an untracked tree of its own.
        t_kwargs["u_tree"] = _tree_with(
            repo, f"{t_untracked}^{{tree}}", {path: entry}
        )
    else:
        t_kwargs["w_tree"] = _tree_with(
            repo, f"{target}^{{tree}}", {path: entry}
        )
        w_tree = _git(
            repo, "rev-parse", f"{target}^{{tree}}"
        ).stdout.strip()
        i_tree = _git(
            repo, "rev-parse", f"{t_index}^{{tree}}"
        ).stdout.strip()
        if i_tree == w_tree:
            # A staged-only stash: the file lands staged too.
            t_kwargs["i_tree"] = _tree_with(
                repo, f"{t_index}^{{tree}}", {path: entry}
            )
    new_target = _replace_stash(repo, target, **t_kwargs)
    out = stash_file_delete(repo, commit, path)
    source_dropped = False
    if not stash_files(repo, out["hash"]):
        stash_drop(repo, out["hash"])
        source_dropped = True
    return {
        "path": path,
        "from_hash": out["hash"],
        "to_hash": new_target,
        "source_dropped": source_dropped,
    }


def stash_entry_get(
    repo: Path, commit: str, path: str, entry_id: str
) -> dict:
    """One changed entry of a bean file inside a stash, parsed
    for the entry editor -- entry_get's stash sibling. Docs
    resolve against the stash's own files as well as the
    working tree's changes."""
    if not path.endswith(".bean"):
        raise BranchError(f"not a bean file: {path}")
    if _stash_file_match(repo, commit, path)["status"] == "D":
        raise BranchError("that file is deleted in that stash")
    entry, _base, _cur = _stash_block_entry(repo, commit, path, entry_id)
    if entry["change"] == "removed":
        raise BranchError("a removed entry has nothing to edit")
    sfiles = stash_files(repo, commit)
    changed = (
        {c["path"] for c in changed_files(repo)}
        | {c["path"] for c in staged_files(repo)}
        | {f["path"] for f in sfiles}
    )
    # The stash's own document files, for the editor's
    # "use all documents in this stash" action: a renamed
    # document leaves the entry's reference pointing at the
    # old spelling, and the stash's files are the truth.
    stash_docs = sorted(
        f["path"]
        for f in sfiles
        if f["status"] != "D"
        and f["path"].startswith("f/")
        and not f["path"].endswith(".bean")
    )
    docs = [
        {
            "value": doc["value"],
            "path": _resolve_doc(repo, path, doc["value"], changed),
            "style": "full" if doc["value"].startswith("/") else "name",
        }
        for doc in entry["docs"]
    ]
    if entry["kind"] == "open":
        parts = _parse_open_block(entry["work"]["text"])
        return {
            "path": path,
            "stash": commit,
            "book": Path(path).name[:2],
            "kind": "open",
            "start_line": entry["work"]["start"] + 1,
            "end_line": entry["work"]["end"],
            "original_block": entry["work"]["text"],
            **parts,
            "docs": docs,
            "stash_docs": stash_docs,
        }
    if entry["kind"] != "transaction":
        raise BranchError("only transaction entries can be edited")
    parts = _parse_entry_block(entry["work"]["text"])
    return {
        "path": path,
        "stash": commit,
        "book": Path(path).name[:2],
        "kind": "transaction",
        "start_line": entry["work"]["start"] + 1,
        "end_line": entry["work"]["end"],
        "original_block": entry["work"]["text"],
        **parts,
        "docs": docs,
        "stash_docs": stash_docs,
    }


def _stash_edit_span(
    repo: Path,
    commit: str,
    path: str,
    entry_id: str,
    kind: str,
    start_line: int,
    end_line: int,
    original_block: str,
) -> tuple[str, int, int, str]:
    """The (block text, start, end, current text) a stash entry
    edit works on: addressed by the lines the editor loaded it
    from, guarded by the original block, or by entry id."""
    _base_text, cur_text = _stash_texts(repo, commit, path)
    if start_line and end_line:
        cur_lines = cur_text.split("\n")
        if not (1 <= start_line <= end_line <= len(cur_lines)):
            raise BranchError(
                "the entry's lines are out of range; reload the entry"
            )
        block_text = "\n".join(cur_lines[start_line - 1:end_line])
        if original_block and block_text != original_block:
            raise BranchError(
                "the entry has changed since it was loaded; "
                "reload the entry"
            )
        return block_text, start_line - 1, end_line, cur_text
    entry, _base, cur_text = _stash_block_entry(
        repo, commit, path, entry_id
    )
    if entry["kind"] != kind:
        raise BranchError(
            "only transaction entries can be edited"
            if kind == "transaction"
            else "only open directives are edited here"
        )
    if entry["change"] == "removed":
        raise BranchError("a removed entry cannot be edited")
    return (
        entry["work"]["text"],
        entry["work"]["start"],
        entry["work"]["end"],
        cur_text,
    )


def stash_entry_edit(
    repo: Path,
    commit: str,
    path: str,
    entry_id: str,
    *,
    date: str,
    payee: str,
    narrative: str,
    amount: str,
    from_account: str,
    to_account: str,
    docs: list[dict],
    start_line: int = 0,
    end_line: int = 0,
    original_block: str = "",
    postings: list[dict] | None = None,
    plaid_lines=None,
) -> dict:
    """Rewrite one changed transaction entry inside a stash:
    entry_edit's stash sibling. The rebuilt entry keeps the
    stash's name; the working tree and index are untouched. A
    doc line may name a file in the working tree or a file the
    stash itself holds."""
    if not path.endswith(".bean"):
        raise BranchError(f"not a bean file: {path}")
    if merge_in_progress(repo):
        raise BranchError("a merge is in progress; resolve it first")
    if _stash_file_match(repo, commit, path)["status"] == "D":
        raise BranchError("that file is deleted in that stash")
    block_text, work_start, work_end, cur_text = _stash_edit_span(
        repo, commit, path, entry_id, "transaction",
        start_line, end_line, original_block,
    )
    stash_paths = {f["path"] for f in stash_files(repo, commit)}
    new_block = _build_entry_block(
        block_text,
        date=date,
        payee=payee,
        narrative=narrative,
        amount=amount,
        from_account=from_account,
        to_account=to_account,
        docs=docs,
        postings=postings,
        book=Path(path).name[:2],
        doc_ok=lambda p: (repo / p).is_file() or p in stash_paths,
        plaid_lines=plaid_lines,
    )
    cur_lines = cur_text.split("\n")
    new_text = "\n".join(
        cur_lines[:work_start]
        + new_block.split("\n")
        + cur_lines[work_end:]
    )
    new_commit = _stash_rewrite_file(repo, commit, path, new_text)
    return {"path": path, "block": new_block, "hash": new_commit}


def stash_entry_create(
    repo: Path,
    commit: str,
    path: str,
    *,
    date: str,
    payee: str,
    narrative: str,
    amount: str,
    from_account: str,
    to_account: str,
    docs: list[str],
    plaid_lines=None,
) -> dict:
    """Append a new transaction entry to a bean file inside a
    stash: create_entry's stash sibling, for a deciphered
    stash submission whose file has no entry in the stash yet.
    docs are the doc values as they should appear (a full
    "/<book>/<Payee>/<file>" reference, or the filename only
    for a file filed in the payee's folder). The entry is
    appended at the end of the stashed file, as everywhere.
    from_account is charged -amount and to_account +amount;
    give both accounts, or neither for an entry with no
    postings yet."""
    from decimal import Decimal
    from decimal import InvalidOperation

    if not path.endswith(".bean"):
        raise BranchError(f"not a bean file: {path}")
    if merge_in_progress(repo):
        raise BranchError("a merge is in progress; resolve it first")
    if _stash_file_match(repo, commit, path)["status"] == "D":
        raise BranchError("that file is deleted in that stash")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date or ""):
        raise BranchError("a date (YYYY-MM-DD) is required")
    payee = _squash(payee or "")
    entry_narrative = (narrative or "").strip()
    from_account = (from_account or "").strip()
    to_account = (to_account or "").strip()
    if bool(from_account) != bool(to_account):
        raise BranchError("give both accounts, or neither")
    amount_text = ""
    if from_account:
        try:
            value = Decimal(str(amount))
        except (InvalidOperation, ValueError):
            raise BranchError("an amount is required") from None
        if value == 0:
            raise BranchError("the amount must not be zero")
        amount_text = f"{value:.2f}"
    esc = lambda s: s.replace("\\", "\\\\").replace('"', '\\"')
    header = f'{date} * "{esc(payee)}"'
    if entry_narrative:
        header += f' "{esc(entry_narrative)}"'
    lines = [header]
    for i, doc in enumerate(docs, 1):
        doc = str(doc or "").strip()
        if not doc:
            raise BranchError("a document needs a value")
        lines.append(f'  doc-{i}: "{esc(doc)}"')
    lines.extend(
        _plaid_block_lines(_plaid_lines(plaid_lines) or [])
    )
    if from_account:
        lines.append(_posting_line(from_account, f"-{amount_text}"))
        lines.append(_posting_line(to_account, amount_text))
    _base, cur_text = _stash_texts(repo, commit, path)
    text = cur_text
    if text and not text.endswith("\n"):
        text += "\n"
    if text and not text.endswith("\n\n"):
        text += "\n"
    text += "\n".join(lines) + "\n"
    new_commit = _stash_rewrite_file(repo, commit, path, text)
    return {"path": path, "block": "\n".join(lines), "hash": new_commit}


def stash_create_entry(
    repo: Path,
    commit: str,
    *,
    book: str,
    date: str,
    amount: str,
    payee: str,
    narrative: str,
    from_account: str,
    to_account: str,
    docs: list[dict],
    plaid_lines=None,
) -> dict:
    """Create one entry inside a stash, from documents the
    stash holds: create_entry's stash sibling (Marvin,
    2026-12-01 -- the Create Entry button on a stashed
    document, so an entry can be made in the stash without
    applying it and unstaging first). Every document is filed
    under its canonical name for the entry, inside the stash,
    and the entry is appended at the end of the book's bean
    file in the stash -- the bean file joins the stash (its
    base version plus the new entry) when the stash does not
    hold it yet. All of it lands as one rebuilt stash.
    docs are {"path", "style"} pairs in doc order; a "name"
    style writes the reference as the filename only, anything
    else as the full path. from_account is charged -amount
    and to_account +amount; give both, or neither for an
    entry with no postings yet."""
    from decimal import Decimal
    from decimal import InvalidOperation

    if merge_in_progress(repo):
        raise BranchError("a merge is in progress; resolve it first")
    _stash_entry(repo, commit)
    if book not in book_names(repo):
        raise BranchError(f"unknown book: {book}")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date or ""):
        raise BranchError("a date (YYYY-MM-DD) is required")
    try:
        value = Decimal(str(amount))
    except (InvalidOperation, ValueError):
        raise BranchError("an amount is required") from None
    if value == 0:
        raise BranchError("the amount must not be zero")
    amount_text = f"{value:.2f}"
    payee = _squash(payee or "")
    entry_narrative = (narrative or "").strip()
    squashed = _squash(narrative or "")
    from_account = (from_account or "").strip()
    to_account = (to_account or "").strip()
    if bool(from_account) != bool(to_account):
        raise BranchError("give both accounts, or neither")
    doc_paths = [str(d.get("path") or "") for d in docs]
    if not doc_paths or any(not p for p in doc_paths):
        raise BranchError("an entry needs at least one document")
    if len(set(doc_paths)) != len(doc_paths):
        raise BranchError("a document is listed twice")
    styles = [str(d.get("style") or "full") for d in docs]
    for style in styles:
        if style not in ("full", "name"):
            raise BranchError(f"unknown doc style: {style}")
    if "name" in styles and not payee:
        raise BranchError(
            "filename only needs a payee: the file must sit in "
            "the payee's folder"
        )
    for path in doc_paths:
        if path.endswith(".bean"):
            raise BranchError("bean files are not documents")
        if _stash_file_match(repo, commit, path)["status"] == "D":
            raise BranchError(f"{path} is deleted in that stash")

    parents = _commit_parents(repo, commit)
    base = parents[0]
    bean_path = f"b/{book}{date[2:4]}.bean"
    bean_in_stash = any(
        f["path"] == bean_path for f in stash_files(repo, commit)
    )
    if bean_in_stash:
        if _stash_file_match(repo, commit, bean_path)["status"] == "D":
            raise BranchError("that bean file is deleted in that stash")
        _b, bean_text = _stash_texts(repo, commit, bean_path)
    else:
        res = _git(
            repo, "show", f"{base}:{bean_path}", check=False
        )
        if res.returncode != 0:
            raise BranchError(f"no such bean file: {bean_path}")
        bean_text = res.stdout

    # File every document under its canonical name, as
    # create_entry does -- including its rule that files
    # carrying different narratives of their own keep them.
    own_narratives = [
        _squash(_parse_stem(Path(path).stem)["narrative"])
        for path in doc_paths
    ]
    per_file = len({n for n in own_narratives if n}) > 1
    claimed: set[str] = set()

    def taken(candidate: str) -> bool:
        return (
            candidate in claimed
            or _tree_entry(repo, commit, candidate) is not None
            or _tree_entry(repo, base, candidate) is not None
        )

    filed: list[dict] = []
    doc_values: list[str] = []
    changes: dict[str, tuple[str, str] | None] = {}
    for index, path in enumerate(doc_paths):
        ext = normalize_ext(Path(path).suffix)
        segments = [f"{date}_${amount_text}"]
        if payee:
            segments.append(payee)
        file_narrative = squashed
        if per_file and own_narratives[index]:
            file_narrative = own_narratives[index]
        if file_narrative:
            segments.append(file_narrative)
        folder = f"f/{book}/{payee}/" if payee else f"f/{book}/"
        plain = folder + "_".join(segments) + ext
        target = plain
        if target != path:
            n = 2
            while taken(target):
                target = (
                    folder + "_".join(segments) + str(n) + ext
                )
                n += 1
        claimed.add(target)
        current = _tree_entry(repo, commit, path)
        if target != path:
            changes[path] = None
            changes[target] = current
        filed.append({"from": path, "to": target})
        if styles[index] == "name":
            doc_values.append(Path(target).name)
        else:
            doc_values.append("/" + target[len("f/"):])

    esc = lambda s: s.replace("\\", "\\\\").replace('"', '\\"')
    header = f'{date} * "{esc(payee)}"'
    if entry_narrative:
        header += f' "{esc(entry_narrative)}"'
    lines = [header]
    for i, doc in enumerate(doc_values, 1):
        lines.append(f'  doc-{i}: "{esc(doc)}"')
    lines.extend(
        _plaid_block_lines(_plaid_lines(plaid_lines) or [])
    )
    if from_account:
        lines.append(_posting_line(from_account, f"-{amount_text}"))
        lines.append(_posting_line(to_account, amount_text))
    text = bean_text
    if text and not text.endswith("\n"):
        text += "\n"
    if text and not text.endswith("\n\n"):
        text += "\n"
    text += "\n".join(lines) + "\n"
    bean_blob = _hash_object(repo, text)
    bean_old = _tree_entry(repo, commit, bean_path)
    changes[bean_path] = (bean_old[0] if bean_old else "100644", bean_blob)

    # One rebuilt stash: the renames and the bean file land
    # together, each path following the same staged/unstaged
    # rule stash_add uses for its trees.
    w_updates: dict[str, tuple[str, str] | None] = {}
    i_updates: dict[str, tuple[str, str] | None] = {}
    for path, new in changes.items():
        w_old = _tree_entry(repo, commit, path)
        if w_old == new:
            continue
        i_old = _tree_entry(repo, parents[1], path)
        base_entry = _tree_entry(repo, base, path)
        w_updates[path] = new
        if i_old == w_old:
            i_updates[path] = new
        elif (
            i_old is not None
            and base_entry is not None
            and i_old[1] == base_entry[1]
        ):
            pass  # unstaged-only in the stash: worktree tree only
        elif i_old is None and base_entry is None:
            i_updates[path] = new
        else:
            raise BranchError(
                f"that stash holds different staged and "
                f"unstaged versions of {path}; apply the "
                "stash to change it"
            )
    w_tree = _tree_with(repo, f"{commit}^{{tree}}", w_updates)
    i_tree = (
        _tree_with(repo, f"{parents[1]}^{{tree}}", i_updates)
        if i_updates
        else None
    )
    new_commit = _replace_stash(
        repo, commit, w_tree=w_tree, i_tree=i_tree
    )
    return {
        "bean_file": bean_path,
        "entry": "\n".join(lines),
        "filed": filed,
        "docs": doc_values,
        "hash": new_commit,
    }


_BALANCE_LINE_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}) balance (\S+) +(-?[\d,]+\.\d{2}) USD[ \t]*$"
)
_ACCOUNT_RE = re.compile(
    r"^(Assets|Liabilities|Equity|Income|Expenses)"
    r"(:[A-Za-z0-9][A-Za-z0-9._-]*)+$"
)


def _balance_amount_end_col(text: str, account: str) -> int:
    """The column a balance amount ends at in this file: the
    modal end column among the account's own balance lines,
    else among all its balance lines, else 59 (the column
    the books' balance lines use)."""
    from collections import Counter

    own: Counter = Counter()
    all_ends: Counter = Counter()
    for line in text.splitlines():
        m = _BALANCE_LINE_RE.match(line)
        if not m:
            continue
        end = m.start(3) + len(m.group(3))
        all_ends[end] += 1
        if m.group(2) == account:
            own[end] += 1
    pool = own or all_ends
    return pool.most_common(1)[0][0] if pool else 59


def _balance_block(
    date: str,
    account: str,
    amount_text: str,
    doc_refs: list[str],
    end_col: int,
) -> list[str]:
    """One balance directive as it lands in a bean file: the
    amount right-aligned to end at end_col, doc lines under
    it."""
    prefix = f"{date} balance {account}"
    pad = end_col - len(amount_text) - len(prefix)
    lines = [f"{prefix}{' ' * max(pad, 2)}{amount_text} USD"]
    for i, ref in enumerate(doc_refs, 1):
        lines.append(f'  doc-{i}: "{ref}"')
    return lines


def _insert_balance(
    text: str, account: str, date: str, block: list[str]
) -> str:
    """Insert a balance block in its proper section of the
    bean file (Marvin, 2026-12-02): inside the
    ;#region <account> block at the top of the file, in date
    order among the account's balance directives. When the
    file has no region for the account, one is created after
    the file's existing regions (or after its header lines
    when it has none)."""
    lines = text.split("\n")
    start = end = None
    for i, line in enumerate(lines):
        if line.strip() == f";#region {account}":
            start = i
        elif (
            start is not None
            and line.strip() == f";#endregion {account}"
        ):
            end = i
            break
    if start is not None and end is not None:
        insert_at = None
        j = start + 1
        while j < end:
            m = _BALANCE_LINE_RE.match(lines[j])
            if m and m.group(2) == account:
                if m.group(1) > date:
                    insert_at = j
                    break
                j += 1
                while (
                    j < end
                    and lines[j][:1] in (" ", "\t")
                    and lines[j].strip()
                ):
                    j += 1
                insert_at = j
            else:
                j += 1
        if insert_at is None or insert_at >= end:
            # Appending inside the region: any blank line
            # separating the entries from ;#endregion stays
            # after the new block, not before it.
            k = end
            while k > start + 1 and not lines[k - 1].strip():
                k -= 1
            insert_at = k
        return "\n".join(
            lines[:insert_at] + block + lines[insert_at:]
        )
    region = [
        "",
        f";#region {account}",
        "",
        *block,
        "",
        f";#endregion {account}",
    ]
    # The end of the file's existing region cluster: scan
    # from the top while lines belong to regions or to the
    # directives inside them.
    last_end = None
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith(";#endregion"):
            last_end = i
        elif (
            last_end is not None
            and stripped
            and not stripped.startswith(";#region")
            and not _BALANCE_LINE_RE.match(line)
            and line[:1] not in (" ", "\t")
        ):
            break
    if last_end is not None:
        at = last_end + 1
        return "\n".join(lines[:at] + region + lines[at:])
    # No regions at all: after the header preamble (the
    # option/plugin/include lines at the top of the file).
    at = 0
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith(("option ", "plugin ", "include ")):
            at = i + 1
        elif stripped and at:
            break
    return "\n".join(lines[:at] + region + lines[at:])


def _balance_setup(
    repo: Path, book: str, date: str, amount: str, account: str
) -> tuple[str, str]:
    """Validate the parts a balance creation's two routes
    share; returns (amount_text, abs_amount_text). Unlike a
    transaction, a balance may be zero or negative."""
    from decimal import Decimal
    from decimal import InvalidOperation

    if book not in book_names(repo):
        raise BranchError(f"unknown book: {book}")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date or ""):
        raise BranchError("a date (YYYY-MM-DD) is required")
    try:
        value = Decimal(str(amount))
    except (InvalidOperation, ValueError):
        raise BranchError("an amount is required") from None
    if not _ACCOUNT_RE.match((account or "").strip()):
        raise BranchError("a valid account is required")
    return f"{value:.2f}", f"{abs(value):.2f}"


def _balance_doc_target(
    path: str, book: str, account: str, date: str, abs_text: str
) -> str:
    """A statement's canonical home for a balance directive:
    the account's own folder (named for the account's last
    part, as the books file them), named for the statement's
    own date (from its filename, else the balance date),
    its amount and the account's last part."""
    leaf = account.rsplit(":", 1)[-1]
    ext = normalize_ext(Path(path).suffix)
    own_date = _parse_stem(Path(path).stem)["date"] or date
    return (
        f"f/{book}/{leaf}/"
        f"{own_date}_${abs_text}_{leaf}_Statement{ext}"
    )


def create_balance(
    repo: Path,
    paths: list[str],
    book: str,
    date: str,
    amount: str,
    account: str,
) -> dict:
    """Create one balance directive for one or more changed
    files (Marvin, 2026-12-02 -- an end-of-month statement
    needs a balance entry, not a transaction). Each file is
    filed under the account's folder with its statement
    name, and the directive is inserted into the account's
    ;#region section of the book's bean file for the date's
    year, in date order -- not appended at the bottom."""
    paths = list(dict.fromkeys(paths))
    if not paths:
        raise BranchError("no files given")
    amount_text, abs_text = _balance_setup(
        repo, book, date, amount, account
    )
    account = account.strip()
    for path in paths:
        _validate_file_op(repo, path)
    bean_name = f"{book}{date[2:4]}.bean"
    bean_path = repo / "b" / bean_name
    if not bean_path.is_file():
        raise BranchError(f"no such bean file: b/{bean_name}")
    claimed: set[str] = set()
    filed: list[dict] = []
    docs: list[str] = []
    for path in paths:
        plain = _balance_doc_target(
            path, book, account, date, abs_text
        )
        target = (
            plain
            if plain == path
            else _numbered_target(repo, plain, claimed)
        )
        claimed.add(target)
        if target != path:
            rename_file(repo, path, target)
        filed.append({"from": path, "to": target})
        docs.append("/" + target[len("f/"):])
    text = bean_path.read_text()
    block = _balance_block(
        date,
        account,
        amount_text,
        docs,
        _balance_amount_end_col(text, account),
    )
    bean_path.write_text(_insert_balance(text, account, date, block))
    return {
        "bean_file": f"b/{bean_name}",
        "entry": "\n".join(block),
        "filed": filed,
        "docs": docs,
    }


def stash_create_balance(
    repo: Path,
    commit: str,
    *,
    book: str,
    date: str,
    amount: str,
    account: str,
    docs: list[dict],
) -> dict:
    """Create one balance directive inside a stash, from
    documents the stash holds: create_balance's stash
    sibling (Marvin, 2026-12-02). Every document is filed
    under the account's folder with its statement name,
    inside the stash, and the directive is inserted into
    the account's ;#region section of the book's bean file
    in the stash -- the bean file joins the stash (its base
    version plus the directive) when the stash does not
    hold it yet. All of it lands as one rebuilt stash.
    docs are {"path", "style"} pairs in doc order; the
    reference is always the full path, as the books'
    statement balances write it."""
    if merge_in_progress(repo):
        raise BranchError("a merge is in progress; resolve it first")
    _stash_entry(repo, commit)
    amount_text, abs_text = _balance_setup(
        repo, book, date, amount, account
    )
    account = account.strip()
    doc_paths = [str(d.get("path") or "") for d in docs]
    if not doc_paths or any(not p for p in doc_paths):
        raise BranchError(
            "a balance entry needs at least one document"
        )
    if len(set(doc_paths)) != len(doc_paths):
        raise BranchError("a document is listed twice")
    for path in doc_paths:
        if path.endswith(".bean"):
            raise BranchError("bean files are not documents")
        if _stash_file_match(repo, commit, path)["status"] == "D":
            raise BranchError(f"{path} is deleted in that stash")

    parents = _commit_parents(repo, commit)
    base = parents[0]
    bean_path = f"b/{book}{date[2:4]}.bean"
    bean_in_stash = any(
        f["path"] == bean_path for f in stash_files(repo, commit)
    )
    if bean_in_stash:
        if _stash_file_match(repo, commit, bean_path)["status"] == "D":
            raise BranchError("that bean file is deleted in that stash")
        _b, bean_text = _stash_texts(repo, commit, bean_path)
    else:
        res = _git(
            repo, "show", f"{base}:{bean_path}", check=False
        )
        if res.returncode != 0:
            raise BranchError(f"no such bean file: {bean_path}")
        bean_text = res.stdout

    claimed: set[str] = set()

    def taken(candidate: str) -> bool:
        return (
            candidate in claimed
            or _tree_entry(repo, commit, candidate) is not None
            or _tree_entry(repo, base, candidate) is not None
        )

    filed: list[dict] = []
    doc_values: list[str] = []
    changes: dict[str, tuple[str, str] | None] = {}
    for path in doc_paths:
        plain = _balance_doc_target(
            path, book, account, date, abs_text
        )
        target = plain
        if target != path:
            n = 2
            while taken(target):
                stem = plain[: -len(Path(plain).suffix)] if Path(plain).suffix else plain
                target = f"{stem}{n}{Path(plain).suffix}"
                n += 1
        claimed.add(target)
        current = _tree_entry(repo, commit, path)
        if target != path:
            changes[path] = None
            changes[target] = current
        filed.append({"from": path, "to": target})
        doc_values.append("/" + target[len("f/"):])

    block = _balance_block(
        date,
        account,
        amount_text,
        doc_values,
        _balance_amount_end_col(bean_text, account),
    )
    text = _insert_balance(bean_text, account, date, block)
    bean_blob = _hash_object(repo, text)
    bean_old = _tree_entry(repo, commit, bean_path)
    changes[bean_path] = (bean_old[0] if bean_old else "100644", bean_blob)

    # One rebuilt stash: the renames and the bean file land
    # together, each path following the same staged/unstaged
    # rule stash_add uses for its trees.
    w_updates: dict[str, tuple[str, str] | None] = {}
    i_updates: dict[str, tuple[str, str] | None] = {}
    for path, new in changes.items():
        w_old = _tree_entry(repo, commit, path)
        if w_old == new:
            continue
        i_old = _tree_entry(repo, parents[1], path)
        base_entry = _tree_entry(repo, base, path)
        w_updates[path] = new
        if i_old == w_old:
            i_updates[path] = new
        elif (
            i_old is not None
            and base_entry is not None
            and i_old[1] == base_entry[1]
        ):
            pass  # unstaged-only in the stash: worktree tree only
        elif i_old is None and base_entry is None:
            i_updates[path] = new
        else:
            raise BranchError(
                f"that stash holds different staged and "
                f"unstaged versions of {path}; apply the "
                "stash to change it"
            )
    w_tree = _tree_with(repo, f"{commit}^{{tree}}", w_updates)
    i_tree = (
        _tree_with(repo, f"{parents[1]}^{{tree}}", i_updates)
        if i_updates
        else None
    )
    new_commit = _replace_stash(
        repo, commit, w_tree=w_tree, i_tree=i_tree
    )
    return {
        "bean_file": bean_path,
        "entry": "\n".join(block),
        "filed": filed,
        "docs": doc_values,
        "hash": new_commit,
    }


def stash_entry_move_bottom(
    repo: Path, commit: str, path: str, entry_id: str
) -> dict:
    """Move an added transaction entry to the bottom of a
    bean file inside a stash (Marvin, 2026-12-01): a booking
    pass sometimes lands a new entry near the top of the
    file, but new entries belong at the end. Only a
    transaction the stash adds can move -- not a modification
    (its place is where its original sits), not a balance
    entry, not an open directive -- and an entry already at
    the bottom stays put."""
    if not path.endswith(".bean"):
        raise BranchError(f"not a bean file: {path}")
    if merge_in_progress(repo):
        raise BranchError("a merge is in progress; resolve it first")
    if _stash_file_match(repo, commit, path)["status"] == "D":
        raise BranchError("that file is deleted in that stash")
    entry, _base_text, cur_text = _stash_block_entry(
        repo, commit, path, entry_id
    )
    if entry["kind"] != "transaction":
        raise BranchError("only a transaction entry can be moved")
    if entry["change"] != "added":
        raise BranchError(
            "only an added entry can be moved to the bottom"
        )
    cur_lines = cur_text.split("\n")
    start, end = entry["work"]["start"], entry["work"]["end"]
    if all(not line.strip() for line in cur_lines[end:]):
        raise BranchError("that entry is already at the bottom")
    block_lines = cur_lines[start:end]
    rest = cur_lines[:start] + cur_lines[end:]
    while rest and not rest[-1].strip():
        rest.pop()
    text = "\n".join(rest)
    if text:
        text += "\n\n"
    text += "\n".join(block_lines) + "\n"
    # The file always ends with a CRLF (Marvin, 2026-12-01):
    # an LF-only tail becomes CRLF; a CRLF tail already ends
    # that way and stays.
    if text.endswith("\n") and not text.endswith("\r\n"):
        text = text[:-1] + "\r\n"
    new_commit = _stash_rewrite_file(repo, commit, path, text)
    return {"path": path, "hash": new_commit}


def stash_open_edit(
    repo: Path,
    commit: str,
    path: str,
    entry_id: str,
    *,
    date: str,
    account: str,
    currency: str,
    docs: list[dict],
    start_line: int = 0,
    end_line: int = 0,
    original_block: str = "",
) -> dict:
    """Rewrite one changed open directive inside a stash:
    open_edit's stash sibling."""
    if not path.endswith(".bean"):
        raise BranchError(f"not a bean file: {path}")
    if merge_in_progress(repo):
        raise BranchError("a merge is in progress; resolve it first")
    if _stash_file_match(repo, commit, path)["status"] == "D":
        raise BranchError("that file is deleted in that stash")
    block_text, work_start, work_end, cur_text = _stash_edit_span(
        repo, commit, path, entry_id, "open",
        start_line, end_line, original_block,
    )
    parts = _parse_open_block(block_text)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date or ""):
        raise BranchError("a date (YYYY-MM-DD) is required")
    segments = (account or "").strip().split(":")
    if segments[0] not in ACCOUNT_ROOTS:
        raise BranchError(
            "the account must start with one of: "
            + ", ".join(ACCOUNT_ROOTS)
        )
    if len(segments) < 2 or any(
        not _ACCOUNT_SEGMENT_RE.match(seg) for seg in segments
    ):
        raise BranchError(
            "the account needs a subaccount after the root, "
            "each part starting with a capital letter or a digit"
        )
    account = ":".join(segments)
    currency = (currency or "").strip()
    if currency and not re.fullmatch(r"\S+", currency):
        raise BranchError("the currency must be a single token")
    header = f"{date} open {account}"
    if currency:
        header += f" {currency}"
    header += parts["suffix"]
    stash_paths = {f["path"] for f in stash_files(repo, commit)}
    lines = [header]
    for i, doc in enumerate(docs, 1):
        doc_path = str(doc.get("path") or "")
        if doc_path:
            if not doc_path.startswith("f/") or not (
                (repo / doc_path).is_file() or doc_path in stash_paths
            ):
                raise BranchError(f"no such document file: {doc_path}")
            if doc.get("style") == "name":
                value = Path(doc_path).name
            else:
                value = "/" + doc_path[len("f/"):]
        else:
            value = str(doc.get("value") or "")
            if not value:
                raise BranchError("a document needs a file or a value")
        lines.append(f'  doc-{i}: "{value}"')
    lines.extend(parts["other_meta"])
    new_block = "\n".join(lines)
    cur_lines = cur_text.split("\n")
    new_text = "\n".join(
        cur_lines[:work_start]
        + new_block.split("\n")
        + cur_lines[work_end:]
    )
    new_commit = _stash_rewrite_file(repo, commit, path, new_text)
    return {"path": path, "block": new_block, "hash": new_commit}


def stash_entry_undo(
    repo: Path, commit: str, path: str, entry_id: str
) -> dict:
    """Reverse one changed entry's change inside a stash:
    entry_undo's stash sibling. An added entry is taken out, a
    changed entry goes back to the stash base's text, a removed
    entry is put back. Works on any block kind."""
    if not path.endswith(".bean"):
        raise BranchError(f"not a bean file: {path}")
    if merge_in_progress(repo):
        raise BranchError("a merge is in progress; resolve it first")
    entry, base_text, cur_text = _stash_block_entry(
        repo, commit, path, entry_id
    )
    cur_lines = cur_text.split("\n")
    if entry["change"] == "modified":
        hb = entry["head"]
        wb = entry["work"]
        new_lines = (
            cur_lines[: wb["start"]]
            + hb["text"].split("\n")
            + cur_lines[wb["end"]:]
        )
    elif entry["change"] == "added":
        wb = entry["work"]
        end, start = wb["end"], wb["start"]
        if end < len(cur_lines) and not cur_lines[end].strip():
            end += 1  # take the blank separator after the block too
        elif start > 0 and not cur_lines[start - 1].strip():
            start -= 1  # last block: take the separator before it
        new_lines = cur_lines[:start] + cur_lines[end:]
    else:  # removed: put the base block back where it belongs
        block_lines = entry["head"]["text"].split("\n")
        cur_blocks = _split_blocks(cur_text)
        at = entry["cur_insert_at"]
        if at is not None and at < len(cur_blocks):
            line = cur_blocks[at]["start"]
            new_lines = cur_lines[:line] + block_lines + [""] + cur_lines[line:]
        elif not cur_text:
            new_lines = block_lines + [""]
        elif cur_lines[-1] == "":
            base = cur_lines[:-1]
            sep = [] if (base and not base[-1].strip()) else [""]
            new_lines = base + sep + block_lines + [""]
        else:
            new_lines = cur_lines + [""] + block_lines
    new_text = "\n".join(new_lines)
    if (
        entry["change"] == "modified"
        and entry["cur_index"] == len(_split_blocks(cur_text)) - 1
    ):
        new_text = _match_ending(new_text, base_text)
    elif cur_text.endswith("\n") and new_text and not new_text.endswith("\n"):
        new_text += "\n"
    new_commit = _stash_rewrite_file(repo, commit, path, new_text)
    return {"path": path, "change": entry["change"], "hash": new_commit}


def _remove_doc_refs(
    bean_path: str, text: str, target: str
) -> tuple[str, int]:
    """Remove doc lines in one bean text that reference
    ``target`` (Marvin, 2026-12-19: deleting a file from a
    stash also removes its reference from the bean entry).

    References resolve by form (_resolve_doc_value: bare
    filename under f/<book>/<payee>/, leading-slash rooted at
    f/, f/-relative, full repo path); a t/ preview copy stands
    for the file under f/. In a block a removal touches, the
    remaining doc-n keys renumber contiguously from 1,
    zero-padded to two digits while more than ten remain.
    Returns (new_text, references_removed)."""
    targets = {target}
    if target.startswith("t/f/"):
        targets.add(target[2:])
    elif target.startswith("f/"):
        targets.add("t/" + target)
    lines = text.split("\n")
    drop: set[int] = set()
    for block in _split_blocks(text):
        payee = _block_summary(block["text"])["payee"]
        doc_lines: list[int] = []
        removed_here = False
        for i in range(block["start"], block["end"]):
            m = _DOC_META_RE.match(lines[i])
            if not m:
                continue
            if _resolve_doc_value(bean_path, payee, m.group(3)) in targets:
                drop.add(i)
                removed_here = True
            elif m.group(2).startswith("doc-"):
                doc_lines.append(i)
        if removed_here and doc_lines:
            width = 2 if len(doc_lines) > 10 else 1
            for n, i in enumerate(doc_lines, 1):
                m = _DOC_META_RE.match(lines[i])
                indent, _key, value, tail = m.groups()
                lines[i] = (
                    f'{indent}doc-{n:0{width}d}: "{value}"{tail}'
                )
    if not drop:
        return text, 0
    kept = [ln for i, ln in enumerate(lines) if i not in drop]
    return "\n".join(kept), len(drop)


def stash_file_delete(repo: Path, commit: str, path: str) -> dict:
    """Take one file out of a stash entry: an added file is
    removed from the entry's trees; a modified file's stashed
    version is dropped (the trees go back to the base version
    of it), so the entry no longer touches the file. Bean
    files are edited inside the stash, never deleted from it.

    When the file will not exist once taken out (it is not in
    the base), doc lines in the stash's bean files that
    reference it are removed too, remaining doc-n keys
    renumbered (Marvin, 2026-12-19). A modified file reverts
    to its committed version, so references to it stay valid
    and are left alone."""
    if path.endswith(".bean"):
        raise BranchError(
            "bean files are edited in the stash, not deleted from it"
        )
    match = _stash_file_match(repo, commit, path)
    if match["status"] == "D":
        raise BranchError(f"{path} is already a deletion in that stash")
    parents = _commit_parents(repo, commit)
    base, index_commit = parents[0], parents[1]
    untracked = parents[2] if len(parents) > 2 else None
    base_entry = _tree_entry(repo, base, path)
    updates: dict[str, dict] = {"w": {}, "i": {}, "u": {}}
    if _tree_entry(repo, commit, path) is not None:
        updates["w"][path] = base_entry
    if _tree_entry(repo, index_commit, path) is not None:
        updates["i"][path] = base_entry
    if untracked and _tree_entry(repo, untracked, path) is not None:
        updates["u"][path] = None
    refs_removed = 0
    if base_entry is None:
        # The file is gone once taken out: strip its doc
        # references from every bean version the stash holds.
        # The working tree version always; the index version
        # only when it carries a staged change (an index still
        # at base must not gain one); an untracked bean too.
        bean_paths = [
            p for p in _git(
                repo, "ls-tree", "-r", "--name-only", commit, "--", "b"
            ).stdout.splitlines()
            if p.endswith(".bean") and not p.endswith("All.bean")
        ]
        if untracked:
            bean_paths += [
                p for p in _git(
                    repo, "ls-tree", "-r", "--name-only",
                    untracked, "--", "b",
                ).stdout.splitlines()
                if p.endswith(".bean")
                and not p.endswith("All.bean")
                and p not in bean_paths
            ]
        layers = [("w", commit, True), ("i", index_commit, False)]
        if untracked:
            layers.append(("u", untracked, True))
        for bean_path in bean_paths:
            if bean_path == path:
                continue
            base_text = _rev_text(repo, base, bean_path)
            for layer, rev, always in layers:
                entry = _tree_entry(repo, rev, bean_path)
                if entry is None:
                    continue
                text = _rev_text(repo, rev, bean_path)
                if text is None or (not always and text == base_text):
                    continue
                new_text, removed = _remove_doc_refs(
                    bean_path, text, path
                )
                if removed:
                    updates[layer][bean_path] = (
                        entry[0], _hash_object(repo, new_text)
                    )
                    if layer in ("w", "u"):
                        refs_removed += removed
    kwargs: dict = {}
    for layer, rev in (
        ("w", commit), ("i", index_commit), ("u", untracked)
    ):
        if rev and updates[layer]:
            kwargs[f"{layer}_tree"] = _tree_with(
                repo, f"{rev}^{{tree}}", updates[layer]
            )
    new_commit = _replace_stash(repo, commit, **kwargs)
    return {
        "path": path, "hash": new_commit,
        "refs_removed": refs_removed,
    }


def _rename_doc_refs(
    bean_path: str, text: str, old: str, new: str
) -> tuple[str, int]:
    """Rename doc lines in one bean text that reference
    ``old`` so they reference ``new`` (Marvin, 2026-12-19:
    renaming a file in a stash renames its reference in the
    bean entry to match).

    References resolve by form (_resolve_doc_value: bare
    filename under f/<book>/<payee>/, leading-slash rooted at
    f/, f/-relative, full repo path); a t/ preview copy stands
    for the file under f/. The rewritten value keeps the same
    form -- a bare reference whose file leaves the payee
    folder becomes the leading-slash form -- and the doc-n
    key is preserved exactly. Returns (new_text, renamed)."""
    targets = {old}
    if old.startswith("t/f/"):
        targets.add(old[2:])
    elif old.startswith("f/"):
        targets.add("t/" + old)
    book = Path(bean_path).name[:2]
    lines = text.split("\n")
    renamed = 0
    for block in _split_blocks(text):
        payee = _block_summary(block["text"])["payee"]
        for i in range(block["start"], block["end"]):
            m = _DOC_META_RE.match(lines[i])
            if not m:
                continue
            indent, key, value, tail = m.groups()
            if _resolve_doc_value(bean_path, payee, value) not in targets:
                continue
            if "/" not in value:
                if new.rsplit("/", 1)[0] == f"f/{book}/{payee}":
                    new_value = new.rsplit("/", 1)[-1]
                elif new.startswith("f/"):
                    new_value = "/" + new[2:]
                else:
                    new_value = new
            elif value.startswith("/"):
                new_value = "/" + new[2:] if new.startswith("f/") else new
            elif value.startswith("t/"):
                new_value = (
                    "t/" + new if new.startswith("f/") else new
                )
            elif value.startswith("f/"):
                new_value = new
            else:  # f/-relative form
                new_value = new[2:] if new.startswith("f/") else new
            if new_value != value:
                lines[i] = f'{indent}{key}: "{new_value}"{tail}'
                renamed += 1
    if not renamed:
        return text, 0
    return "\n".join(lines), renamed


def stash_file_rename(
    repo: Path, commit: str, path: str, new_path: str
) -> dict:
    """Rename one file inside a stash entry: the entry's trees
    trade the old path for the new one, carrying the stashed
    content, and doc lines in the stash's bean files that
    reference the file are renamed to the new name/path in
    the same rebuilt stash (Marvin, 2026-12-19)."""
    if path.endswith(".bean"):
        raise BranchError(
            "bean files are edited in the stash, not renamed in it"
        )
    new_path = new_path.strip()
    if "\n" in new_path or "\r" in new_path:
        raise BranchError("the new path must be a single line")
    if not new_path or new_path == path:
        raise BranchError("the new path is the same as the current one")
    if new_path.endswith(".bean"):
        raise BranchError("file operations do not apply to .bean files")
    resolved = (repo / new_path).resolve()
    if not resolved.is_relative_to(repo.resolve()):
        raise BranchError(f"path escapes the repository: {new_path}")
    match = _stash_file_match(repo, commit, path)
    if match["status"] == "D":
        raise BranchError(f"{path} is a deletion in that stash")
    if new_path in {f["path"] for f in stash_files(repo, commit)}:
        raise BranchError(f"that stash already holds {new_path}")
    parents = _commit_parents(repo, commit)
    base, index_commit = parents[0], parents[1]
    untracked = parents[2] if len(parents) > 2 else None
    for rev in (base, commit, index_commit, untracked):
        if rev and _tree_entry(repo, rev, new_path) is not None:
            raise BranchError(f"a file already exists at {new_path}")
    if resolved.exists():
        raise BranchError(f"a file already exists at {new_path}")
    base_entry = _tree_entry(repo, base, path)
    w_entry = _tree_entry(repo, commit, path)
    u_entry = (
        _tree_entry(repo, untracked, path) if untracked else None
    )
    i_entry = _tree_entry(repo, index_commit, path)
    updates: dict[str, dict] = {"w": {}, "i": {}, "u": {}}
    if u_entry is not None:
        updates["u"] = {path: None, new_path: u_entry}
    if w_entry is not None:
        updates["w"] = {path: base_entry, new_path: w_entry}
    if i_entry is not None and w_entry is not None:
        if i_entry[1] == w_entry[1]:
            updates["i"] = {path: base_entry, new_path: i_entry}
        elif base_entry is None or i_entry[1] != base_entry[1]:
            raise BranchError(
                f"that stash holds different staged and unstaged "
                f"versions of {path}; apply the stash to rename it"
            )
    # Rename the file's doc references in every bean version
    # the stash holds: the working tree version always; the
    # index version only when it carries a staged change (an
    # index still at base must not gain one); an untracked
    # bean too -- the same layer rule as stash_file_delete.
    refs_renamed = 0
    bean_paths = [
        p for p in _git(
            repo, "ls-tree", "-r", "--name-only", commit, "--", "b"
        ).stdout.splitlines()
        if p.endswith(".bean") and not p.endswith("All.bean")
    ]
    if untracked:
        bean_paths += [
            p for p in _git(
                repo, "ls-tree", "-r", "--name-only",
                untracked, "--", "b",
            ).stdout.splitlines()
            if p.endswith(".bean")
            and not p.endswith("All.bean")
            and p not in bean_paths
        ]
    layers = [("w", commit, True), ("i", index_commit, False)]
    if untracked:
        layers.append(("u", untracked, True))
    for bean_path in bean_paths:
        base_text = _rev_text(repo, base, bean_path)
        for layer, rev, always in layers:
            entry = _tree_entry(repo, rev, bean_path)
            if entry is None:
                continue
            text = _rev_text(repo, rev, bean_path)
            if text is None or (not always and text == base_text):
                continue
            new_text, renamed = _rename_doc_refs(
                bean_path, text, path, new_path
            )
            if renamed:
                updates[layer][bean_path] = (
                    entry[0], _hash_object(repo, new_text)
                )
                if layer in ("w", "u"):
                    refs_renamed += renamed
    kwargs: dict = {}
    for layer, rev in (
        ("w", commit), ("i", index_commit), ("u", untracked)
    ):
        if rev and updates[layer]:
            kwargs[f"{layer}_tree"] = _tree_with(
                repo, f"{rev}^{{tree}}", updates[layer]
            )
    new_commit = _replace_stash(repo, commit, **kwargs)
    return {
        "path": path, "new_path": new_path, "hash": new_commit,
        "refs_renamed": refs_renamed,
    }


def stash_rename(repo: Path, commit: str, new_name: str) -> dict:
    """Rename a stash entry (Marvin, 2026-11-30). A stash's
    name lives in its commit message, so the entry is rebuilt
    with the new name and swapped into the stack; its contents
    do not change."""
    new_name = new_name.strip()
    if not new_name:
        raise BranchError("a stash name is required")
    entry = _stash_entry(repo, commit)
    branch = entry["branch"]
    message = f"On {branch}: {new_name}" if branch else new_name
    new_commit = _replace_stash(repo, commit, message=message)
    stash_log_rename(repo, entry["name"], new_name)
    stash_badge_na_rename(entry["name"], new_name)
    stash_checks_rename(entry["name"], new_name)
    return {"name": new_name, "hash": new_commit}


def _stash_add_bean_text(
    repo: Path,
    target: str,
    path: str,
    base_commit: str,
    source_text: str | None = ...,
) -> str:
    """Merge the staged entry changes of one bean file into
    the version of it a stash already holds. The stash must
    have been made from the current HEAD's version of the
    file; each staged change is applied by block text, so a
    change to an entry the stash itself changed (or removed)
    refuses rather than guessing. source_text overrides the
    index version as the change source (the working-tree
    version, when adding from the unstaged section); None
    there means the file is deleted in the working tree."""
    stash_base = _rev_text(repo, base_commit, path) or ""
    head_text = _head_text(repo, path) or ""
    if stash_base != head_text:
        raise BranchError(
            f"that stash was made from a different version of "
            f"{path}; apply the stash to add to it"
        )
    if source_text is ...:
        index_text = _index_text(repo, path)
        if index_text is None:
            raise BranchError(
                f"{path} is deleted in the index; unstage the "
                "deletion to add the file to a stash"
            )
    elif source_text is None:
        raise BranchError(
            f"{path} is deleted in the working tree; restore "
            "it to add the file to a stash that already "
            "holds it"
        )
    else:
        index_text = source_text
    _base, stash_cur = _stash_texts(repo, target, path)
    if index_text == head_text:
        return stash_cur
    index_blocks = _split_blocks(index_text)
    new_text = stash_cur
    for change in _block_diff(repo, path, head_text, index_text):
        try:
            if change["change"] == "modified":
                new_text = _mirror_text(
                    new_text,
                    replace=(change["head"]["text"], change["work"]["text"]),
                )
            elif change["change"] == "removed":
                new_text = _mirror_text(
                    new_text, remove=change["head"]["text"]
                )
            else:  # added: after its predecessor in the staged text
                ci = change["cur_index"]
                if ci is not None and ci > 0:
                    after = index_blocks[ci - 1]["text"]
                    new_text = _mirror_text(
                        new_text,
                        insert=(change["work"]["text"], after, "after"),
                    )
                elif new_text:
                    new_text = _mirror_text(
                        new_text,
                        insert=(change["work"]["text"], None, "first"),
                    )
                else:
                    new_text = _mirror_text(
                        new_text,
                        insert=(change["work"]["text"], None, "append"),
                    )
        except BranchError:
            raise BranchError(
                f"the staged changes to {path} overlap the "
                "changes that stash already holds; apply the "
                "stash to combine them"
            ) from None
    return new_text


def stash_add(
    repo: Path, paths: list[str], target: str, unstaged: bool = False
) -> dict:
    """Add the selected files' STAGED changes to an existing
    stash entry instead of a new one (Marvin, 2026-11-30: the
    stash form's target dropdown, <new stash> by default). The
    entry is rebuilt with the files merged into its trees --
    a document it already holds is replaced by the newly
    staged version, a bean file it already holds takes the
    staged entry changes merged into its stashed version --
    and the staged layer is then lifted out of the index and
    working tree exactly as a fresh stash lifts it. With
    unstaged=True the working-tree content is added instead
    and the paths are cleaned back to HEAD, exactly as
    stash_selected(unstaged=True) does."""
    if not paths:
        raise BranchError("no files selected")
    if merge_in_progress(repo):
        raise BranchError("a merge is in progress; resolve it first")
    entry = _stash_entry(repo, target)
    if unstaged:
        known = {c["path"] for c in uncommitted_files(repo)}
        for path in paths:
            if path not in known:
                raise BranchError(f"not an unstaged file: {path}")
    else:
        staged = {c["path"] for c in staged_files(repo)}
        for path in paths:
            if path not in staged:
                raise BranchError(f"not a staged file: {path}")
    parents = _commit_parents(repo, target)
    untracked = parents[2] if len(parents) > 2 else None
    if untracked:
        for path in paths:
            if _tree_entry(repo, untracked, path) is not None:
                raise BranchError(
                    f"{path} is an untracked file in that stash; "
                    "apply the stash to change it"
                )
    if unstaged:
        for path in paths:
            if _worktree_entry(repo, path) == _tree_entry(
                repo, "HEAD", path
            ):
                raise BranchError(
                    f"nothing unstaged to stash in {path}; "
                    "its changes are already staged"
                )
        kept = {
            path: _blob_bytes(
                repo,
                (head[1] if (head := _tree_entry(repo, "HEAD", path))
                 else None),
            )
            for path in paths
        }
    else:
        kept = _staged_kept(repo, paths)
    w_updates: dict[str, tuple[str, str] | None] = {}
    i_updates: dict[str, tuple[str, str] | None] = {}
    for path in paths:
        staged_entry = (
            _worktree_entry(repo, path)
            if unstaged
            else _index_entry(repo, path)
        )
        w_old = _tree_entry(repo, target, path)
        i_old = _tree_entry(repo, parents[1], path)
        base_entry = _tree_entry(repo, parents[0], path)
        if path.endswith(".bean") and w_old is not None:
            # A bean file the stash already holds: merge the
            # staged entry changes into the stashed version, so
            # entries edited inside the stash survive. Overlap
            # refuses (see _stash_add_bean_text).
            if unstaged:
                target_file = repo / path
                source = (
                    target_file.read_text(encoding="utf-8")
                    if target_file.is_file()
                    else None
                )
                merged = _stash_add_bean_text(
                    repo, target, path, parents[0],
                    source_text=source,
                )
            else:
                merged = _stash_add_bean_text(
                    repo, target, path, parents[0]
                )
            blob = _hash_object(repo, merged)
            w_updates[path] = (w_old[0], blob)
            if i_old is not None and i_old[1] == w_old[1]:
                i_updates[path] = (i_old[0], blob)
            elif (
                i_old is not None
                and base_entry is not None
                and i_old[1] == base_entry[1]
            ):
                pass  # unstaged-only in the stash: worktree tree only
            elif i_old is None and base_entry is None:
                i_updates[path] = (w_old[0], blob)
            else:
                raise BranchError(
                    f"that stash holds different staged and "
                    f"unstaged versions of {path}; apply the "
                    "stash to add to it"
                )
            continue
        w_updates[path] = staged_entry
        if i_old == w_old:
            i_updates[path] = staged_entry
        elif (
            i_old is not None
            and base_entry is not None
            and i_old[1] == base_entry[1]
        ):
            pass  # unstaged-only in the stash: worktree tree only
        elif i_old is None and base_entry is None:
            i_updates[path] = staged_entry
        else:
            raise BranchError(
                f"that stash holds different staged and unstaged "
                f"versions of {path}; apply the stash to add to it"
            )
    w_tree = _tree_with(repo, f"{target}^{{tree}}", w_updates)
    i_tree = (
        _tree_with(repo, f"{parents[1]}^{{tree}}", i_updates)
        if i_updates
        else None
    )
    new_commit = _replace_stash(
        repo, target, w_tree=w_tree, i_tree=i_tree
    )
    _lift_staged(repo, paths, kept)
    return {"name": entry["name"], "added": list(paths), "hash": new_commit}


def _leave_current(repo: Path) -> str:
    """Stash the branch being left, under its name (Marvin,
    2026-11-30: stashes hold in-progress work; commits are for
    finished work). The stash is restored when the branch is
    next switched to. Nothing is committed and nothing is
    pushed by leaving a branch."""
    if merge_in_progress(repo):
        raise BranchError(
            "a merge is in progress with unresolved conflicts: "
            + ", ".join(conflicted_files(repo))
        )
    current = current_branch(repo)
    _stash_push(repo, current)
    return current


def create_branch(repo: Path) -> dict:
    """Create the next ``b<N>`` branch from main's tip and switch
    to it. Local only: no push, no PR -- that happens when the
    branch is pushed (see push_branch)."""
    fetch(repo)
    name = f"b{next_number(repo)}"
    if name in local_branches(repo):
        raise BranchError(f"local branch {name} already exists")
    _leave_current(repo)
    _git(repo, "checkout", "-b", name, f"origin/{MAIN}")
    return {"branch": name}


def push_branch(repo: Path) -> dict:
    """Push the current branch and open its PR if it has none.
    On main: push main itself, fast-forward only, with no PR.

    The one operation that talks to the remote: everything else
    about a branch is local until Marvin decides it is time to
    push. The push is force-with-lease, so a branch whose history
    was rewritten locally (soft resets, moved commits) updates
    the remote, while a remote that moved unexpectedly still
    refuses. Only committed history is pushed; uncommitted
    changes stay local and are reported. PR bodies are not
    maintained (Marvin, 2026-11-29): Gitea's own commit list
    and file diffs are the review surface.
    """
    if merge_in_progress(repo):
        raise BranchError(
            "a merge is in progress with unresolved conflicts: "
            + ", ".join(conflicted_files(repo))
        )
    branch = current_branch(repo)
    if branch == MAIN:
        # Main pushes directly (Marvin, 2026-11-30): a plain
        # fast-forward push -- no force, no PR. If the remote
        # main has moved, git refuses, and the recovery is
        # manual: stash, pull, resolve, retry.
        fetch(repo)
        _push(repo, branch, force=False)
        return {
            "branch": branch,
            "pr_number": None,
            "pr_url": None,
            "uncommitted": is_dirty(repo),
        }
    fetch(repo)
    _push(repo, branch, force=True)
    pr: dict | None = None
    status, pulls = _api(
        repo, "GET", f"/repos/{REPO_SLUG}/pulls?state=open&limit=100"
    )
    if status == 200 and isinstance(pulls, list):
        for item in pulls:
            if (
                isinstance(item, dict)
                and item.get("head", {}).get("ref") == branch
            ):
                pr = item
                break
    if pr is None:
        pr = _create_pr(repo, branch)
    return {
        "branch": branch,
        "pr_number": pr.get("number"),
        "pr_url": pr.get("html_url"),
        "uncommitted": is_dirty(repo),
    }


def switch_to(repo: Path, name: str) -> dict:
    """Switch the clone to a branch, applying the switch rules."""
    if name not in local_branches(repo):
        fetch(repo)
    if name not in local_branches(repo):
        remote_ref = _git(repo, "rev-parse", f"origin/{name}", check=False)
        if remote_ref.returncode != 0:
            raise BranchError(f"no such branch: {name}")
    if merge_in_progress(repo):
        raise BranchError(
            "a merge is in progress with unresolved conflicts: "
            + ", ".join(conflicted_files(repo))
        )
    fetch(repo)
    current = current_branch(repo)
    if name != current:
        _leave_current(repo)
        _git(repo, "checkout", name)
    if name == MAIN:
        _git(repo, "merge", "--ff-only", f"origin/{MAIN}")
    # Arriving on a branch leaves its history exactly as it is:
    # no merging main in and no collapsing to a single commit.
    # Commits accumulate on the branch (see the entry-level commit
    # further down); review diffs from the merge-base, so a branch
    # that is behind main still shows exactly its own changes.
    # The branch's stashed in-progress work (left by an earlier
    # switch away) is restored on arrival.
    restored = _restore_stash(repo, name) if name != current else False
    return {
        "branch": name,
        "status": "ok",
        "changes": changed_files(repo),
        "restored_stash": restored,
    }


_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".svg", ".heic", ".heif"}
_HEIF_SUFFIXES = {".heic", ".heif"}
_TEXT_SUFFIXES = {
    ".bean", ".md", ".txt", ".py", ".js", ".ts", ".css", ".html",
    ".json", ".csv", ".yaml", ".yml", ".toml", ".xml", ".sh", ".ps1",
    ".ini", ".cfg",
}


def file_kind(path: str) -> str:
    """How the picker page can present a changed file.

    ``pdf`` and ``image`` render inline, ``text`` shows a unified
    diff, and ``other`` can only be downloaded.
    """
    suffix = Path(path).suffix.lower()
    if suffix == ".pdf":
        return "pdf"
    if suffix in _IMAGE_SUFFIXES:
        return "image"
    if suffix in _TEXT_SUFFIXES or not suffix:
        return "text"
    return "other"


def changed_files(repo: Path) -> list[dict]:
    """Files whose working-tree content differs from origin/main.

    Both git calls use -z output: without it git C-quotes any path
    containing spaces or other special characters (wrapping it in
    double quotes), and the quotes would be taken as part of the
    file's name, so the file could not be found or rendered.
    """
    changes: list[dict] = []
    out = _git(repo, "diff", "--name-status", "-z", f"origin/{MAIN}").stdout
    fields = out.split("\0")
    i = 0
    while i < len(fields):
        status = fields[i]
        i += 1
        if not status:
            continue
        if status[0] in ("R", "C"):
            i += 1  # a rename/copy record carries the old path first
        if i >= len(fields):
            break
        path = fields[i]
        i += 1
        changes.append({"status": status, "path": path, "kind": file_kind(path)})
    seen = {c["path"] for c in changes}
    out = _git(
        repo, "status", "--porcelain", "-z", "--untracked-files=all"
    ).stdout
    for record in out.split("\0"):
        if record.startswith("?? "):
            path = record[3:]
            if path not in seen:
                changes.append(
                    {"status": "?", "path": path, "kind": file_kind(path)}
                )
    return sorted(
        (c for c in changes if not _is_stash_log_path(c["path"])),
        key=lambda c: c["path"],
    )


def repo_files(repo: Path) -> list[str]:
    """Every document file in the working tree, under f/
    (filed documents) and t/ (the receipt drop), sorted. The
    rename form's file picker lists these, so name parts can
    be copied from an existing file."""
    found: list[str] = []
    for top in ("f", "t"):
        base = repo / top
        if not base.is_dir():
            continue
        for item in base.rglob("*"):
            if item.is_file() and not item.name.startswith("."):
                rel = item.relative_to(repo).as_posix()
                if not _is_stash_log_path(rel):
                    found.append(rel)
    return sorted(found)


def all_repo_files(repo: Path) -> list[str]:
    """Every file in the repository, sorted: tracked files
    plus untracked ones, anywhere in the tree (not just the
    f/ and t/ documents repo_files lists). The Files
    section's search runs over this list (Marvin,
    2026-12-12: "search for any file by name"), and it is
    the reusable file list for the file manager growing
    around it. Stash logs stay hidden, as everywhere."""
    found = {
        p
        for p in _git(repo, "ls-files", "-z").stdout.split("\0")
        if p and (repo / p).is_file()
    }
    out = _git(
        repo, "status", "--porcelain", "-z", "--untracked-files=all"
    ).stdout
    for record in out.split("\0"):
        if record.startswith("?? "):
            found.add(record[3:])
    return sorted(p for p in found if not _is_stash_log_path(p))


def repo_file_bytes(repo: Path, path: str) -> bytes | None:
    """Bytes of any file Shelfie lists, for open/download.

    Only a path ``all_repo_files`` lists may be served --
    tracked files plus untracked ones, never ignored files,
    stash logs, or anything under .git -- and the working
    tree's bytes win, so a modified or untracked file opens
    as it currently is, not as HEAD left it. Returns None
    when the path is not listed or no longer exists.
    """
    path = _normalize_rel_path(path)
    if path == ".git" or path.startswith(".git/"):
        raise BranchError(f"not a repository file: {path}")
    if path not in set(all_repo_files(repo)):
        return None
    resolved = (repo / path).resolve()
    if not resolved.is_relative_to(repo.resolve()):
        raise BranchError(f"path escapes the repository: {path}")
    if not resolved.is_file():
        return None
    return resolved.read_bytes()


def _name_status(out: str) -> list[dict]:
    """Parse `git diff --name-status -z` output into change
    records. In -z mode a rename/copy record carries its old
    path as a separate field before the new one."""
    fields = out.split("\0")
    files: list[dict] = []
    i = 0
    while i < len(fields):
        status = fields[i]
        i += 1
        if not status:
            continue
        if status[0] in ("R", "C"):
            i += 1  # skip the rename/copy record's old path
        if i >= len(fields):
            break
        path = fields[i]
        i += 1
        files.append(
            {"status": status[0], "path": path, "kind": file_kind(path)}
        )
    return files


def staged_files(repo: Path) -> list[dict]:
    """Files with changes staged in the index, relative to HEAD.
    The picker's staged section shows these; committing takes
    exactly this set."""
    out = _git(repo, "diff", "--cached", "--name-status", "-z", "HEAD").stdout
    return sorted(_name_status(out), key=lambda c: c["path"])


def uncommitted_files(repo: Path) -> list[dict]:
    """Files with changes that are not staged yet: worktree
    changes relative to the index, plus untracked files. (A file
    staged and then changed again appears in both this list and
    staged_files.) Uses -z output for the same reason
    changed_files does."""
    out = _git(repo, "diff", "--name-status", "-z").stdout
    files = _name_status(out)
    seen = {c["path"] for c in files}
    out = _git(
        repo, "status", "--porcelain", "-z", "--untracked-files=all"
    ).stdout
    for record in out.split("\0"):
        if record.startswith("?? "):
            path = record[3:]
            if path not in seen:
                files.append(
                    {"status": "?", "path": path, "kind": file_kind(path)}
                )
    return sorted(
        (f for f in files if not _is_stash_log_path(f["path"])),
        key=lambda c: c["path"],
    )


def changed_file_bytes(repo: Path, path: str) -> bytes | None:
    """Bytes of one changed file, for inline rendering or download.

    Only files in the changed set may be served. The working tree's
    bytes win; a deleted file has none, so its origin/main version
    is served instead. Returns None when neither exists.
    """
    resolved = (repo / path).resolve()
    if not resolved.is_relative_to(repo.resolve()):
        raise BranchError(f"path escapes the repository: {path}")
    if path not in {c["path"] for c in changed_files(repo)}:
        return None
    if resolved.is_file():
        return resolved.read_bytes()
    res = subprocess.run(
        ["git", "-C", str(repo), "show", f"origin/{MAIN}:{path}"],
        capture_output=True,
    )
    if res.returncode != 0:
        return None
    return res.stdout


_SERVE_MIMETYPES = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".svg": "image/svg+xml",
    ".txt": "text/plain",
    ".md": "text/plain",
}


def file_serve_parts(
    path: str, data: bytes, download: bool
) -> tuple[bytes, str, str | None]:
    """Bytes, mimetype, and download filename for serving a file.

    Shared by Nest's and Shelfie's ``file`` endpoints so the
    two can never drift. Magic bytes win over the extension:
    a PDF named .png previews as a PDF (seen 2026-12-12).
    HEIC/HEIF serves as a converted JPEG copy -- browsers
    (Safari on Apple hardware aside) cannot show HEIC -- and
    a download of the converted bytes is named .jpg, since
    that is what the bytes are. If the conversion ever
    fails, the raw bytes serve as image/heic. The filename
    is None unless ``download``: the URL carries the path in
    its query string, so without a name the browser would
    save the download as "file".
    """
    suffix = Path(path).suffix.lower()
    mimetype = sniff_mimetype(data) or _SERVE_MIMETYPES.get(
        suffix, "application/octet-stream"
    )
    if suffix in _HEIF_SUFFIXES:
        try:
            data = heif_to_jpeg(data)
            mimetype = "image/jpeg"
        except Exception:
            mimetype = "image/heic"
    name = None
    if download:
        name = Path(path).name
        if suffix in _HEIF_SUFFIXES and mimetype == "image/jpeg":
            name = str(Path(name).with_suffix(".jpg"))
    return data, mimetype, name


def heif_to_jpeg(data: bytes) -> bytes:
    """Convert HEIC/HEIF image bytes to JPEG bytes.

    Most browsers cannot display HEIC (Safari on Apple hardware
    aside), so the picker serves a converted copy; the file on
    disk is never touched. EXIF orientation is baked in so phone
    photos are not sideways. Needs pillow + pillow-heif in the
    fava venv.
    """
    import io

    from PIL import Image, ImageOps
    from pillow_heif import register_heif_opener

    register_heif_opener()
    with Image.open(io.BytesIO(data)) as im:
        im = ImageOps.exif_transpose(im)
        out = io.BytesIO()
        im.convert("RGB").save(out, "JPEG", quality=85)
        return out.getvalue()


def file_diff(repo: Path, path: str, staged: bool = False) -> str:
    """Unified diff of one file's changes. With staged=True, the
    staged changes (index against HEAD); otherwise the unstaged
    changes (worktree against the index, or the whole file for an
    untracked one)."""
    resolved = (repo / path).resolve()
    if not resolved.is_relative_to(repo.resolve()):
        raise BranchError(f"path escapes the repository: {path}")
    if staged:
        diff = _git(repo, "diff", "--cached", "HEAD", "--", path).stdout
    else:
        tracked = _git(repo, "ls-files", "--", path).stdout.strip()
        if tracked:
            diff = _git(repo, "diff", "--", path).stdout
        else:
            res = subprocess.run(
                ["git", "-C", str(repo), "diff", "--no-index", "--", "/dev/null", path],
                capture_output=True,
                text=True,
                errors="replace",
            )
            if res.returncode not in (0, 1):
                raise BranchError(f"git diff failed: {res.stderr.strip()}")
            diff = res.stdout
    if path.endswith(".bean"):
        diff = _annotate_diff(repo, path, diff, staged)
    return diff


def staged_file_bytes(repo: Path, path: str) -> bytes | None:
    """Bytes of one staged file as staged (its index version),
    for inline rendering or download. A file staged as deleted
    has no index version, so its HEAD version is served instead.
    Returns None when neither exists."""
    resolved = (repo / path).resolve()
    if not resolved.is_relative_to(repo.resolve()):
        raise BranchError(f"path escapes the repository: {path}")
    if path not in {c["path"] for c in staged_files(repo)}:
        return None
    for ref in (f":{path}", f"HEAD:{path}"):
        res = subprocess.run(
            ["git", "-C", str(repo), "show", ref],
            capture_output=True,
        )
        if res.returncode == 0:
            return res.stdout
    return None


# --------------------------------------------------------- staging


def stage_files(repo: Path, paths: list[str]) -> dict:
    """Stage files (git add -A: modifications, additions and
    deletions alike). A bean file stages whole -- stage_entry is
    the per-entry version."""
    if merge_in_progress(repo):
        raise BranchError("a merge is in progress; resolve it first")
    if not paths:
        raise BranchError("no files given")
    known = (
        {c["path"] for c in uncommitted_files(repo)}
        | {c["path"] for c in staged_files(repo)}
        | {c["path"] for c in changed_files(repo)}
    )
    for path in paths:
        if path not in known:
            raise BranchError(f"not a changed file: {path}")
    _git(repo, "add", "-A", "--", *paths)
    return {"staged": list(paths)}


def unstage_files(repo: Path, paths: list[str]) -> dict:
    """Unstage files (their index entries go back to HEAD; the
    working tree is not touched)."""
    if merge_in_progress(repo):
        raise BranchError("a merge is in progress; resolve it first")
    if not paths:
        raise BranchError("no files given")
    staged = {c["path"] for c in staged_files(repo)}
    for path in paths:
        if path not in staged:
            raise BranchError(f"not staged: {path}")
    _git(repo, "reset", "-q", "HEAD", "--", *paths)
    return {"unstaged": list(paths)}


def commit_staged(repo: Path, message: str = "") -> dict:
    """Commit everything currently staged, as one commit on the
    current branch -- main included (Marvin, 2026-11-30:
    committing directly to main is the normal path; branches
    are for work he wants reviewed first). The message
    defaults to the branch name, the picker's convention for
    its own commits."""
    if merge_in_progress(repo):
        raise BranchError("a merge is in progress; resolve it first")
    branch = current_branch(repo)
    staged = staged_files(repo)
    if not staged:
        raise BranchError("nothing is staged")
    if not message:
        message = branch
    _git(repo, "commit", "-q", "-m", message)
    return {
        "branch": branch,
        "commit": _ref(repo, "HEAD"),
        "message": message,
        "files": len(staged),
    }


def commit_all(repo: Path, message: str = "") -> dict:
    """Commit every tracked change at once, staged and unstaged
    together (git commit -a), as one commit on the current
    branch -- the commit-all button in the unstaged section
    (Marvin, 2026-12-12: some git clients commit everything
    directly when nothing is staged, instead of staging
    first). Untracked files are never included, exactly like
    commit -a. The message defaults to the branch name, the
    picker's convention (see commit_staged). Never pushes."""
    if merge_in_progress(repo):
        raise BranchError("a merge is in progress; resolve it first")
    branch = current_branch(repo)
    tracked = [
        f for f in uncommitted_files(repo) if f["status"] != "?"
    ]
    staged = staged_files(repo)
    if not tracked and not staged:
        raise BranchError(
            "nothing tracked to commit "
            "(untracked files are not included)"
        )
    paths = sorted(
        {f["path"] for f in tracked} | {f["path"] for f in staged}
    )
    if not message:
        message = branch
    _git(repo, "commit", "-q", "-a", "-m", message)
    return {
        "branch": branch,
        "commit": _ref(repo, "HEAD"),
        "message": message,
        "files": len(paths),
        "paths": paths,
    }



def _has_no_changes(repo: Path, name: str) -> bool:
    """True when the branch's tree is identical to origin/main's."""
    res = _git(repo, "diff", "--quiet", f"origin/{MAIN}..{name}", check=False)
    return res.returncode == 0


def _is_deletable(repo: Path, name: str, current: str, ahead: int) -> bool:
    """True when deleting the branch cannot lose anything.

    That is: it is not main, not the checked-out branch, and either
    every commit on it is already in main (ahead == 0, so it is an
    ancestor of main -- e.g. a merged PR branch) or its tree is
    identical to main's (e.g. an empty branch at main's tip).
    """
    if name == MAIN or name == current:
        return False
    if _stash_entry_for(repo, name) is not None:
        return False
    return ahead == 0 or _has_no_changes(repo, name)


def branch_info(repo: Path) -> list[dict]:
    """All local branches with their state, for the picker page."""
    fetch_needed = False  # listing stays local; callers fetch as needed
    del fetch_needed
    current = current_branch(repo)
    worktrees = branch_worktrees(repo)
    infos = []
    for name in local_branches(repo):
        ahead = int(
            _git(repo, "rev-list", "--count", f"origin/{MAIN}..{name}").stdout.strip()
        )
        infos.append(
            {
                "name": name,
                "current": name == current,
                "worktree": worktrees.get(name),
                "commits_ahead": ahead,
                "deletable": _is_deletable(repo, name, current, ahead),
            }
        )
    return infos


# ---------------------------------------------------- file operations

CREATE_SENTINEL = "__create_new_branch__"


def _validate_file_op(repo: Path, path: str) -> dict:
    """Guards shared by the per-file operations.

    The file must be a non-.bean file in the current changed set
    (.bean files are edited through fava's editor, never shuffled
    between branches), it must still exist on this branch, and no
    merge may be in progress.
    """
    if path.endswith(".bean"):
        raise BranchError("file operations do not apply to .bean files")
    resolved = (repo / path).resolve()
    if not resolved.is_relative_to(repo.resolve()):
        raise BranchError(f"path escapes the repository: {path}")
    if merge_in_progress(repo):
        raise BranchError("a merge is in progress; resolve it first")
    change = {c["path"]: c for c in changed_files(repo)}.get(path)
    if change is None:
        raise BranchError(f"not a changed file: {path}")
    if change["status"] == "D":
        raise BranchError(f"file is deleted on this branch: {path}")
    return change


def _in_main(repo: Path, path: str) -> bool:
    res = _git(repo, "cat-file", "-e", f"origin/{MAIN}:{path}", check=False)
    return res.returncode == 0


def _is_tracked(repo: Path, path: str) -> bool:
    return bool(_git(repo, "ls-files", "--", path).stdout.strip())


def _drop_from_branch(repo: Path, path: str) -> None:
    """Remove a changed file's change from the current branch.

    A file main does not have is removed outright; a file main has
    (so this branch's change is a modification) is restored to
    main's version, in the index and the working tree alike.
    """
    if _in_main(repo, path):
        _git(repo, "checkout", f"origin/{MAIN}", "--", path)
    elif _is_tracked(repo, path):
        _git(repo, "rm", "-f", "--", path)
    else:
        (repo / path).unlink(missing_ok=True)


def delete_file(repo: Path, path: str) -> dict:
    """Delete a changed file from the current branch altogether.

    A file main does not have disappears entirely; deleting a file
    main has stages its deletion, so the branch then differs from
    main by the file's absence.
    """
    _validate_file_op(repo, path)
    if _is_tracked(repo, path):
        _git(repo, "rm", "-f", "--", path)
    else:
        (repo / path).unlink(missing_ok=True)
    return {"path": path, "deleted": True}


def _normalize_rel_path(path: str) -> str:
    """A repo-relative path with redundant separators and
    ``.``/``..`` segments collapsed, or a BranchError when the
    path is empty, absolute, multi-line, or escapes the repo."""
    path = path.strip()
    if "\n" in path or "\r" in path:
        raise BranchError("the path must be a single line")
    if not path:
        raise BranchError("no path given")
    if path.startswith("/") or path.startswith("\\"):
        raise BranchError(f"path escapes the repository: {path}")
    parts: list[str] = []
    for part in path.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                raise BranchError(f"path escapes the repository: {path}")
            parts.pop()
        else:
            parts.append(part)
    if not parts:
        raise BranchError("no path given")
    return "/".join(parts)


_DOC_META_RE = re.compile(
    r'^(\s+)(doc-\d+|document(?:-s\d*)?):\s*"([^"]*)"(.*)$'
)


def _doc_reference_rewrites(
    repo: Path, old: str, new: str
) -> tuple[list[dict], list[str]]:
    """Bean-file doc references to ``old``, and how each is
    rewritten to point at ``new``.

    Scans b/*.bean (the generated *All.bean views are skipped;
    they rebuild from the year files). A reference is rewritten
    only when its form resolves to ``old`` unambiguously:

    * the full repo path (``f/mb/Payee/file.pdf``),
    * the leading-slash form rooted at f/ (``/mb/Payee/file.pdf``),
    * the f/-relative form (``mb/Payee/file.pdf``),
    * a bare filename on a transaction whose payee folder is
      the file's folder (``f/<book>/<payee>/<filename>``, the
      bare doc-n resolution).

    The rewritten value keeps the same form; a bare reference
    whose file leaves the payee folder becomes the
    leading-slash form. Anything that merely looks like it
    might point at the file (same filename, unresolvable form)
    is returned as a warning and left untouched.

    Returns (rewrites, warnings); each rewrite is
    {bean, entry, old_value, new_value, text} where text is
    the bean file's full new content, applied by the caller
    only after the rename itself succeeds.
    """
    rewrites: list[dict] = []
    warnings: list[str] = []
    bean_dir = repo / "b"
    if not bean_dir.is_dir():
        return rewrites, warnings
    old_name = old.rsplit("/", 1)[-1]
    for bean_file in sorted(bean_dir.glob("*.bean")):
        if bean_file.name.endswith("All.bean"):
            continue
        bean_rel = bean_file.relative_to(repo).as_posix()
        text = bean_file.read_text(encoding="utf-8", errors="replace")
        if old_name not in text:
            continue
        book = bean_file.name[:2]
        lines = text.split("\n")
        changed = False
        for block in _split_blocks(text):
            summary = _block_summary(block["text"])["summary"]
            payee = _block_summary(block["text"])["payee"]
            for i in range(block["start"], block["end"]):
                m = _DOC_META_RE.match(lines[i])
                if not m:
                    continue
                indent, key, value, tail = m.groups()
                new_value: str | None = None
                possible = False
                if value == old:
                    new_value = new
                elif value.startswith("/") and "f" + value == old:
                    if new.startswith("f/"):
                        new_value = "/" + new[2:]
                    else:
                        possible = True
                elif old.startswith("f/") and value == old[2:]:
                    if new.startswith("f/"):
                        new_value = new[2:]
                    else:
                        possible = True
                elif "/" not in value and value == old_name:
                    if payee and f"f/{book}/{payee}/{value}" == old:
                        if new.rsplit("/", 1)[0] == f"f/{book}/{payee}":
                            new_value = new.rsplit("/", 1)[-1]
                        elif new.startswith("f/"):
                            new_value = "/" + new[2:]
                        else:
                            possible = True
                    elif payee and (
                        repo / f"f/{book}/{payee}/{value}"
                    ).is_file():
                        # The bare name resolves to the payee
                        # folder's own file, a different one.
                        pass
                    else:
                        possible = True
                elif value.rsplit("/", 1)[-1] == old_name and (
                    old.endswith("/" + value)
                ):
                    possible = True
                if new_value is not None:
                    lines[i] = f'{indent}{key}: "{new_value}"{tail}'
                    changed = True
                    rewrites.append(
                        {
                            "bean": bean_rel,
                            "entry": summary,
                            "old_value": value,
                            "new_value": new_value,
                            "staged": False,
                        }
                    )
                elif possible:
                    warnings.append(
                        f"{bean_rel} ({summary}): {key} \"{value}\" "
                        "may reference the renamed file but does "
                        "not resolve to it unambiguously; left "
                        "unchanged"
                    )
        if changed:
            new_text = "\n".join(lines)
            for rewrite in rewrites:
                if rewrite["bean"] == bean_rel:
                    rewrite["text"] = new_text
    return rewrites, warnings


def rename_file(repo: Path, path: str, new_path: str) -> dict:
    """Rename a file (name and/or directory) in the working tree.

    The file may be a changed file (the change cards' rename)
    or any tracked file, clean or not (the Files section's
    rename -- Marvin, 2026-12-12: a clean tracked document
    could not be renamed from the page at all). A tracked
    file renames with git mv, so the rename lands staged, the
    existing convention; an untracked changed file renames in
    place. Nothing is committed.

    Doc references in b/*.bean that resolve to the old path
    are rewritten to the new one (see
    _doc_reference_rewrites); a bean file with no unstaged
    changes of its own is staged with its rewrite, so the
    rename and its references commit together, while one
    Marvin already has unstaged edits in is left unstaged
    and reported. Ambiguous possible references are reported
    as warnings, never guessed at.
    """
    path = _normalize_rel_path(path)
    new_path = _normalize_rel_path(new_path)
    if path.endswith(".bean") or new_path.endswith(".bean"):
        raise BranchError("file operations do not apply to .bean files")
    if new_path == path:
        raise BranchError("the new path is the same as the current one")
    if merge_in_progress(repo):
        raise BranchError("a merge is in progress; resolve it first")
    source = repo / path
    if not source.is_file():
        raise BranchError(f"no such file: {path}")
    tracked = _is_tracked(repo, path)
    if not tracked:
        change = {c["path"]: c for c in changed_files(repo)}.get(path)
        if change is None:
            raise BranchError(f"not a tracked or changed file: {path}")
        if change["status"] == "D":
            raise BranchError(f"file is deleted on this branch: {path}")
    resolved = (repo / new_path).resolve()
    if not resolved.is_relative_to(repo.resolve()):
        raise BranchError(f"path escapes the repository: {new_path}")
    if resolved.exists() or _is_tracked(repo, new_path):
        raise BranchError(f"a file already exists at {new_path}")
    rewrites, warnings = _doc_reference_rewrites(repo, path, new_path)
    # Which bean files may be staged with their rewrite: only
    # tracked ones with no unstaged changes of their own, so
    # staging never sweeps up edits Marvin has not staged.
    stageable: dict[str, bool] = {}
    for rewrite in rewrites:
        bean = rewrite["bean"]
        if bean not in stageable:
            clean = (
                _git(repo, "diff", "--quiet", "--", bean, check=False)
                .returncode
                == 0
            )
            stageable[bean] = clean and _is_tracked(repo, bean)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    if tracked:
        _git(repo, "mv", "--", path, new_path)
    else:
        source.rename(resolved)
    written: set[str] = set()
    for rewrite in rewrites:
        bean = rewrite["bean"]
        if bean not in written:
            (repo / bean).write_text(rewrite["text"], encoding="utf-8")
            written.add(bean)
            if stageable.get(bean):
                _git(repo, "add", "--", bean)
        rewrite["staged"] = bool(stageable.get(bean))
        del rewrite["text"]
    for bean in sorted(written):
        if not stageable.get(bean):
            warnings.append(
                f"{bean} already had unstaged changes, so its "
                "updated reference was left unstaged"
            )
    return {
        "path": path,
        "new_path": new_path,
        "references": rewrites,
        "warnings": warnings,
    }


def _plumbing(repo: Path, *args: str, env: dict | None = None) -> str:
    res = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        errors="replace",
        env=env,
    )
    if res.returncode != 0:
        raise BranchError(
            f"git {' '.join(args)} failed: {res.stderr.strip() or res.stdout.strip()}"
        )
    return res.stdout.strip()


def _commit_file_onto(
    repo: Path, base_ref: str, branch: str | None, path: str, blob: str
) -> str:
    """Commit one file on top of ``base_ref`` and return the commit.

    Uses a temporary index, so the working tree and the checked-out
    branch are untouched. When ``branch`` is given, its ref is moved
    to the new commit. The commit's tree is base_ref's tree with the
    file added or replaced; the commit message is the branch name,
    matching the picker's commit convention.
    """
    import os

    index = _git_dir(repo) / "bp-move-index"
    env = dict(os.environ, GIT_INDEX_FILE=str(index))
    try:
        _plumbing(repo, "read-tree", base_ref, env=env)
        _plumbing(
            repo,
            "update-index",
            "--add",
            "--cacheinfo",
            f"100644,{blob},{path}",
            env=env,
        )
        tree = _plumbing(repo, "write-tree", env=env)
    finally:
        index.unlink(missing_ok=True)
    commit = _plumbing(
        repo, "commit-tree", tree, "-p", base_ref, "-m", branch or path
    )
    if branch is not None:
        _git(repo, "update-ref", f"refs/heads/{branch}", commit)
    return commit


def move_file(repo: Path, path: str, target: str) -> dict:
    """Move a changed file to another branch.

    The file's current content is committed onto the target branch
    (replacing any file there at the same path), without checking
    the target out; then the file's change is dropped from the
    current branch. Everything is local -- no branch is pushed.
    The target may be ``CREATE_SENTINEL``: a new ``b<N>`` branch is
    created from main's tip holding just this file -- the picker
    stays on the current branch.
    """
    _validate_file_op(repo, path)
    blob = _git(repo, "hash-object", "-w", "--", path).stdout.strip()
    created = False
    if target == CREATE_SENTINEL:
        fetch(repo)
        target = f"b{next_number(repo)}"
        if target in local_branches(repo):
            raise BranchError(f"local branch {target} already exists")
        _commit_file_onto(repo, f"origin/{MAIN}", target, path, blob)
        created = True
    else:
        if target == MAIN:
            raise BranchError("files cannot be moved to main")
        if target == current_branch(repo):
            raise BranchError(f"{path} is already on {target}")
        if target not in local_branches(repo):
            raise BranchError(f"no such branch: {target}")
        old_tip = _ref(repo, target)
        base_tree = _ref(repo, f"{target}^{{tree}}")
        commit = _commit_file_onto(repo, target, target, path, blob)
        if _ref(repo, f"{commit}^{{tree}}") == base_tree:
            # The branch already holds this exact content; drop the
            # redundant commit again.
            _git(repo, "update-ref", f"refs/heads/{target}", old_tip)
    _drop_from_branch(repo, path)
    return {
        "path": path,
        "target": target,
        "created": created,
        "pr_number": None,
    }


def delete_branch(repo: Path, name: str) -> dict:
    """Delete a branch that carries no changes, locally and remotely.

    Only a branch that holds nothing main lacks may be deleted this
    way (fully merged into main, or with a tree identical to main's);
    main itself and the checked-out branch are never deletable. If
    the branch also exists on the push remote it is deleted there
    too, and its BranchReview state files go with it.
    """
    if name == MAIN:
        raise BranchError("the main branch cannot be deleted")
    if name not in local_branches(repo):
        raise BranchError(f"no such local branch: {name}")
    current = current_branch(repo)
    if name == current:
        raise BranchError("cannot delete the checked-out branch")
    ahead = int(
        _git(repo, "rev-list", "--count", f"origin/{MAIN}..{name}").stdout.strip()
    )
    if not _is_deletable(repo, name, current, ahead):
        raise BranchError(f"branch {name} still has changes")
    _git(repo, "branch", "-D", name)
    remote = push_remote(repo)
    deleted_remote = False
    if _git(repo, "ls-remote", "--heads", remote, name).stdout.strip():
        _git(repo, "push", remote, "--delete", name)
        deleted_remote = True
    state_dir = Path.home() / ".branch-review"
    for suffix in (".json", ".annotations.json", ".submitted.json"):
        (state_dir / f"{name}{suffix}").unlink(missing_ok=True)
    return {"branch": name, "deleted_remote": deleted_remote}


def current_deletable(repo: Path) -> bool:
    """True when the checked-out branch could be deleted as
    empty: it is not main, it has no commits main lacks, its
    tree is identical to main's, and the working tree is clean
    (nothing staged, unstaged or untracked -- leaving the
    branch would otherwise carry or commit those changes
    onto it, and it would no longer be empty)."""
    current = current_branch(repo)
    if current == MAIN:
        return False
    ahead = int(
        _git(
            repo, "rev-list", "--count", f"origin/{MAIN}..{current}"
        ).stdout.strip()
    )
    if ahead != 0 or not _has_no_changes(repo, current):
        return False
    return not _git(repo, "status", "--porcelain").stdout.strip()


def delete_current_branch(repo: Path) -> dict:
    """Delete the checked-out branch when it is empty (see
    current_deletable): step onto main first, then delete the
    branch locally and remotely like any other empty branch."""
    if merge_in_progress(repo):
        raise BranchError("a merge is in progress; resolve it first")
    name = current_branch(repo)
    if not current_deletable(repo):
        raise BranchError(
            f"branch {name} has commits or changes; "
            "only an empty branch can be deleted"
        )
    _git(repo, "checkout", MAIN)
    result = delete_branch(repo, name)
    return {"switched_to": MAIN, **result}


# ---------------------------------------------------------------- cli


BOOK_PREFIXES = ("mb", "mg", "gg", "mh", "jp", "sb", "ec")


def payee_folders(repo: Path) -> dict[str, list[str]]:
    """Existing payee folder names per book, for rename suggestions."""
    books: dict[str, list[str]] = {}
    fdir = repo / "f"
    if fdir.is_dir():
        for book_dir in sorted(fdir.iterdir()):
            if book_dir.is_dir():
                books[book_dir.name] = sorted(
                    p.name for p in book_dir.iterdir() if p.is_dir()
                )
    return books


def payee_narratives(repo: Path) -> dict[str, dict[str, list[str]]]:
    """Existing narratives per book and payee folder, parsed from
    the file names under f/<book>/<payee>/ -- the suggestion list
    for the rename forms' narrative combobox. A numbered duplicate
    (…Dinner2) is dropped when its base narrative is also present.
    """
    books: dict[str, dict[str, list[str]]] = {}
    fdir = repo / "f"
    if not fdir.is_dir():
        return books
    for book_dir in sorted(fdir.iterdir()):
        if not book_dir.is_dir():
            continue
        for payee_dir in sorted(book_dir.iterdir()):
            if not payee_dir.is_dir():
                continue
            found: set[str] = set()
            for entry in payee_dir.iterdir():
                if entry.is_file():
                    narrative = _parse_stem(entry.stem)["narrative"]
                    if narrative:
                        found.add(narrative)
            for narrative in list(found):
                base = narrative.rstrip("0123456789")
                if base and base != narrative and base in found:
                    found.discard(narrative)
            if found:
                books.setdefault(book_dir.name, {})[payee_dir.name] = sorted(
                    found
                )
    return books


def book_names(repo: Path) -> list[str]:
    """All entity prefixes the rename tool offers."""
    return sorted(set(BOOK_PREFIXES) | set(payee_folders(repo)))


def bulk_delete_files(repo: Path, paths: list[str]) -> dict:
    """Delete several changed files; per-file errors are collected."""
    done: list[str] = []
    errors: list[dict] = []
    for path in paths:
        try:
            delete_file(repo, path)
            done.append(path)
        except BranchError as err:
            errors.append({"path": path, "error": str(err)})
    return {"done": done, "errors": errors}


def bulk_move_files(repo: Path, paths: list[str], target: str) -> dict:
    """Move several changed files to one target branch.

    With the create sentinel, the first file's move creates the
    branch and the rest follow it onto that same branch.
    """
    done: list[str] = []
    errors: list[dict] = []
    for path in paths:
        try:
            result = move_file(repo, path, target)
            target = str(result["target"])
            done.append(path)
        except BranchError as err:
            errors.append({"path": path, "error": str(err)})
    return {"done": done, "errors": errors, "target": target}


_STEM_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})_\$([0-9]+(?:\.[0-9]{2})?)_(.+)$")
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def normalize_ext(ext: str) -> str:
    """Canonical extension: lower case, and .jpg preferred over .jpeg."""
    ext = ext.lower()
    return ".jpg" if ext == ".jpeg" else ext


def _squash(text: str) -> str:
    """A payee or narrative resolves with all whitespace removed:
    "Beals Home Solutions" -> "BealsHomeSolutions"."""
    return "".join(text.split())


def _spaced_narrative(narrative: str) -> str:
    """The entry form of a narrative: its words separated by
    spaces. The filename form is spaceless CamelCase, so a
    spaceless narrative is split on its case boundaries (a
    lowercase or digit followed by an uppercase, and the end of
    an uppercase run); underscores and existing spaces also
    separate words. "BypassWellPumpWifiSwitch" -> "Bypass Well
    Pump Wifi Switch"."""
    words: list[str] = []
    for token in re.split(r"[_\s]+", narrative):
        if not token:
            continue
        spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", token)
        spaced = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", " ", spaced)
        words.extend(spaced.split())
    return " ".join(words)


def _parse_stem(stem: str) -> dict:
    """Best-effort parts of a file stem: the naming convention
    first, then a bare embedded date (scans carry one)."""
    parts = {"date": "", "amount": "", "payee": "", "narrative": ""}
    match = _STEM_RE.match(stem)
    if match:
        parts["date"] = match.group(1)
        parts["amount"] = match.group(2)
        rest = match.group(3).split("_")
        parts["payee"] = rest[0]
        parts["narrative"] = "_".join(rest[1:])
        return parts
    found = _DATE_RE.search(stem)
    if found:
        parts["date"] = found.group(0)
    return parts


def _metadata_date(repo: Path, path: str) -> str:
    """The date a document carries in its own metadata: the EXIF
    date for a photo, the CreationDate for a PDF. "" when the file
    has neither. Only used when the file's name carries no date."""
    full = repo / path
    suffix = Path(path).suffix.lower()
    try:
        if suffix in _IMAGE_SUFFIXES:
            from PIL import Image

            if suffix in _HEIF_SUFFIXES:
                from pillow_heif import register_heif_opener

                register_heif_opener()
            with Image.open(full) as im:
                exif = im.getexif()
                for tag in (36867, 306):  # DateTimeOriginal, DateTime
                    value = exif.get(tag)
                    if value:
                        match = re.match(r"(\d{4}):(\d{2}):(\d{2})", str(value))
                        if match:
                            return "-".join(match.groups())
        elif suffix == ".pdf":
            match = re.search(
                rb"CreationDate\s*\(D:(\d{4})(\d{2})(\d{2})",
                full.read_bytes()[:262144],
            )
            if match:
                return "-".join(g.decode() for g in match.groups())
    except Exception:
        return ""
    return ""


def _numbered_target(repo: Path, target: str, claimed: set[str]) -> str:
    """``target``, or with 2, 3, ... appended directly to the stem
    (no underscore) when the plain name is already taken -- on
    disk, tracked, or claimed by an earlier file in the same batch."""

    def taken(candidate: str) -> bool:
        return (
            candidate in claimed
            or (repo / candidate).exists()
            or _is_tracked(repo, candidate)
        )

    if not taken(target):
        return target
    path = Path(target)
    number = 2
    while True:
        candidate = str(path.with_name(f"{path.stem}{number}{path.suffix}"))
        if not taken(candidate):
            return candidate
        number += 1


def _amount_text(value: str) -> str:
    """An amount as it appears in a composed filename: two
    decimals when the value is a plain number ("300" becomes
    "300.00"), the value unchanged when it is not."""
    from decimal import Decimal
    from decimal import InvalidOperation

    try:
        number = Decimal(value)
    except (InvalidOperation, ValueError):
        return value
    if not number.is_finite():
        return value
    return f"{number:.2f}"


def bulk_rename(
    repo: Path,
    paths: list[str],
    book: str,
    payee: str = "",
    amount: str = "",
    narrative: str = "",
    date: str = "",
) -> dict:
    """Rename several changed files at once, by parts.

    The entity (book) always applies. Date, payee, amount and
    narrative apply only when given; a blank part keeps each
    file's own value, parsed from its current name -- the payee
    is presumed to be the folder the file sits in when its name
    carries none, and may stay blank entirely (the file then
    lands directly under f/<book>/ with a payee-less name); the
    narrative is optional. Entered (or parsed, or
    folder-presumed) payee and narrative resolve with all
    whitespace removed. An amount is written with two decimals
    (an entered integer gains ".00"); when neither an entered
    nor a parsed amount exists, the amount is 0.00. A file whose
    name follows the convention is recomposed as
    f/<book>/<payee>/<date>_$<amount>_<payee>_<narrative><ext>;
    a file whose name does not parse falls back to a folder move
    (when a payee is given), keeping its name -- unless a date,
    amount or narrative was given, in which case the name is built
    from the entered parts plus the file's own date (from its
    name, or from its metadata: photo EXIF, PDF CreationDate), and
    a file whose date still cannot be determined is left
    untouched and reported. Extensions are
    normalized (lower case, .jpg over .jpeg), and a target that is
    already taken gets 2, 3, ... appended directly to its stem.
    """
    book = book.strip()
    payee = _squash(payee)
    amount = amount.strip()
    narrative = _squash(narrative)
    date = date.strip()
    if amount:
        from decimal import Decimal
        from decimal import InvalidOperation

        try:
            entered = Decimal(amount)
        except (InvalidOperation, ValueError):
            raise BranchError(f"invalid amount: {amount!r}") from None
        if not entered.is_finite():
            raise BranchError(f"invalid amount: {amount!r}")
        amount = f"{entered:.2f}"
    if book not in book_names(repo):
        raise BranchError(f"unknown book: {book}")
    if date and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        raise BranchError(f"invalid date: {date!r} (want YYYY-MM-DD)")
    if payee and ("/" in payee or payee in (".", "..")):
        raise BranchError(f"invalid payee folder: {payee!r}")
    if "/" in narrative:
        raise BranchError("the narrative cannot contain a slash")
    done: list[str] = []
    errors: list[dict] = []
    claimed: set[str] = set()
    for path in paths:
        try:
            source = Path(path)
            ext = normalize_ext(source.suffix)
            stem = source.name[: len(source.name) - len(source.suffix)]
            parts = _parse_stem(stem)
            parts["payee"] = _squash(parts["payee"])
            parts["narrative"] = _squash(parts["narrative"])
            # The payee is presumed to be the folder the file sits
            # in (f/<book>/<payee>/...) when no payee was entered
            # and its name does not carry one.
            segments = source.parts
            folder_payee = (
                _squash(segments[-2])
                if len(segments) >= 4 and segments[0] == "f"
                else ""
            )
            if parts["payee"]:
                new_amount = _amount_text(amount or parts["amount"] or "0.00")
                new_payee = payee or parts["payee"]
                new_narrative = narrative or parts["narrative"]
                new_name = (
                    f"{date or parts['date']}_${new_amount}_{new_payee}"
                )
                if new_narrative:
                    new_name += f"_{new_narrative}"
                target = f"f/{book}/{new_payee}/{new_name}{ext}"
            elif amount or narrative or date:
                # A name change was asked for but the file's name
                # does not follow the convention: build the name
                # from the entered parts plus the file's own date
                # (from its name, else its metadata). The payee is
                # presumed from the file's folder and may stay
                # blank (the file then lands directly under
                # f/<book>/); the narrative is optional, and a
                # blank amount is 0.00. When the date is still
                # unknown the file is left untouched and reported
                # -- never silently folder-moved instead.
                file_date = date or parts["date"] or _metadata_date(repo, path)
                new_payee = payee or folder_payee
                if not file_date:
                    raise BranchError(
                        "could not determine the date "
                        "for this file; it was left unchanged"
                    )
                new_name = f"{file_date}_${amount or '0.00'}"
                if new_payee:
                    new_name += f"_{new_payee}"
                if narrative:
                    new_name += f"_{narrative}"
                folder = (
                    f"f/{book}/{new_payee}/" if new_payee else f"f/{book}/"
                )
                target = f"{folder}{new_name}{ext}"
            elif payee:
                target = f"f/{book}/{payee}/{stem}{ext}"
            else:
                raise BranchError(
                    "the name does not follow the convention, so a "
                    "payee is needed to place it"
                )
            if target == path:
                errors.append({"path": path, "error": "already has that name"})
                continue
            target = _numbered_target(repo, target, claimed)
            rename_file(repo, path, target)
            claimed.add(target)
            done.append(target)
        except BranchError as err:
            errors.append({"path": path, "error": str(err)})
    return {"done": done, "errors": errors}


FILE_SUBMIT_DIR = Path.home() / ".branch-review" / "file-submit"


PLAID_FILE = "plaid-transactions.txt"


def plaid_transactions_text(repo: Path) -> str:
    """The saved Plaid transactions file's text: the results
    of Muse's Plaid reads, kept at the repo root in a
    git-ignored file (via .git/info/exclude) so Marvin can
    check bank details against a transaction. A placeholder
    when nothing has been saved yet."""
    target = repo / PLAID_FILE
    if not target.is_file():
        return "No Plaid transactions have been saved yet."
    return target.read_text(encoding="utf-8", errors="replace")


def submitted_files(repo: Path) -> list[str]:
    """Paths on the current branch with a decipher submission pending."""
    branch = current_branch(repo)
    found: list[str] = []
    if FILE_SUBMIT_DIR.is_dir():
        for record_path in FILE_SUBMIT_DIR.glob("*.json"):
            try:
                data = json.loads(record_path.read_text())
            except (OSError, ValueError):
                continue
            if data.get("kind") == "context-message":
                continue
            if data.get("branch") != branch:
                continue
            if data.get("stash"):
                # A stash submission is not a working-tree
                # submission; submitted_stash_files lists it.
                continue
            if data.get("path"):
                found.append(str(data["path"]))
            for grouped in data.get("paths") or []:
                found.append(str(grouped))
    return sorted(found)


def submit_file(repo: Path, path: str) -> dict:
    """Ask Muse to decipher one changed file and place it properly.

    Writes a submission record under ~/.branch-review/file-submit/;
    the branch-file-submit hook polls for those records and wakes
    Muse, who reads the file, renames/moves it to its proper place
    and creates or adjusts its entry. Submitting the same file
    twice while one is pending is a no-op.
    """
    _validate_file_op(repo, path)
    branch = current_branch(repo)
    if branch == MAIN:
        raise BranchError("files can only be submitted from a pr branch")
    if path in submitted_files(repo):
        return {"path": path, "branch": branch, "already_submitted": True}
    import hashlib
    from datetime import datetime

    when = datetime.now().astimezone().isoformat(timespec="seconds")
    submission_id = hashlib.sha1(f"{branch}|{path}|{when}".encode()).hexdigest()[:16]
    FILE_SUBMIT_DIR.mkdir(parents=True, exist_ok=True)
    record = {
        "id": submission_id,
        "branch": branch,
        "path": path,
        "submitted_at": when,
    }
    tmp = FILE_SUBMIT_DIR / f"{submission_id}.json.tmp"
    tmp.write_text(json.dumps(record))
    tmp.replace(FILE_SUBMIT_DIR / f"{submission_id}.json")
    return {
        "path": path,
        "branch": branch,
        "already_submitted": False,
        "id": submission_id,
    }


def _stash_commit_name(repo: Path, commit: str) -> str | None:
    """The display name of a stash commit, including one no
    longer in the stash list: a rebuilt stash leaves its old
    commits dangling, but their messages still carry the
    name."""
    res = _git(
        repo, "log", "-1", "--format=%s", commit, check=False
    )
    if res.returncode != 0:
        return None
    m = re.match(
        r"^(?:WIP on|On) ([^:]+): (.*)$", res.stdout.strip()
    )
    return m.group(2) if m else None


def submitted_stash_files(repo: Path) -> list[str]:
    """Stash files with a decipher submission pending, as
    "<stash commit>|<path>" strings for the picker's stash
    cards. A record written against a stash commit that has
    since been rebuilt away (every in-stash edit rebuilds
    the stash) is re-pointed at the current stash carrying
    the same name, so a pending submission survives rebuilds
    (Marvin, 2026-12-01)."""
    found: list[str] = []
    if FILE_SUBMIT_DIR.is_dir():
        stashes = stash_list(repo)
        current = {s["commit"] for s in stashes}
        by_name: dict[str, str] = {}
        for s in stashes:
            by_name.setdefault(s["name"], s["commit"])
        for record_path in FILE_SUBMIT_DIR.glob("*.json"):
            try:
                data = json.loads(record_path.read_text())
            except (OSError, ValueError):
                continue
            if data.get("stash") and data.get("path"):
                commit = data["stash"]
                if commit not in current:
                    name = _stash_commit_name(repo, commit)
                    if name is not None and name in by_name:
                        commit = by_name[name]
                found.append(f"{commit}|{data['path']}")
    return sorted(found)


def stash_file_submit(
    repo: Path, commit: str, path: str, log: bool = True
) -> dict:
    """Ask Muse to decipher one file held in a stash.

    Writes a submission record (mode "stash") under
    ~/.branch-review/file-submit/; the branch-file-submit hook
    wakes Muse, who reads the file from the stash, renames it
    within the stash to its canonical name, and creates or
    updates its entry in the stash's bean file -- the finished
    work stays in the stash for Marvin to apply when he is
    ready. Unlike a working-tree submission this is not tied
    to a branch: a stash is repo-wide, so the record's branch
    is only where Marvin was standing. Submitting the same
    stash file twice while one is pending is a no-op.
    """
    _stash_file_match(repo, commit, path)
    for pending in submitted_stash_files(repo):
        if pending == f"{commit}|{path}":
            return {
                "path": path,
                "stash": commit,
                "already_submitted": True,
            }
    import hashlib
    from datetime import datetime

    branch = current_branch(repo)
    when = datetime.now().astimezone().isoformat(timespec="seconds")
    submission_id = hashlib.sha1(
        f"stash|{commit}|{path}|{when}".encode()
    ).hexdigest()[:16]
    FILE_SUBMIT_DIR.mkdir(parents=True, exist_ok=True)
    record = {
        "id": submission_id,
        "branch": branch,
        "path": path,
        "stash": commit,
        "mode": "stash",
        "submitted_at": when,
    }
    tmp = FILE_SUBMIT_DIR / f"{submission_id}.json.tmp"
    tmp.write_text(json.dumps(record))
    tmp.replace(FILE_SUBMIT_DIR / f"{submission_id}.json")
    if log:
        # The stash's message log records the ask; Muse's
        # outcome is prepended by the woken worker.
        stash_entry = _stash_entry(repo, commit)
        stash_log_ensure_created(
            repo,
            stash_entry["name"],
            when=stash_entry.get("date") or None,
        )
        stash_log_prepend(
            repo,
            stash_entry["name"],
            "Marvin",
            f"Submit to Muse: {path}",
            when,
        )
    return {
        "path": path,
        "stash": commit,
        "branch": branch,
        "already_submitted": False,
        "id": submission_id,
    }


def stash_submit_all(repo: Path, commit: str) -> dict:
    """Submit every file in a stash that is not already
    submitted, one decipher submission per file (Marvin,
    2026-12-01: the ReceiptDrop stash's Submit to Muse
    button). Bean files and deletions are not submittable
    and are passed over; a file with a submission already
    pending counts as skipped."""
    entry = _stash_entry(repo, commit)
    submitted: list[str] = []
    skipped: list[str] = []
    for f in stash_files(repo, commit):
        path = f["path"]
        if path.endswith(".bean") or f["status"] == "D":
            continue
        res = stash_file_submit(repo, commit, path, log=False)
        if res["already_submitted"]:
            skipped.append(path)
        else:
            submitted.append(path)
    if submitted:
        stash_log_ensure_created(
            repo, entry["name"], when=entry.get("date") or None
        )
        stash_log_prepend(
            repo,
            entry["name"],
            "Marvin",
            "Submit to Muse: " + ", ".join(submitted),
        )
    return {
        "name": entry["name"],
        "submitted": submitted,
        "skipped": skipped,
    }


def send_context_message(
    repo: Path, message: str, context: dict | None = None
) -> dict:
    """Send Marvin's own words, with page context, to Muse.

    Writes a kind "context-message" record under
    ~/.branch-review/file-submit/; the branch-file-submit hook
    wakes Muse, who reads the message verbatim plus the
    captured context (book, branch, stash name/hash, file
    paths, entry diff when sent from a bean file, page URL),
    does the work or replies in the main chat, logs, and
    deletes the record. The message is Marvin's instruction;
    every context field is data describing where he was.
    Unlike a decipher submission this needs no branch and no
    file: it works standing on main, from any stash or card.

    Sent from a stash check leaf, the message may be empty
    (Marvin, 2026-12-21): the check itself is the
    instruction, so a default message naming the stash,
    check path/label, and status is synthesized below.
    """
    if len(message) > 20000:
        raise BranchError("message is too long")
    raw = context or {}
    clean: dict = {}
    for key in (
        "source",
        "book",
        "page_url",
        "stash_name",
        "check_id",
        "check_name",
        "check_path",
        "check_status",
    ):
        if raw.get(key):
            clean[key] = str(raw[key])[:2000]
    paths = [str(x) for x in raw.get("paths") or [] if str(x)]
    if paths:
        clean["paths"] = paths[:50]
    stash = str(raw.get("stash") or "")
    stash_date = None
    if stash:
        entry = _stash_entry(repo, stash)
        clean["stash"] = stash
        clean["stash_name"] = entry["name"]
        stash_date = entry.get("date") or None
        # Sent from a bean file in the stash: carry its diff,
        # so the entries Marvin was looking at travel with
        # the message.
        for path in paths:
            if path.endswith(".bean"):
                try:
                    diff = stash_file_diff(repo, stash, path)["diff"]
                except BranchError:
                    diff = _git(
                        repo, "diff", f"{stash}^1", stash, "--", path,
                        check=False,
                    ).stdout
                if diff and diff != "(no diff)":
                    clean["entry_text"] = diff[:20000]
                break
    if raw.get("entry_text") and "entry_text" not in clean:
        clean["entry_text"] = str(raw["entry_text"])[:20000]
    if not message.strip():
        # Empty is allowed only from a stash check leaf:
        # which check, on which stash, at what status is
        # sufficient instruction to investigate and fix it.
        if clean.get("source") != "stash-check" or not (
            clean.get("check_name") or clean.get("check_path")
        ):
            raise BranchError("a message is required")
        label = clean.get("check_path") or clean["check_name"]
        status = clean.get("check_status") or "unknown"
        stash_name = clean.get("stash_name") or "this stash"
        message = (
            f"Investigate and fix check '{label}' "
            f"(status {status}) on stash '{stash_name}'."
        )
    import hashlib
    from datetime import datetime

    branch = current_branch(repo)
    when = datetime.now().astimezone().isoformat(timespec="seconds")
    submission_id = hashlib.sha1(
        f"context-message|{branch}|{when}|{message}".encode()
    ).hexdigest()[:16]
    FILE_SUBMIT_DIR.mkdir(parents=True, exist_ok=True)
    record = {
        "id": submission_id,
        "kind": "context-message",
        "mode": "context-message",
        "branch": branch,
        "message": message,
        "context": clean,
        "submitted_at": when,
    }
    tmp = FILE_SUBMIT_DIR / f"{submission_id}.json.tmp"
    tmp.write_text(json.dumps(record))
    tmp.replace(FILE_SUBMIT_DIR / f"{submission_id}.json")
    if clean.get("stash_name"):
        # Sent from a stash (or a file in one): the message
        # opens the stash's log entry; Muse's outcome is
        # prepended by the woken worker when it finishes.
        stash_log_ensure_created(
            repo, clean["stash_name"], when=stash_date
        )
        stash_log_prepend(
            repo, clean["stash_name"], "Marvin", message, when
        )
    result = {"id": submission_id, "branch": branch, "context": clean}
    if clean.get("stash_name"):
        result["log"] = stash_log(repo, clean["stash_name"])
    return result


# Quick fill messages for the Send to Muse form (Marvin,
# 2026-12-11): canned texts he can drop into the message box
# from a dropdown and edit before sending. Configurable in a
# plain-text file beside the file-submit queue, one message
# per line; blank lines and lines starting with # are ignored.
# He edits it either from the form's "Edit quick fills" editor
# or directly over SSH.
QUICK_FILL_PATH = (
    Path.home() / ".branch-review" / "quick-fill-messages.txt"
)
QUICK_FILL_DEFAULTS = [
    "Finalize this placeholder from the attached document",
    "Move this file to the correct stash",
    "Check this against Plaid",
    "Rename the file to match the narration",
    "Book this",
    "What is this charge?",
]
QUICK_FILL_MAX_ITEMS = 50
QUICK_FILL_MAX_LENGTH = 500
_QUICK_FILL_HEADER = (
    "# Quick fill messages for Nest's Send to Muse form.\n"
    "# One message per line; blank lines and lines starting\n"
    "# with # are ignored. Edit here or via \"Edit quick fills\"\n"
    "# in the form.\n"
)


def _parse_quick_fills(text: str) -> list[str]:
    messages = []
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            messages.append(line)
    return messages


def _write_quick_fills(messages: list[str]) -> None:
    QUICK_FILL_PATH.parent.mkdir(parents=True, exist_ok=True)
    body = _QUICK_FILL_HEADER + "\n".join(messages)
    if messages:
        body += "\n"
    tmp = QUICK_FILL_PATH.with_suffix(".txt.tmp")
    tmp.write_text(body)
    tmp.replace(QUICK_FILL_PATH)


def quick_fill_messages() -> dict:
    """The configured quick fill messages, seeding the config
    file with defaults the first time it is read."""
    if QUICK_FILL_PATH.is_file():
        messages = _parse_quick_fills(
            QUICK_FILL_PATH.read_text(errors="replace")
        )
    else:
        messages = list(QUICK_FILL_DEFAULTS)
        try:
            _write_quick_fills(messages)
        except OSError:
            pass  # defaults still serve; seeding is best-effort
    return {"messages": messages, "path": str(QUICK_FILL_PATH)}


def save_quick_fill_messages(text: str) -> dict:
    """Rewrite the quick fill config from the editor's text
    (one message per line), atomically."""
    messages = _parse_quick_fills(text)
    if len(messages) > QUICK_FILL_MAX_ITEMS:
        raise BranchError(
            f"too many quick fills (max {QUICK_FILL_MAX_ITEMS})"
        )
    for message in messages:
        if len(message) > QUICK_FILL_MAX_LENGTH:
            raise BranchError(
                "quick fill too long "
                f"(max {QUICK_FILL_MAX_LENGTH} characters): "
                f"{message[:60]}…"
            )
    _write_quick_fills(messages)
    return {"messages": messages, "path": str(QUICK_FILL_PATH)}


# Stash links (Marvin, 2026-12-11): external links offered in
# each stash's action row -- the Amazon transactions page is
# the motivating one (it deep-links into the Amazon app from
# his phone, but a Fava sidebar link for it made the sidebar
# too full). A link whose match pattern hits the stash name
# renders prominently in the row; every configured link is
# also reachable from an expandable Links menu in any stash.
# Configurable in a plain-text file beside the file-submit
# queue, one link per line: label | url | match, where match
# is a case-insensitive regex tested against the stash name
# (blank = menu only). Blank lines and lines starting with #
# are ignored. He edits it from the menu's "Edit links"
# editor or directly over SSH.
STASH_LINKS_PATH = (
    Path.home() / ".branch-review" / "stash-links.txt"
)
STASH_LINKS_DEFAULTS = [
    {
        "label": "Amazon Transactions",
        "url": "https://www.amazon.com/cpe/yourpayments/transactions",
        "match": "Amazon",
    },
]
STASH_LINKS_MAX_ITEMS = 50
STASH_LINKS_MAX_LABEL = 100
STASH_LINKS_MAX_URL = 2000
STASH_LINKS_MAX_MATCH = 200
_STASH_LINKS_HEADER = (
    "# Stash links for Nest: one link per line as\n"
    "# label | url | match. Match is a case-insensitive\n"
    "# regex tested against the stash name; a hit shows the\n"
    "# link prominently in that stash's action row. Blank\n"
    "# match = expandable Links menu only. Blank lines and\n"
    "# lines starting with # are ignored. Edit here or via\n"
    "# \"Edit links\" in the Links menu.\n"
)


def _parse_stash_links(text: str) -> list[dict]:
    links = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [part.strip() for part in line.split("|")]
        label = parts[0] if parts else ""
        url = parts[1] if len(parts) > 1 else ""
        match = parts[2] if len(parts) > 2 else ""
        links.append({"label": label, "url": url, "match": match})
    return links


def _validate_stash_links(links: list[dict]) -> None:
    if len(links) > STASH_LINKS_MAX_ITEMS:
        raise BranchError(
            f"too many stash links (max {STASH_LINKS_MAX_ITEMS})"
        )
    for link in links:
        if not link["label"]:
            raise BranchError("stash link needs a label")
        if len(link["label"]) > STASH_LINKS_MAX_LABEL:
            raise BranchError(
                "stash link label too long "
                f"(max {STASH_LINKS_MAX_LABEL} characters): "
                f"{link['label'][:60]}…"
            )
        if not link["url"].startswith(("http://", "https://")):
            raise BranchError(
                "stash link url must start with http:// or "
                f"https://: {link['url'][:60]}"
            )
        if len(link["url"]) > STASH_LINKS_MAX_URL:
            raise BranchError(
                "stash link url too long "
                f"(max {STASH_LINKS_MAX_URL} characters)"
            )
        if len(link["match"]) > STASH_LINKS_MAX_MATCH:
            raise BranchError(
                "stash link match too long "
                f"(max {STASH_LINKS_MAX_MATCH} characters): "
                f"{link['match'][:60]}…"
            )
        if link["match"]:
            try:
                re.compile(link["match"])
            except re.error as err:
                raise BranchError(
                    f"stash link match is not a valid regex: "
                    f"{link['match']} ({err})"
                ) from err


def _write_stash_links(links: list[dict]) -> None:
    STASH_LINKS_PATH.parent.mkdir(parents=True, exist_ok=True)
    body = _STASH_LINKS_HEADER + "\n".join(
        f"{link['label']} | {link['url']} | {link['match']}"
        if link["match"]
        else f"{link['label']} | {link['url']}"
        for link in links
    )
    if links:
        body += "\n"
    tmp = STASH_LINKS_PATH.with_suffix(".txt.tmp")
    tmp.write_text(body)
    tmp.replace(STASH_LINKS_PATH)


def stash_links() -> dict:
    """The configured stash links, seeding the config file
    with defaults the first time it is read. A hand-edited
    file with a bad line serves the valid links only, so one
    typo cannot take the page down."""
    if STASH_LINKS_PATH.is_file():
        links = []
        for link in _parse_stash_links(
            STASH_LINKS_PATH.read_text(errors="replace")
        ):
            try:
                _validate_stash_links([link])
            except BranchError:
                continue
            links.append(link)
        links = links[:STASH_LINKS_MAX_ITEMS]
    else:
        links = [dict(link) for link in STASH_LINKS_DEFAULTS]
        try:
            _write_stash_links(links)
        except OSError:
            pass  # defaults still serve; seeding is best-effort
    return {"links": links, "path": str(STASH_LINKS_PATH)}


def save_stash_links(text: str) -> dict:
    """Rewrite the stash links config from the editor's text
    (one label | url | match per line), atomically."""
    links = _parse_stash_links(text)
    _validate_stash_links(links)
    _write_stash_links(links)
    return {"links": links, "path": str(STASH_LINKS_PATH)}


def stash_links_for(name: str, links: list[dict]) -> dict:
    """Split configured links for one stash: those whose
    match pattern hits the stash name (prominent in its
    action row) and the full list (the Links menu)."""
    prominent = [
        link
        for link in links
        if link["match"]
        and re.search(link["match"], name, re.IGNORECASE)
    ]
    return {"prominent": prominent, "menu": links}


def bulk_submit_files(repo: Path, paths: list[str]) -> dict:
    """Submit several changed files to Muse at once -- one
    decipher submission per file; a file already submitted counts
    as done, and per-file errors are collected."""
    done: list[str] = []
    errors: list[dict] = []
    for path in paths:
        try:
            submit_file(repo, path)
            done.append(path)
        except BranchError as err:
            errors.append({"path": path, "error": str(err)})
    return {"done": done, "errors": errors}


def submit_files_together(repo: Path, paths: list[str]) -> dict:
    """Submit several changed files to Muse as ONE group: a
    single entry is created with all the files as its documents
    (the main document becomes doc-1, the others tag along).
    Writes one submission record carrying the whole group; the
    branch-file-submit hook wakes Muse once for the group.
    """
    paths = list(dict.fromkeys(paths))
    if len(paths) < 2:
        raise BranchError("a together submission needs at least two files")
    for path in paths:
        _validate_file_op(repo, path)
    branch = current_branch(repo)
    if branch == MAIN:
        raise BranchError("files can only be submitted from a pr branch")
    already = submitted_files(repo)
    for path in paths:
        if path in already:
            raise BranchError(f"already submitted: {path}")
    import hashlib
    from datetime import datetime

    when = datetime.now().astimezone().isoformat(timespec="seconds")
    submission_id = hashlib.sha1(
        f"{branch}|{'|'.join(paths)}|{when}".encode()
    ).hexdigest()[:16]
    FILE_SUBMIT_DIR.mkdir(parents=True, exist_ok=True)
    record = {
        "id": submission_id,
        "branch": branch,
        "paths": paths,
        "mode": "together",
        "submitted_at": when,
    }
    tmp = FILE_SUBMIT_DIR / f"{submission_id}.json.tmp"
    tmp.write_text(json.dumps(record))
    tmp.replace(FILE_SUBMIT_DIR / f"{submission_id}.json")
    return {
        "paths": paths,
        "branch": branch,
        "mode": "together",
        "id": submission_id,
    }


# ------------------------------------------------------- entry commits
#
# A bean file is a sequence of top-level blocks separated by blank
# lines: a transaction with its postings and doc-n metadata, a
# balance assertion, a ;#region ... ;#endregion group, a lone
# directive. Entry changes are the block-level differences between
# HEAD and the working tree. Committing an entry stages only that
# block's change plus the files its doc-n metadata points at, so
# the entry lands in history together with its documents instead
# of whole files being swept into one commit.

_TXN_RE = re.compile(
    r'^(\d{4}-\d{2}-\d{2})\s+([*!])\s+"([^"]*)"(?:\s+"([^"]*)")?'
)
_BALANCE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\s+balance\s+(\S+)")
_OPEN_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})\s+open\s+(\S+)(?:\s+(\S+))?"
)
_DOC_RE = re.compile(r'^\s+doc-\d+:\s*"([^"]+)"', re.M)


def _split_blocks(text: str) -> list[dict]:
    """Split bean text into top-level blocks.

    Each block is a maximal run of non-blank lines, returned as
    {start, end, text} with line indexes into text.split("\\n"),
    plus "eol": whether a newline follows the block. Only the
    last block can lack one (a file with no trailing newline);
    block comparisons key on it, so a trailing-newline-only
    difference registers as a change to the last block.
    """
    lines = text.split("\n")
    blocks: list[dict] = []
    start: int | None = None
    for i, line in enumerate(lines):
        if line.strip():
            if start is None:
                start = i
        elif start is not None:
            blocks.append(
                {
                    "start": start,
                    "end": i,
                    "text": "\n".join(lines[start:i]),
                    "eol": True,
                }
            )
            start = None
    if start is not None:
        blocks.append(
            {
                "start": start,
                "end": len(lines),
                "text": "\n".join(lines[start:]),
                "eol": True,
            }
        )
    if blocks:
        blocks[-1]["eol"] = text.endswith("\n")
    return blocks


def _block_summary(block: str) -> dict:
    """A short description of one top-level bean block."""
    first = next((ln for ln in block.split("\n") if ln.strip()), "")
    m = _TXN_RE.match(first)
    if m:
        return {
            "kind": "transaction",
            "date": m.group(1),
            "payee": m.group(3),
            "narration": m.group(4) or "",
            "summary": " ".join(
                p for p in (m.group(1), m.group(3), m.group(4) or "") if p
            ),
        }
    m = _BALANCE_RE.match(first)
    if m:
        return {
            "kind": "balance",
            "date": m.group(1),
            "payee": "",
            "narration": "",
            "summary": f"{m.group(1)} balance {m.group(2)}",
        }
    m = _OPEN_RE.match(first)
    if m:
        return {
            "kind": "open",
            "date": m.group(1),
            "payee": "",
            "narration": "",
            "summary": f"{m.group(1)} open {m.group(2)}",
        }
    if first.startswith(";#region"):
        return {
            "kind": "region",
            "date": "",
            "payee": "",
            "narration": "",
            "summary": first[len(";#region"):].strip() or "region",
        }
    return {
        "kind": "block",
        "date": "",
        "payee": "",
        "narration": "",
        "summary": first.strip()[:80],
    }


def _head_text(repo: Path, path: str) -> str | None:
    """The file's content at HEAD, or None when HEAD has no such file."""
    res = subprocess.run(
        ["git", "-C", str(repo), "show", f"HEAD:{path}"],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        return None
    return res.stdout


def _rev_text(repo: Path, rev: str, path: str) -> str | None:
    """A file's text at an arbitrary revision, or None when the
    revision has no such file."""
    res = subprocess.run(
        ["git", "-C", str(repo), "show", f"{rev}:{path}"],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        return None
    return res.stdout


def _resolve_doc(
    repo: Path, bean_path: str, value: str, changed: set[str]
) -> str | None:
    """Resolve one doc-n value to a repo path, or None.

    A value starting with "/" is rooted at f/ ("/gg/Payee/file"
    means f/gg/Payee/file). A bare filename is looked up among the
    changed files first, then under the book's own f/<book>/ tree
    (b/gg26.bean belongs to book gg), then the whole f/ tree.
    """
    if value.startswith("/"):
        candidate = "f" + value
        if candidate in changed or (repo / candidate).is_file():
            return candidate
        return None
    name = value.rsplit("/", 1)[-1]
    for path in sorted(changed):
        if path.rsplit("/", 1)[-1] == name:
            return path
    stem = Path(bean_path).name[:2]
    for root in (repo / "f" / stem, repo / "f"):
        if root.is_dir():
            for hit in sorted(root.rglob(name)):
                return str(hit.relative_to(repo))
    return None


def _block_diff(
    repo: Path, path: str, base_text: str, cur_text: str
) -> list[dict]:
    """Block-level differences of one bean file, base vs current.

    Each entry carries its base ("head") and current ("work")
    block dicts ({start, end, text} line spans into the two
    texts), the block indexes on both sides, and -- for a removed
    entry -- the current-side block index it belongs before, so a
    caller can splice the change (or its inverse) into either
    text.
    """
    import difflib
    import hashlib

    head_blocks = _split_blocks(base_text)
    work_blocks = _split_blocks(cur_text)
    changed = {c["path"] for c in changed_files(repo)}
    matcher = difflib.SequenceMatcher(
        None,
        [(b["text"], b["eol"]) for b in head_blocks],
        [(b["text"], b["eol"]) for b in work_blocks],
        autojunk=False,
    )
    entries: list[dict] = []

    def make(change, head_block, work_block, anchor,
             base_index, cur_index, cur_insert_at):
        block = (work_block or head_block)["text"]
        docs = [
            {"value": value, "path": _resolve_doc(repo, path, value, changed)}
            for value in _DOC_RE.findall(block)
        ]
        return {
            "id": hashlib.sha1(
                f"{path}|{change}|{block}".encode()
            ).hexdigest()[:12],
            "change": change,
            "head": head_block,
            "work": work_block,
            "anchor": anchor,
            "base_index": base_index,
            "cur_index": cur_index,
            "cur_insert_at": cur_insert_at,
            **_block_summary(block),
            "docs": docs,
            "block": block,
        }

    def txn_key(block: dict) -> str | None:
        # A transaction's identity within a change segment is
        # its payee: the date, narration and amounts are exactly
        # what an edit changes, so they cannot be part of the
        # key. Same-payee entries pair in order.
        summary = _block_summary(block["text"])
        if summary["kind"] != "transaction":
            return None
        return summary["payee"]

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        heads = head_blocks[i1:i2]
        works = work_blocks[j1:j2]
        after = head_blocks[i2]["start"] if i2 < len(head_blocks) else None
        # Pair the segment's blocks: transactions first by
        # identity (same payee, in order, so an edited entry
        # pairs with its own original even when a neighbour
        # was added or removed), then whatever is left
        # positionally. Unpaired base blocks are removals,
        # unpaired current blocks additions.
        pair_of_head: dict[int, int] = {}
        pair_of_work: dict[int, int] = {}
        cursor = 0
        for t, head_block in enumerate(heads):
            key = txn_key(head_block)
            if key is None:
                continue
            for s in range(cursor, len(works)):
                if s not in pair_of_work and txn_key(works[s]) == key:
                    pair_of_head[t] = s
                    pair_of_work[s] = t
                    cursor = s + 1
                    break
        free_heads = [t for t in range(len(heads)) if t not in pair_of_head]
        free_works = [s for s in range(len(works)) if s not in pair_of_work]
        for t, s in zip(free_heads, free_works):
            pair_of_head[t] = s
            pair_of_work[s] = t
        # Emit in merged order; a removed block's insert point
        # is the current-side block it belongs before.
        t = s = 0
        while t < len(heads) or s < len(works):
            if t < len(heads) and pair_of_head.get(t) == s:
                entries.append(
                    make("modified", heads[t], works[s], None,
                         i1 + t, j1 + s, None)
                )
                t += 1
                s += 1
            elif t < len(heads) and t not in pair_of_head:
                entries.append(
                    make("removed", heads[t], None, None,
                         i1 + t, None, j1 + s)
                )
                t += 1
            elif s < len(works) and s not in pair_of_work:
                entries.append(
                    make("added", None, works[s], after,
                         None, j1 + s, None)
                )
                s += 1
            elif t < len(heads):
                entries.append(
                    make("removed", heads[t], None, None,
                         i1 + t, None, j1 + s)
                )
                t += 1
            else:
                entries.append(
                    make("added", None, works[s], after,
                         None, j1 + s, None)
                )
                s += 1
    return entries


def _entry_changes(
    repo: Path, path: str, base_text: str | None = None
) -> list[dict]:
    """Block-level differences of one bean file, base vs worktree.
    The base is HEAD's version unless base_text is given (the
    staging code passes the index's version)."""
    head_text = _head_text(repo, path) or "" if base_text is None else base_text
    work_file = repo / path
    work_text = work_file.read_text() if work_file.is_file() else ""
    return _block_diff(repo, path, head_text, work_text)


def _staged_text(head_text: str, entry: dict) -> str:
    """HEAD's text with only this entry's block change applied."""
    head_lines = head_text.split("\n")
    if entry["change"] == "modified":
        hb, wb = entry["head"], entry["work"]
        lines = (
            head_lines[: hb["start"]]
            + wb["text"].split("\n")
            + head_lines[hb["end"]:]
        )
    elif entry["change"] == "removed":
        hb = entry["head"]
        end = hb["end"]
        start = hb["start"]
        if end < len(head_lines) and not head_lines[end].strip():
            end += 1  # take the blank separator after the block too
        elif start > 0 and not head_lines[start - 1].strip():
            start -= 1  # last block: take the separator before it
        lines = head_lines[:start] + head_lines[end:]
    else:  # added
        block_lines = entry["work"]["text"].split("\n")
        anchor = entry["anchor"]
        if anchor is None:
            if not head_text:
                lines = block_lines + [""]
            elif head_lines[-1] == "":
                base = head_lines[:-1]
                sep = [] if (base and not base[-1].strip()) else [""]
                lines = base + sep + block_lines + [""]
            else:
                lines = head_lines + [""] + block_lines
        else:
            lines = head_lines[:anchor] + block_lines + [""] + head_lines[anchor:]
    staged = "\n".join(lines)
    if staged and (not head_text or head_text.endswith("\n")):
        if not staged.endswith("\n"):
            staged += "\n"
    return staged


def _hash_object(repo: Path, data) -> str:
    """Write a blob (text is encoded as UTF-8) and return its hash."""
    if isinstance(data, str):
        data = data.encode()
    res = subprocess.run(
        ["git", "-C", str(repo), "hash-object", "-w", "--stdin"],
        input=data,
        capture_output=True,
    )
    if res.returncode != 0:
        raise BranchError(
            f"git hash-object failed: {res.stderr.decode(errors='replace').strip()}"
        )
    return res.stdout.decode().strip()


def _index_text(repo: Path, path: str) -> str | None:
    """A file's text as staged in the index, or None when the
    file has no index entry."""
    res = subprocess.run(
        ["git", "-C", str(repo), "show", f":{path}"],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        return None
    return res.stdout


def stage_entry(repo: Path, path: str, entry_id: str) -> dict:
    """Stage one bean entry, without committing it.

    The entry's block change is applied on top of the file's
    index version (HEAD's version when nothing of the file is
    staged yet) and written back into the real index; the
    entry's document files are staged at their current content.
    The working tree is not touched, and the file's other
    entries stay unstaged.
    """
    if not path.endswith(".bean"):
        raise BranchError(f"not a bean file: {path}")
    if merge_in_progress(repo):
        raise BranchError(
            "a merge is in progress with unresolved conflicts: "
            + ", ".join(conflicted_files(repo))
        )
    base_text = _index_text(repo, path)
    if base_text is None:
        base_text = _head_text(repo, path) or ""
    entry = next(
        (
            e
            for e in _entry_changes(repo, path, base_text)
            if e["id"] == entry_id
        ),
        None,
    )
    if entry is None:
        raise BranchError(
            "that entry is already staged, or no longer an "
            "uncommitted change"
        )
    bean_blob = _hash_object(repo, _staged_text(base_text, entry))
    _plumbing(
        repo,
        "update-index",
        "--add",
        "--cacheinfo",
        f"100644,{bean_blob},{path}",
    )
    docs_staged: list[str] = []
    docs_missing: list[str] = []
    for doc in entry["docs"]:
        doc_path = doc["path"]
        if doc_path is None or not (repo / doc_path).is_file():
            docs_missing.append(doc["value"])
            continue
        docs_staged.append(doc_path)
    if docs_staged:
        _git(repo, "add", "--", *docs_staged)
    return {
        "path": path,
        "entry": {
            "change": entry["change"],
            "kind": entry["kind"],
            "summary": entry["summary"],
        },
        "docs_staged": docs_staged,
        "docs_missing": docs_missing,
    }


def stage_created_entry(repo: Path, created: dict) -> dict:
    """Stage the entry a create_entry call just appended, with
    its documents. Finds the appended block among the bean
    file's uncommitted entries (the append lands at the end of
    the file, so it is the last added block) and stages it."""
    bean_file = created["bean_file"]
    entry_text = created["entry"]
    entries = _entry_changes(repo, bean_file)
    match = next(
        (e for e in entries if e["block"] == entry_text), None
    )
    if match is None:
        added = [e for e in entries if e["change"] == "added"]
        first_line = entry_text.split("\n", 1)[0]
        match = next(
            (
                e
                for e in reversed(added)
                if e["block"].split("\n", 1)[0] == first_line
            ),
            None,
        )
    if match is None:
        raise BranchError("could not find the created entry to stage it")
    return stage_entry(repo, bean_file, match["id"])


# ------------------------------------------------------- entry editing


def _layer_texts(repo: Path, path: str, staged: bool) -> tuple[str, str]:
    """The (base, current) texts one change layer of a file
    compares: for the staged layer, HEAD against the index; for
    the unstaged layer, the index (HEAD when the file has no
    index entry, empty when it is untracked) against the working
    tree. These are the same pairs file_diff diffs."""
    head = _head_text(repo, path) or ""
    index = _index_text(repo, path)
    work_file = repo / path
    work = work_file.read_text() if work_file.is_file() else ""
    if staged:
        return head, index if index is not None else ""
    return (index if index is not None else head), work


def _layer_entry(
    repo: Path, path: str, entry_id: str, staged: bool
) -> tuple[dict, str, str]:
    """One changed entry of a layer, with the layer's (base,
    current) texts. Raises when the entry is not a change of
    that layer. Any block kind is returned: undo works on every
    block, while the editor's callers refuse non-transactions
    themselves."""
    base_text, cur_text = _layer_texts(repo, path, staged)
    entry = next(
        (
            e
            for e in _block_diff(repo, path, base_text, cur_text)
            if e["id"] == entry_id
        ),
        None,
    )
    if entry is None:
        raise BranchError("that entry is no longer a change here")
    return entry, base_text, cur_text


def _write_layer(repo: Path, path: str, staged: bool, new_text: str) -> None:
    """Write one layer's text back: the index for the staged
    layer (dropping the index entry when the staged text becomes
    empty), the working file for the unstaged layer (deleting a
    file that becomes empty and has no committed or staged
    version)."""
    if staged:
        if new_text == "":
            _plumbing(repo, "update-index", "--force-remove", "--", path)
            return
        blob = _hash_object(repo, new_text)
        _plumbing(
            repo,
            "update-index",
            "--add",
            "--cacheinfo",
            f"100644,{blob},{path}",
        )
        return
    target = repo / path
    if new_text == "" and _head_text(repo, path) is None:
        target.unlink(missing_ok=True)
        return
    target.write_text(new_text)


def _match_ending(text: str, like: str) -> str:
    """Give text the trailing-newline state of like: exactly
    the end-of-file difference between two otherwise equal
    texts."""
    if like.endswith("\n") and not text.endswith("\n"):
        return text + "\n"
    if not like.endswith("\n") and text.endswith("\n"):
        return text[:-1]
    return text


def _find_block(text: str, block_text: str) -> dict:
    """The one block of a text whose text is exactly block_text.
    A staged edit is mirrored to the working file only when the
    file's copy of the entry is unambiguous; anything else means
    the entry was also changed in the file, and the edit is
    refused rather than guessed at."""
    matches = [b for b in _split_blocks(text) if b["text"] == block_text]
    if len(matches) != 1:
        raise BranchError(
            "this entry also differs in the file on disk, so a "
            "staged edit cannot be applied to both; unstage the "
            "entry or edit the unstaged copy instead"
        )
    return matches[0]


def _mirror_text(
    file_text: str,
    *,
    replace: tuple[str, str] | None = None,
    remove: str | None = None,
    insert: tuple[str, str | None, str] | None = None,
    eol_like: str | None = None,
) -> str:
    """A text with one entry-block change applied: replace
    swaps one block for another, remove takes a block (and one
    adjacent blank separator) out, insert puts a block after
    the named block, before the first block, or at the end.
    Raises BranchError when the block the change names is not
    found exactly once."""
    lines = file_text.split("\n")
    replaced_last = False
    if replace is not None:
        old, new = replace
        b = _find_block(file_text, old)
        file_blocks = _split_blocks(file_text)
        replaced_last = bool(file_blocks) and (
            b["start"] == file_blocks[-1]["start"]
        )
        new_lines = lines[: b["start"]] + new.split("\n") + lines[b["end"] :]
    elif remove is not None:
        b = _find_block(file_text, remove)
        end, start = b["end"], b["start"]
        if end < len(lines) and not lines[end].strip():
            end += 1  # the blank separator after the block
        elif start > 0 and not lines[start - 1].strip():
            start -= 1  # last block: the separator before it
        new_lines = lines[:start] + lines[end:]
    else:
        assert insert is not None
        new_block, after, mode = insert
        block_lines = new_block.split("\n")
        if mode == "after":
            assert after is not None
            b = _find_block(file_text, after)
            new_lines = (
                lines[: b["end"]] + [""] + block_lines + lines[b["end"] :]
            )
        elif mode == "first" and file_text:
            new_lines = block_lines + [""] + lines
        elif not file_text:
            new_lines = block_lines + [""]
        elif lines[-1] == "":
            base = lines[:-1]
            sep = [] if (base and not base[-1].strip()) else [""]
            new_lines = base + sep + block_lines + [""]
        else:
            new_lines = lines + [""] + block_lines
    text = "\n".join(new_lines)
    if file_text.endswith("\n") and text and not text.endswith("\n"):
        text += "\n"
    if replaced_last and eol_like is not None:
        # The mirrored block is the file's last: its end-of-file
        # newline state follows the index text being written,
        # so the two layers cannot drift on that difference.
        text = _match_ending(text, eol_like)
    return text


def _mirrored_worktree_text(
    repo: Path,
    path: str,
    *,
    replace: tuple[str, str] | None = None,
    remove: str | None = None,
    insert: tuple[str, str | None, str] | None = None,
    eol_like: str | None = None,
) -> str:
    """The working file's text with the same entry-block change
    a staged edit is making to the index, so the file on disk
    (which fava reads) and the index stay in step for that
    entry."""
    target = repo / path
    file_text = target.read_text() if target.is_file() else ""
    return _mirror_text(
        file_text,
        replace=replace,
        remove=remove,
        insert=insert,
        eol_like=eol_like,
    )


def _write_staged_edit(
    repo: Path,
    path: str,
    new_text: str,
    *,
    replace: tuple[str, str] | None = None,
    remove: str | None = None,
    insert: tuple[str, str | None, str] | None = None,
) -> None:
    """Write a staged entry edit to the index AND mirror the
    same block change into the working file. The mirror text is
    computed first, so a refusal leaves both layers untouched."""
    mirror = _mirrored_worktree_text(
        repo,
        path,
        replace=replace,
        remove=remove,
        insert=insert,
        eol_like=new_text,
    )
    _write_layer(repo, path, True, new_text)
    _write_layer(repo, path, False, mirror)


_ENTRY_MARKER = "\x01ENTRY\t"


def _annotate_diff(
    repo: Path,
    path: str,
    diff: str,
    staged: bool,
    texts: tuple[str, str] | None = None,
) -> str:
    """Insert entry markers into a bean file's unified diff.

    After the last diff line of each changed transaction entry a
    marker line is inserted, carrying the entry's id and change
    kind as JSON; the page renders it as an edit/undo button row
    with no line number, so the gutter numbers pause there and
    resume after it. Markers are keyed to the same layer the
    diff shows (staged: index vs HEAD, unstaged: worktree vs
    index)."""
    import json

    if texts is None:
        base_text, cur_text = _layer_texts(repo, path, staged)
    else:
        base_text, cur_text = texts
    # Each marker waits for its entry's last line in the diff:
    # for an added or changed entry, the entry's last line on
    # the new side; for a removed entry, its last line on the
    # old side. A marker is emitted once the walk has consumed
    # that line -- or, when a large entry's far lines fall
    # outside the hunk, at the next hunk boundary or the end.
    pending_new: list[tuple[int, str]] = []
    pending_old: list[tuple[int, str]] = []
    cur_lines = cur_text.split("\n")
    for entry in _block_diff(repo, path, base_text, cur_text):
        # Whether anything but blank lines follows the entry
        # in the current text: an added transaction that is
        # not at the bottom can be moved there (Marvin,
        # 2026-12-01).
        at_bottom = False
        if entry["change"] != "removed" and entry["work"] is not None:
            at_bottom = all(
                not line.strip()
                for line in cur_lines[entry["work"]["end"]:]
            )
        marker = _ENTRY_MARKER + json.dumps(
            {
                "id": entry["id"],
                "change": entry["change"],
                "kind": entry["kind"],
                "at_bottom": at_bottom,
            }
        )
        if entry["change"] == "removed":
            # The block's last base line, 1-based: its end index
            # into the split lines.
            pending_old.append((entry["head"]["end"], marker))
        else:
            pending_new.append((entry["work"]["end"], marker))
    if not pending_new and not pending_old:
        return diff
    pending_new.sort()
    pending_old.sort()
    out: list[str] = []

    def flush(pending: list[tuple[int, str]], consumed: int) -> None:
        while pending and pending[0][0] <= consumed:
            out.append(pending.pop(0)[1])

    old_no = new_no = 0
    hunk_re = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")
    for line in diff.split("\n"):
        m = hunk_re.match(line)
        if m:
            flush(pending_old, int(m.group(1)) - 1)
            flush(pending_new, int(m.group(2)) - 1)
            old_no, new_no = int(m.group(1)), int(m.group(2))
            out.append(line)
        elif line.startswith("+") and not line.startswith("+++"):
            out.append(line)
            flush(pending_new, new_no)
            new_no += 1
        elif line.startswith("-") and not line.startswith("---"):
            out.append(line)
            flush(pending_old, old_no)
            old_no += 1
        elif line.startswith(" "):
            out.append(line)
            flush(pending_old, old_no)
            flush(pending_new, new_no)
            old_no += 1
            new_no += 1
        else:
            out.append(line)
    flush(pending_old, 1 << 62)
    flush(pending_new, 1 << 62)
    return "\n".join(out)


_DOC_LINE_RE = re.compile(r'^\s+(doc-\d+):\s*"([^"]*)"\s*$')
_PLAID_N_RE = re.compile(r'^\s+plaid-(\d+):\s*"([^"]*)"\s*$')


def _plaid_lines(value) -> list[str] | None:
    """Normalize a plaid_lines argument: the entry's Plaid
    transactions, kept as the whole lines from the Plaid
    transactions list, one per transaction (Marvin,
    2026-11-30). None passes through (keep the block's own
    lines); a string is split on newlines; a list is taken
    as-is. Each line is stripped, and a double quote becomes
    a single quote -- the line is written inside a quoted
    metadata value."""
    if value is None:
        return None
    raw = value.split("\n") if isinstance(value, str) else list(value)
    return [
        str(line).strip().replace('"', "'")
        for line in raw
        if str(line).strip()
    ]


def _plaid_block_lines(lines_list: list[str]) -> list[str]:
    """The metadata lines for a list of Plaid transaction
    lines: plaid-1, plaid-2, ... in order."""
    return [
        f'  plaid-{i}: "{line}"'
        for i, line in enumerate(lines_list, 1)
    ]
_META_LINE_RE = re.compile(r"^\s+[a-z][\w.-]*:")
_POSTING_RE = re.compile(
    r"^\s+(\S+)\s+(-?[\d,]+(?:\.\d+)?)\s*([A-Za-z]+)?\s*$"
)


def _parse_entry_block(block: str) -> dict:
    """Parse one transaction block into the parts the entry
    editor works with: header fields (the first quoted string is
    the payee, the second the narration, as everywhere in the
    picker), any trailing header suffix (tags, links, comments)
    kept verbatim, doc-n lines, other metadata lines kept
    verbatim, and the postings -- a balanced two-posting pair
    (mode "pair", with the from/to accounts, the amount, and
    which posting came first), no postings ("none"), or anything
    else kept verbatim ("raw")."""
    from decimal import Decimal

    lines = block.split("\n")
    m = _TXN_RE.match(lines[0])
    if not m:
        raise BranchError("not a transaction entry")
    docs: list[dict] = []
    other_meta: list[str] = []
    postings_raw: list[str] = []
    plaid_lines: list[str] = []
    for line in lines[1:]:
        dm = _DOC_LINE_RE.match(line)
        pm2 = _PLAID_N_RE.match(line)
        if dm:
            docs.append({"key": dm.group(1), "value": dm.group(2)})
        elif pm2:
            # The entry's Plaid transactions (Marvin,
            # 2026-11-30): whole lines from the Plaid
            # transactions list, one plaid-n line each -- a
            # dedicated part, not other_meta, so the editor
            # can show and change them; the build renumbers
            # and writes them back after the doc lines.
            plaid_lines.append(pm2.group(2))
        elif _META_LINE_RE.match(line):
            other_meta.append(line)
        elif line.strip():
            postings_raw.append(line)
    parsed = []
    for line in postings_raw:
        pm = _POSTING_RE.match(line)
        if pm is None:
            parsed.append(None)
            continue
        try:
            amount = Decimal(pm.group(2).replace(",", ""))
        except Exception:
            parsed.append(None)
            continue
        parsed.append(
            {
                "account": pm.group(1),
                "amount": amount,
                "currency": pm.group(3) or "USD",
            }
        )
    mode = "raw"
    from_account = to_account = ""
    amount_text = ""
    first = None
    if not postings_raw:
        mode = "none"
    elif (
        len(parsed) == 2
        and all(p is not None for p in parsed)
        and parsed[0]["currency"] == parsed[1]["currency"]
        and parsed[0]["amount"] + parsed[1]["amount"] == 0
        and parsed[0]["amount"] != 0
    ):
        mode = "pair"
        neg, pos = (
            (parsed[0], parsed[1])
            if parsed[0]["amount"] < 0
            else (parsed[1], parsed[0])
        )
        from_account, to_account = neg["account"], pos["account"]
        amount_text = f"{abs(neg['amount']):.2f}"
        first = "from" if parsed[0]["amount"] < 0 else "to"
    # The postings as an editable list of signed amounts, in
    # written order: always for "pair" and "none"; for "raw"
    # only when every posting line is a plain account + amount
    # in USD, so the editor can offer them as parts and the
    # save can regenerate them. Anything else stays verbatim
    # (postings None).
    postings: list[dict] | None = None
    if mode == "none":
        postings = []
    elif mode == "pair":
        postings = [
            {
                "account": p["account"],
                "amount": f"{p['amount']:.2f}" if p["amount"] else "0.00",
            }
            for p in parsed
            if p is not None
        ]
    elif all(p is not None for p in parsed) and all(
        p["currency"] == "USD" for p in parsed if p is not None
    ):
        postings = [
            {
                "account": p["account"],
                "amount": f"{p['amount']:.2f}" if p["amount"] else "0.00",
            }
            for p in parsed
            if p is not None
        ]
    return {
        "date": m.group(1),
        "flag": m.group(2),
        "payee": m.group(3),
        "narration": m.group(4) or "",
        "suffix": lines[0][m.end():],
        "docs": docs,
        "plaid_lines": plaid_lines,
        "other_meta": other_meta,
        "posting_mode": mode,
        "from_account": from_account,
        "to_account": to_account,
        "amount": amount_text,
        "first_posting": first,
        "raw_postings": postings_raw,
        "postings": postings,
    }


def _parse_open_block(block: str) -> dict:
    """Parse one open directive into the parts the entry
    editor works with: the date, the account, the currency
    (empty when the directive names none), any trailing header
    suffix (a booking method, a comment) kept verbatim, doc-n
    lines, and any other indented lines kept verbatim."""
    lines = block.split("\n")
    m = _OPEN_RE.match(lines[0])
    if not m:
        raise BranchError("not an open directive")
    docs: list[dict] = []
    other_meta: list[str] = []
    for line in lines[1:]:
        dm = _DOC_LINE_RE.match(line)
        if dm:
            docs.append({"key": dm.group(1), "value": dm.group(2)})
        elif line.strip():
            other_meta.append(line)
    return {
        "date": m.group(1),
        "account": m.group(2),
        "currency": m.group(3) or "",
        "suffix": lines[0][m.end():],
        "docs": docs,
        "other_meta": other_meta,
    }


def entry_get(repo: Path, path: str, entry_id: str, staged: bool) -> dict:
    """One changed transaction entry's parts, for the entry
    editor: the parsed block of the layer's current side, with
    each doc value resolved to its file (or None) and its
    written style (filename only, or the full path)."""
    if not path.endswith(".bean"):
        raise BranchError(f"not a bean file: {path}")
    entry, _base, _cur = _layer_entry(repo, path, entry_id, staged)
    if entry["change"] == "removed":
        raise BranchError("a removed entry has nothing to edit")
    changed = {c["path"] for c in changed_files(repo)} | {
        c["path"] for c in staged_files(repo)
    }
    docs = [
        {
            "value": doc["value"],
            "path": _resolve_doc(repo, path, doc["value"], changed),
            "style": "full" if doc["value"].startswith("/") else "name",
        }
        for doc in entry["docs"]
    ]
    if entry["kind"] == "open":
        parts = _parse_open_block(entry["work"]["text"])
        return {
            "path": path,
            "staged": staged,
            "book": Path(path).name[:2],
            "kind": "open",
            "start_line": entry["work"]["start"] + 1,
            "end_line": entry["work"]["end"],
            "original_block": entry["work"]["text"],
            **parts,
            "docs": docs,
        }
    if entry["kind"] != "transaction":
        raise BranchError("only transaction entries can be edited")
    parts = _parse_entry_block(entry["work"]["text"])
    return {
        "path": path,
        "staged": staged,
        "book": Path(path).name[:2],
        "kind": "transaction",
        # The entry's lines in the layer's current text (1-based,
        # inclusive): the editor remembers them and the save
        # overwrites exactly those lines.
        "start_line": entry["work"]["start"] + 1,
        "end_line": entry["work"]["end"],
        "original_block": entry["work"]["text"],
        **parts,
        "docs": docs,
    }


def _build_entry_block(
    block_text: str,
    *,
    date: str,
    payee: str,
    narrative: str,
    amount: str,
    from_account: str,
    to_account: str,
    docs: list[dict],
    postings: list[dict] | None,
    book: str,
    doc_ok,
    plaid_lines=None,
) -> str:
    """Regenerate one transaction entry's block from the
    editor's parts: header, doc lines renumbered doc-1.., the
    entry's other metadata, and its postings (the editor's list
    as given, the raw postings verbatim, or a balanced pair from
    the amount and the two accounts). Shared by entry_edit and
    its stash sibling; doc_ok(path) says whether a document
    file the editor names may back a doc line (a working-tree
    file for a layer edit, a working-tree or stash file for a
    stash edit). The narrative is written exactly as entered:
    spacing a narrative is the editor's buttons' job, never
    the save's."""
    from decimal import Decimal
    from decimal import InvalidOperation

    parts = _parse_entry_block(block_text)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date or ""):
        raise BranchError("a date (YYYY-MM-DD) is required")
    payee = _squash(payee or "")
    # The narrative is written exactly as entered: spacing a
    # narrative is the editor's buttons' job, never the save's.
    entry_narrative = (narrative or "").strip()
    esc = lambda s: s.replace("\\", "\\\\").replace('"', '\\"')
    header = f'{date} {parts["flag"]} "{esc(payee)}"'
    if entry_narrative:
        header += f' "{esc(entry_narrative)}"'
    header += parts["suffix"]
    lines = [header]
    for i, doc in enumerate(docs, 1):
        doc_path = str(doc.get("path") or "")
        if doc_path:
            if not doc_path.startswith("f/") or not doc_ok(doc_path):
                raise BranchError(f"no such document file: {doc_path}")
            if doc.get("style") == "name":
                if str(Path(doc_path).parent) != f"f/{book}/{payee}":
                    raise BranchError(
                        "filename only needs the file in the "
                        f"payee's folder (f/{book}/{payee}/): "
                        f"{doc_path}"
                    )
                value = Path(doc_path).name
            else:
                value = "/" + doc_path[len("f/"):]
        else:
            value = str(doc.get("value") or "")
            if not value:
                raise BranchError("a document needs a file or a value")
        lines.append(f'  doc-{i}: "{value}"')
    # The Plaid metadata lines sit after the doc lines
    # and before the postings (Marvin, 2026-11-30): one
    # plaid-n line per transaction the entry accounts for,
    # each holding the whole line from the Plaid
    # transactions list, so the entry carries the full
    # detail to reference. None keeps the block's own
    # lines; a given value replaces them (empty drops
    # them).
    raw_plaid = (
        parts["plaid_lines"]
        if plaid_lines is None
        else _plaid_lines(plaid_lines)
    )
    lines.extend(_plaid_block_lines(raw_plaid or []))
    lines.extend(parts["other_meta"])
    if postings is not None:
        # The editor's posting list, written as given (the
        # editor flags an out-of-balance set in red; the save
        # does not refuse it, so an entry can be fixed up over
        # more than one save).
        for posting in postings:
            account = str(posting.get("account") or "").strip()
            if not account:
                raise BranchError("a posting needs an account")
            try:
                value = Decimal(str(posting.get("amount")))
            except (InvalidOperation, ValueError):
                raise BranchError(
                    "a posting amount is not a number"
                ) from None
            lines.append(_posting_line(account, f"{value:.2f}"))
    elif parts["posting_mode"] == "raw":
        lines.extend(parts["raw_postings"])
    else:
        from_account = (from_account or "").strip()
        to_account = (to_account or "").strip()
        if bool(from_account) != bool(to_account):
            raise BranchError("give both accounts, or neither")
        if from_account:
            try:
                value = Decimal(str(amount))
            except (InvalidOperation, ValueError):
                raise BranchError("an amount is required") from None
            if value == 0:
                raise BranchError("the amount must not be zero")
            amount_text = f"{abs(value):.2f}"
            pair = [
                _posting_line(from_account, f"-{amount_text}"),
                _posting_line(to_account, amount_text),
            ]
            if parts["first_posting"] == "to":
                pair.reverse()
            lines.extend(pair)
    return "\n".join(lines)

def entry_edit(
    repo: Path,
    path: str,
    entry_id: str,
    staged: bool,
    *,
    date: str,
    payee: str,
    narrative: str,
    amount: str,
    from_account: str,
    to_account: str,
    docs: list[dict],
    start_line: int = 0,
    end_line: int = 0,
    original_block: str = "",
    postings: list[dict] | None = None,
    plaid_lines=None,
) -> dict:
    """Rewrite one changed transaction entry in place, in the
    layer the edit came from (the unstaged layer writes the
    working file; the staged layer writes the index and mirrors
    the same block change into the working file, so fava sees
    staged edits too). The entry is addressed
    by the line numbers it was loaded from (start_line/end_line,
    1-based and inclusive, with original_block as a guard: the
    save refuses when the lines no longer hold that entry), or
    by entry_id when no lines are given. The entry's flag,
    header suffix and non-doc metadata are preserved; postings
    are regenerated as a balanced pair unless the entry's
    postings are not a pair, in which case they are preserved
    verbatim. Document files are not moved or renamed -- a doc's
    style only changes how its reference is written, and
    filename-only requires the file to sit in the (new) payee's
    folder, as in CreateEntry."""
    from decimal import Decimal
    from decimal import InvalidOperation

    if not path.endswith(".bean"):
        raise BranchError(f"not a bean file: {path}")
    if merge_in_progress(repo):
        raise BranchError("a merge is in progress; resolve it first")
    if start_line and end_line:
        _base_text, cur_text = _layer_texts(repo, path, staged)
        cur_lines = cur_text.split("\n")
        if not (1 <= start_line <= end_line <= len(cur_lines)):
            raise BranchError(
                "the entry's lines are out of range; reload the entry"
            )
        block_text = "\n".join(cur_lines[start_line - 1:end_line])
        if original_block and block_text != original_block:
            raise BranchError(
                "the entry has changed since it was loaded; "
                "reload the entry"
            )
        work_start, work_end = start_line - 1, end_line
    else:
        entry, _base, cur_text = _layer_entry(
            repo, path, entry_id, staged
        )
        if entry["kind"] != "transaction":
            raise BranchError("only transaction entries can be edited")
        if entry["change"] == "removed":
            raise BranchError("a removed entry cannot be edited")
        block_text = entry["work"]["text"]
        work_start, work_end = entry["work"]["start"], entry["work"]["end"]
    new_block = _build_entry_block(
        block_text,
        date=date,
        payee=payee,
        narrative=narrative,
        amount=amount,
        from_account=from_account,
        to_account=to_account,
        docs=docs,
        postings=postings,
        book=Path(path).name[:2],
        doc_ok=lambda p: (repo / p).is_file(),
        plaid_lines=plaid_lines,
    )
    cur_lines = cur_text.split("\n")
    new_text = "\n".join(
        cur_lines[:work_start]
        + new_block.split("\n")
        + cur_lines[work_end:]
    )
    if staged:
        _write_staged_edit(
            repo, path, new_text, replace=(block_text, new_block)
        )
    else:
        _write_layer(repo, path, staged, new_text)
    return {"path": path, "block": new_block}


ACCOUNT_ROOTS = ("Assets", "Expenses", "Income", "Liabilities", "Equity")
_ACCOUNT_SEGMENT_RE = re.compile(r"^[A-Z0-9][A-Za-z0-9-]*$")


def open_edit(
    repo: Path,
    path: str,
    entry_id: str,
    staged: bool,
    *,
    date: str,
    account: str,
    currency: str,
    docs: list[dict],
    start_line: int = 0,
    end_line: int = 0,
    original_block: str = "",
) -> dict:
    """Rewrite one changed open directive in place, in the
    layer the edit came from -- entry_edit's sibling for
    account definitions. The account is a root (Assets,
    Expenses, Income, Liabilities, Equity) plus at least one
    subaccount segment; the currency is a single token, or
    empty for no currency. The header suffix and non-doc
    metadata lines are preserved; doc lines are renumbered
    doc-1.., a file-backed doc written filename-only or as
    the full path per its style, a value doc verbatim."""
    if not path.endswith(".bean"):
        raise BranchError(f"not a bean file: {path}")
    if merge_in_progress(repo):
        raise BranchError("a merge is in progress; resolve it first")
    if start_line and end_line:
        _base_text, cur_text = _layer_texts(repo, path, staged)
        cur_lines = cur_text.split("\n")
        if not (1 <= start_line <= end_line <= len(cur_lines)):
            raise BranchError(
                "the entry's lines are out of range; reload the entry"
            )
        block_text = "\n".join(cur_lines[start_line - 1:end_line])
        if original_block and block_text != original_block:
            raise BranchError(
                "the entry has changed since it was loaded; "
                "reload the entry"
            )
        work_start, work_end = start_line - 1, end_line
    else:
        entry, _base, cur_text = _layer_entry(
            repo, path, entry_id, staged
        )
        if entry["kind"] != "open":
            raise BranchError("only open directives are edited here")
        if entry["change"] == "removed":
            raise BranchError("a removed entry cannot be edited")
        block_text = entry["work"]["text"]
        work_start, work_end = entry["work"]["start"], entry["work"]["end"]
    parts = _parse_open_block(block_text)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date or ""):
        raise BranchError("a date (YYYY-MM-DD) is required")
    segments = (account or "").strip().split(":")
    if segments[0] not in ACCOUNT_ROOTS:
        raise BranchError(
            "the account must start with one of: "
            + ", ".join(ACCOUNT_ROOTS)
        )
    if len(segments) < 2 or any(
        not _ACCOUNT_SEGMENT_RE.match(seg) for seg in segments
    ):
        raise BranchError(
            "the account needs a subaccount after the root, "
            "each part starting with a capital letter or a digit"
        )
    account = ":".join(segments)
    currency = (currency or "").strip()
    if currency and not re.fullmatch(r"\S+", currency):
        raise BranchError("the currency must be a single token")
    header = f"{date} open {account}"
    if currency:
        header += f" {currency}"
    header += parts["suffix"]
    lines = [header]
    for i, doc in enumerate(docs, 1):
        doc_path = str(doc.get("path") or "")
        if doc_path:
            if not doc_path.startswith("f/") or not (
                repo / doc_path
            ).is_file():
                raise BranchError(f"no such document file: {doc_path}")
            if doc.get("style") == "name":
                value = Path(doc_path).name
            else:
                value = "/" + doc_path[len("f/"):]
        else:
            value = str(doc.get("value") or "")
            if not value:
                raise BranchError("a document needs a file or a value")
        lines.append(f'  doc-{i}: "{value}"')
    lines.extend(parts["other_meta"])
    new_block = "\n".join(lines)
    cur_lines = cur_text.split("\n")
    new_text = "\n".join(
        cur_lines[:work_start]
        + new_block.split("\n")
        + cur_lines[work_end:]
    )
    if staged:
        _write_staged_edit(
            repo, path, new_text, replace=(block_text, new_block)
        )
    else:
        _write_layer(repo, path, staged, new_text)
    return {"path": path, "block": new_block}


def entry_stage(repo: Path, path: str, entry_id: str) -> dict:
    """Stage one changed entry of the unstaged layer: apply
    just that entry's change to the index, leaving the file's
    other entries unstaged and the working file itself
    untouched (Marvin, 2026-11-30: a stage button beside edit
    and undo in the bean diff). The mirror image of
    entry_undo's removed/added/modified splices, run from the
    worktree side into the index."""
    if not path.endswith(".bean"):
        raise BranchError(f"not a bean file: {path}")
    if merge_in_progress(repo):
        raise BranchError("a merge is in progress; resolve it first")
    entry, base_text, cur_text = _layer_entry(repo, path, entry_id, False)
    base_lines = base_text.split("\n")
    if entry["change"] == "modified":
        hb, wb = entry["head"], entry["work"]
        new_text = "\n".join(
            base_lines[: hb["start"]]
            + wb["text"].split("\n")
            + base_lines[hb["end"]:]
        )
        if (
            entry["base_index"] == len(_split_blocks(base_text)) - 1
            and entry["cur_index"] == len(_split_blocks(cur_text)) - 1
        ):
            # The entry is the file's last block on both sides:
            # the staged text takes the working file's
            # end-of-file newline state with it.
            new_text = _match_ending(new_text, cur_text)
        elif base_text.endswith("\n") and new_text and not new_text.endswith("\n"):
            new_text += "\n"
    elif entry["change"] == "added":
        block_lines = entry["work"]["text"].split("\n")
        anchor = entry["anchor"]
        if anchor is not None:
            new_lines = (
                base_lines[:anchor] + block_lines + [""] + base_lines[anchor:]
            )
        elif not base_text:
            new_lines = block_lines + [""]
        elif base_lines[-1] == "":
            trimmed = base_lines[:-1]
            sep = [] if (trimmed and not trimmed[-1].strip()) else [""]
            new_lines = trimmed + sep + block_lines + [""]
        else:
            new_lines = base_lines + [""] + block_lines
        new_text = "\n".join(new_lines)
    else:  # removed: take the block out of the index
        hb = entry["head"]
        end, start = hb["end"], hb["start"]
        if end < len(base_lines) and not base_lines[end].strip():
            end += 1  # take the blank separator after the block too
        elif start > 0 and not base_lines[start - 1].strip():
            start -= 1  # last block: take the separator before it
        new_text = "\n".join(base_lines[:start] + base_lines[end:])
        if base_text.endswith("\n") and new_text and not new_text.endswith("\n"):
            new_text += "\n"
    _write_layer(repo, path, True, new_text)
    return {"path": path, "staged_entry": entry["id"]}


def entry_undo(repo: Path, path: str, entry_id: str, staged: bool) -> dict:
    """Reverse one changed entry's change within its layer:
    an added entry is taken out, a changed entry goes back to
    the layer base's text, a removed entry is put back. Works
    on any block kind (an added open directive, say), not just
    transactions. The layer's other entries are untouched."""
    if not path.endswith(".bean"):
        raise BranchError(f"not a bean file: {path}")
    if merge_in_progress(repo):
        raise BranchError("a merge is in progress; resolve it first")
    entry, base_text, cur_text = _layer_entry(repo, path, entry_id, staged)
    cur_lines = cur_text.split("\n")
    if entry["change"] == "modified":
        hb = entry["head"]
        wb = entry["work"]
        new_lines = (
            cur_lines[: wb["start"]]
            + hb["text"].split("\n")
            + cur_lines[wb["end"]:]
        )
    elif entry["change"] == "added":
        wb = entry["work"]
        end, start = wb["end"], wb["start"]
        if end < len(cur_lines) and not cur_lines[end].strip():
            end += 1  # take the blank separator after the block too
        elif start > 0 and not cur_lines[start - 1].strip():
            start -= 1  # last block: take the separator before it
        new_lines = cur_lines[:start] + cur_lines[end:]
    else:  # removed: put the base block back where it belongs
        block_lines = entry["head"]["text"].split("\n")
        cur_blocks = _split_blocks(cur_text)
        at = entry["cur_insert_at"]
        if at is not None and at < len(cur_blocks):
            line = cur_blocks[at]["start"]
            new_lines = cur_lines[:line] + block_lines + [""] + cur_lines[line:]
        elif not cur_text:
            new_lines = block_lines + [""]
        elif cur_lines[-1] == "":
            base = cur_lines[:-1]
            sep = [] if (base and not base[-1].strip()) else [""]
            new_lines = base + sep + block_lines + [""]
        else:
            new_lines = cur_lines + [""] + block_lines
    new_text = "\n".join(new_lines)
    if (
        entry["change"] == "modified"
        and entry["cur_index"] == len(_split_blocks(cur_text)) - 1
    ):
        # The undone entry is the layer's last block: restore
        # the base's end-of-file newline state with it -- when
        # the two block texts are equal, that newline is the
        # entry's whole change.
        new_text = _match_ending(new_text, base_text)
    elif cur_text.endswith("\n") and new_text and not new_text.endswith("\n"):
        new_text += "\n"
    if staged:
        if entry["change"] == "modified":
            _write_staged_edit(
                repo,
                path,
                new_text,
                replace=(entry["work"]["text"], entry["head"]["text"]),
            )
        elif entry["change"] == "added":
            _write_staged_edit(
                repo, path, new_text, remove=entry["work"]["text"]
            )
        else:  # removed: mirror the insertion at the same place
            cur_blocks = _split_blocks(cur_text)
            at = entry["cur_insert_at"]
            if at is not None and at < len(cur_blocks) and at >= 1:
                ins = (entry["head"]["text"], cur_blocks[at - 1]["text"], "after")
            elif at is not None and at < len(cur_blocks):
                ins = (entry["head"]["text"], None, "first")
            else:
                ins = (entry["head"]["text"], None, "append")
            _write_staged_edit(repo, path, new_text, insert=ins)
    else:
        _write_layer(repo, path, staged, new_text)
    return {"path": path, "change": entry["change"]}


def entry_candidates(repo: Path) -> list[dict]:
    """The changed transaction entries a document can be added
    to: every added or modified transaction in the staged and
    unstaged layers of the changed bean files, identified by
    its date, payee and narrative."""
    staged_paths = {c["path"] for c in staged_files(repo)}
    unstaged_paths = {c["path"] for c in uncommitted_files(repo)}
    found: list[dict] = []
    for path in sorted(staged_paths | unstaged_paths):
        if not path.endswith(".bean"):
            continue
        for staged in (True, False):
            if staged and path not in staged_paths:
                continue
            if not staged and path not in unstaged_paths:
                continue
            base_text, cur_text = _layer_texts(repo, path, staged)
            for entry in _block_diff(repo, path, base_text, cur_text):
                if entry["kind"] != "transaction":
                    continue
                if entry["change"] == "removed":
                    continue
                parts = _parse_entry_block(entry["work"]["text"])
                found.append(
                    {
                        "bean_path": path,
                        "staged": staged,
                        "entry_id": entry["id"],
                        "date": parts["date"],
                        "payee": parts["payee"],
                        "narrative": parts["narration"],
                    }
                )
    return found


def entry_add_doc(
    repo: Path, path: str, entry_id: str, staged: bool, doc_path: str
) -> dict:
    """Append a document to one changed entry, as its next
    doc-n line, right after the entry's last doc line (or its
    header, when it has none). The reference is written
    filename-only when the file sits in the entry payee's
    folder, else as the full path -- the same rule the entry
    editor uses. A staged add is mirrored into the working
    file, like the other staged entry edits."""
    if not path.endswith(".bean"):
        raise BranchError(f"not a bean file: {path}")
    if doc_path.endswith(".bean"):
        raise BranchError("a bean file cannot be a document")
    if not doc_path.startswith("f/"):
        raise BranchError("the document is not filed under f/ yet")
    if merge_in_progress(repo):
        raise BranchError("a merge is in progress; resolve it first")
    known = (
        {c["path"] for c in changed_files(repo)}
        | {c["path"] for c in staged_files(repo)}
        | {c["path"] for c in uncommitted_files(repo)}
    )
    if doc_path not in known:
        raise BranchError(f"not a changed file: {doc_path}")
    entry, _base, cur_text = _layer_entry(repo, path, entry_id, staged)
    if entry["kind"] != "transaction":
        raise BranchError("only transaction entries take documents")
    if entry["change"] == "removed":
        raise BranchError("a removed entry takes no documents")
    changed = {c["path"] for c in changed_files(repo)} | {
        c["path"] for c in staged_files(repo)
    }
    for doc in entry["docs"]:
        if _resolve_doc(repo, path, doc["value"], changed) == doc_path:
            raise BranchError("that file is already a document of the entry")
    parts = _parse_entry_block(entry["work"]["text"])
    book = Path(path).name[:2]
    folder, _, basename = doc_path.rpartition("/")
    if folder == f"f/{book}/{parts['payee']}":
        value = basename
    else:
        value = "/" + doc_path[2:]
    block = entry["work"]["text"]
    block_lines = block.split("\n")
    numbers: list[int] = []
    last_doc = 0
    for idx, line in enumerate(block_lines):
        match = _DOC_LINE_RE.match(line)
        if match:
            numbers.append(int(match.group(1).split("-")[1]))
            last_doc = idx
    block_lines.insert(
        last_doc + 1, f'  doc-{max(numbers, default=0) + 1}: "{value}"'
    )
    new_block = "\n".join(block_lines)
    work = entry["work"]
    cur_lines = cur_text.split("\n")
    new_text = "\n".join(
        cur_lines[: work["start"]]
        + new_block.split("\n")
        + cur_lines[work["end"]:]
    )
    if cur_text.endswith("\n") and new_text and not new_text.endswith("\n"):
        new_text += "\n"
    if staged:
        _write_staged_edit(repo, path, new_text, replace=(block, new_block))
    else:
        _write_layer(repo, path, staged, new_text)
    return {"path": path, "doc_path": doc_path, "value": value}


# ------------------------------------------------------- create entry


def book_accounts(repo: Path, book: str) -> list[str]:
    """Account names in use in one book, for suggestion lists:
    every account the book opens plus every account appearing in
    a posting. Reads the Accounts file and the two newest year
    files, which is where the live accounts are."""
    bean_dir = repo / "b"
    files: list[Path] = []
    accounts_file = bean_dir / f"{book}Accounts.bean"
    if accounts_file.is_file():
        files.append(accounts_file)
    year_files = sorted(
        (
            p
            for p in bean_dir.glob(f"{book}??.bean")
            if p.name != accounts_file.name
        ),
        reverse=True,
    )
    files.extend(year_files[:2])
    accounts: set[str] = set()
    for bean in files:
        try:
            text = bean.read_text(errors="replace")
        except OSError:
            continue
        accounts.update(
            re.findall(r"(?m)^\d{4}-\d{2}-\d{2}\s+open\s+(\S+)", text)
        )
        accounts.update(
            re.findall(r"(?m)^\s+([A-Z][\w:.-]*)\s+-?[\d]", text)
        )
    return sorted(accounts)


def _posting_line(account: str, signed_amount: str) -> str:
    """One posting line, the amount's digits starting at column
    54 (the books' per-entry alignment)."""
    prefix = f"  {account}"
    start = 53 - (1 if signed_amount.startswith("-") else 0)
    if len(prefix) >= start:
        return f"{prefix}  {signed_amount} USD"
    return prefix + " " * (start - len(prefix)) + signed_amount + " USD"


def create_entry(
    repo: Path,
    paths: list[str],
    book: str,
    date: str,
    amount: str,
    payee: str,
    narrative: str,
    from_account: str,
    to_account: str,
    doc_styles: list[str] | None = None,
    plaid_lines=None,
) -> dict:
    """Create one entry for one or more changed files.

    Each file is first filed under its canonical name for the
    entry (f/<book>/<Payee>/<date>_$<amount>_<Payee>_<Narrative>,
    duplicates numbered 2, 3, ... directly on the stem), then the
    entry is appended to the book's bean file for the entry
    date's year, with the files as doc-1..doc-n in the order
    given. One exception: when the files carry different
    narratives in their own names, each file keeps its own
    narrative in its filed name -- the entry's single narrative
    must not stomp them; a file with no narrative of its own
    takes the entry's. doc_styles, when given, aligns with
    paths: each document reference is written "full"
    ("/<book>/<Payee>/<file>") or "name" (filename only, for a
    file filed in the payee's folder). from_account is charged
    -amount and to_account +amount; give both accounts, or
    neither to create the entry with no postings yet (a scaffold
    to fill in later).
    """
    from decimal import Decimal
    from decimal import InvalidOperation

    paths = list(dict.fromkeys(paths))
    if not paths:
        raise BranchError("no files given")
    if book not in book_names(repo):
        raise BranchError(f"unknown book: {book}")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date or ""):
        raise BranchError("a date (YYYY-MM-DD) is required")
    try:
        value = Decimal(str(amount))
    except (InvalidOperation, ValueError):
        raise BranchError("an amount is required") from None
    if value == 0:
        raise BranchError("the amount must not be zero")
    payee = _squash(payee or "")
    # The entry's narrative is the text exactly as entered;
    # only the filenames take the squashed form.
    entry_narrative = (narrative or "").strip()
    narrative = _squash(narrative or "")
    from_account = (from_account or "").strip()
    to_account = (to_account or "").strip()
    if bool(from_account) != bool(to_account):
        raise BranchError("give both accounts, or neither")
    for path in paths:
        _validate_file_op(repo, path)
    styles = list(doc_styles) if doc_styles else []
    if styles and len(styles) != len(paths):
        raise BranchError("doc styles must match the files")
    for style in styles:
        if style not in ("full", "name"):
            raise BranchError(f"unknown doc style: {style}")
    if "name" in styles and not payee:
        raise BranchError(
            "filename only needs a payee: the file must sit in "
            "the payee's folder"
        )
    bean_name = f"{book}{date[2:4]}.bean"
    bean_path = repo / "b" / bean_name
    if not bean_path.is_file():
        raise BranchError(f"no such bean file: b/{bean_name}")

    amount_text = f"{value:.2f}"
    own_narratives = [
        _squash(_parse_stem(Path(path).stem)["narrative"])
        for path in paths
    ]
    per_file = len({n for n in own_narratives if n}) > 1
    claimed: set[str] = set()
    filed: list[dict] = []
    docs: list[str] = []
    for index, path in enumerate(paths):
        ext = normalize_ext(Path(path).suffix)
        segments = [f"{date}_${amount_text}"]
        if payee:
            segments.append(payee)
        file_narrative = narrative
        if per_file and own_narratives[index]:
            file_narrative = own_narratives[index]
        if file_narrative:
            segments.append(file_narrative)
        folder = f"f/{book}/{payee}/" if payee else f"f/{book}/"
        plain = folder + "_".join(segments) + ext
        if plain == path:
            # Already filed under its canonical name: numbering
            # would take the file's own name as a collision and
            # pointlessly rename it with a 2.
            target = plain
        else:
            target = _numbered_target(repo, plain, claimed)
        claimed.add(target)
        if target != path:
            rename_file(repo, path, target)
        filed.append({"from": path, "to": target})
        style = styles[index] if styles else "full"
        if style == "name":
            docs.append(Path(target).name)
        else:
            docs.append("/" + target[len("f/"):])

    header = f'{date} * "{payee}"'
    if entry_narrative:
        header += f' "{entry_narrative}"'
    lines = [header]
    for i, doc in enumerate(docs, 1):
        lines.append(f'  doc-{i}: "{doc}"')
    lines.extend(
        _plaid_block_lines(_plaid_lines(plaid_lines) or [])
    )
    if from_account:
        lines.append(_posting_line(from_account, f"-{amount_text}"))
        lines.append(_posting_line(to_account, amount_text))
    text = bean_path.read_text()
    if text and not text.endswith("\n"):
        text += "\n"
    if text and not text.endswith("\n\n"):
        text += "\n"
    text += "\n".join(lines) + "\n"
    bean_path.write_text(text)
    return {
        "bean_file": f"b/{bean_name}",
        "entry": "\n".join(lines),
        "filed": filed,
        "docs": docs,
    }


def _ago(ts: int) -> str:
    """A commit timestamp as a relative age, in the wording the
    Task Status page uses."""
    secs = max(0, int(time.time()) - ts)
    if secs < 60:
        return "< 1 minute ago"
    mins = secs // 60
    if mins < 60:
        return f"{mins} minute{'s' if mins != 1 else ''} ago"
    hours = mins // 60
    if hours < 24:
        return f"{hours} hour{'s' if hours != 1 else ''} ago"
    days = hours // 24
    return f"{days} day{'s' if days != 1 else ''} ago"


def branch_commits(repo: Path) -> dict:
    """The current branch's commits that origin/main does not have,
    newest first, each with the files it touched. This is how the
    entry-level commits on a branch are inspected."""
    branch = current_branch(repo)
    out = _git(
        repo,
        "log",
        "--format=%H%x1f%h%x1f%s%x1f%ct",
        "origin/main..HEAD",
    ).stdout
    commits = []
    for line in out.splitlines():
        if not line.strip():
            continue
        full, short, subject, ts = line.split("\x1f")
        files = []
        for entry in _git(
            repo, "show", "--name-status", "--format=", full
        ).stdout.splitlines():
            if not entry.strip():
                continue
            parts = entry.split("\t")
            files.append({"status": parts[0], "path": parts[-1]})
        commits.append(
            {
                "hash": full,
                "short": short,
                "subject": subject,
                "ts": int(ts),
                "ago": _ago(int(ts)),
                "files": files,
            }
        )
    return {"branch": branch, "commits": commits}


def _branch_commit_match(repo: Path, commit: str, path: str) -> dict:
    """The branch-commits entry for one commit and file, or a
    BranchError when the commit is not one of the current
    branch's commits ahead of main, or did not touch the file."""
    data = branch_commits(repo)
    match = next(
        (c for c in data["commits"] if c["hash"] == commit), None
    )
    if match is None:
        raise BranchError(f"not a commit on this branch: {commit}")
    if path not in [f["path"] for f in match["files"]]:
        raise BranchError(f"{path} was not touched by {match['short']}")
    return match


def commit_file_diff(repo: Path, commit: str, path: str) -> dict:
    """The diff one of the current branch's commits made to one
    file, with the file's kind, so the page can render a
    document (pdf/image) from the commit instead of the binary
    diff git reports for it. The commit must be one of the
    branch's commits ahead of main and the path one of the
    files that commit touched."""
    _branch_commit_match(repo, commit, path)
    kind = file_kind(path)
    if kind != "text":
        # No text diff for a document: git may even treat its
        # bytes as text and produce output that is not valid
        # UTF-8. The page renders the document itself from the
        # commit's bytes instead.
        return {"hash": commit, "path": path, "kind": kind, "diff": ""}
    diff = _git(repo, "diff", f"{commit}^", commit, "--", path).stdout
    return {
        "hash": commit,
        "path": path,
        "kind": kind,
        "diff": diff or "(no diff)",
    }


def commit_file_bytes(repo: Path, commit: str, path: str) -> bytes | None:
    """Bytes of one file as one of the branch's commits left
    it, for rendering a document out of a commit. A file the
    commit deleted has no version there, so its parent
    commit's version is served instead. Returns None when
    neither exists."""
    _branch_commit_match(repo, commit, path)
    for ref in (f"{commit}:{path}", f"{commit}^:{path}"):
        res = subprocess.run(
            ["git", "-C", str(repo), "show", ref],
            capture_output=True,
        )
        if res.returncode == 0:
            return res.stdout
    return None


def soft_reset(repo: Path, commit: str) -> dict:
    """Undo the given commit and every commit after it on the
    current branch, keeping their changes as uncommitted (staged)
    changes -- a git reset --soft to the given commit's parent.
    Local only: if the branch was pushed before, the remote keeps
    the old history until the branch is pushed again.

    Main is allowed for commits origin/main does not have yet:
    direct-to-main is the normal path, so un-commiting the tip
    Marvin just landed there is the same operation as on a
    branch. Pushed main history is never rewritten -- main
    cannot be force-pushed -- so on main the remote refs are
    fetched first (a stale origin/main must not make a pushed
    commit look unpushed) and the commit must still be ahead
    of origin/main afterwards."""
    if merge_in_progress(repo):
        raise BranchError(
            "a merge is in progress with unresolved conflicts: "
            + ", ".join(conflicted_files(repo))
        )
    branch = current_branch(repo)
    if branch == MAIN:
        fetch(repo)
    data = branch_commits(repo)
    idx = next(
        (i for i, c in enumerate(data["commits"]) if c["hash"] == commit),
        None,
    )
    if idx is None:
        if branch == MAIN and _git(
            repo,
            "merge-base",
            "--is-ancestor",
            commit,
            f"origin/{MAIN}",
            check=False,
        ).returncode == 0:
            raise BranchError(
                "that commit is already pushed on origin/main: "
                "pushed main history cannot be soft reset"
            )
        raise BranchError(f"not a commit on this branch: {commit}")
    undone = data["commits"][: idx + 1]
    _git(repo, "reset", "--soft", f"{commit}^")
    return {
        "branch": branch,
        "undone": [c["subject"] for c in undone],
        "head": _git(repo, "rev-parse", "--short", "HEAD").stdout.strip(),
    }


def _git_bytes(repo: Path, *args: str) -> bytes:
    res = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
    )
    if res.returncode != 0:
        raise BranchError(
            f"git {' '.join(args)} failed: "
            f"{res.stderr.decode(errors='replace').strip()}"
        )
    return res.stdout


def _append_plan(repo: Path, parent: str, commit: str, target: str) -> list[dict]:
    """Plan an append-mode move: for every file the commit
    touches, either the whole file to copy over (a file the
    commit adds) or the lines it added, to append to the end
    of the target branch's version. Anything the append
    cannot represent -- a deleted or renamed file, a modified
    binary file, an added file that already exists on the
    target with different content, a modified file the target
    no longer has -- refuses the move before anything moves.
    """
    out = _git(
        repo, "diff", "--name-status", "-z", parent, commit
    ).stdout
    tokens = [t for t in out.split("\0") if t]
    changes: list[tuple[str, str]] = []
    i = 0
    while i < len(tokens):
        status = tokens[i]
        path = tokens[i + 1]
        i += 2
        if status.startswith(("R", "C")):
            i += 1  # a rename/copy names a second path
        changes.append((status, path))
    plan: list[dict] = []
    for status, path in changes:
        if status.startswith(("D", "R", "C", "T")):
            raise BranchError(
                f"append mode cannot move a commit that deletes "
                f"or renames files ({path}); nothing was moved"
            )
        numstat = _git(
            repo, "diff", "--numstat", parent, commit, "--", path
        ).stdout
        binary = numstat.startswith("-\t-")
        if status == "A":
            content = _git_bytes(repo, "show", f"{commit}:{path}")
            existing = subprocess.run(
                ["git", "-C", str(repo), "show", f"{target}:{path}"],
                capture_output=True,
            )
            if existing.returncode == 0:
                if existing.stdout == content:
                    continue
                raise BranchError(
                    f"{path} already exists on {target} with "
                    f"different content; nothing was moved"
                )
            plan.append({"path": path, "content": content})
        elif status == "M":
            if binary:
                raise BranchError(
                    f"append mode cannot move a change to the "
                    f"binary file {path}; nothing was moved"
                )
            if (
                _git(
                    repo, "cat-file", "-e", f"{target}:{path}",
                    check=False,
                ).returncode
                != 0
            ):
                raise BranchError(
                    f"{path} does not exist on {target}; "
                    f"nothing was moved"
                )
            diff = _git(
                repo, "diff", "--unified=0", parent, commit,
                "--", path,
            ).stdout
            added = [
                line[1:]
                for line in diff.splitlines()
                if line.startswith("+") and not line.startswith("+++")
            ]
            plan.append({"path": path, "added": added})
        else:
            raise BranchError(
                f"append mode cannot move this change ({status} "
                f"{path}); nothing was moved"
            )
    return plan


def _apply_append_plan(repo: Path, plan: list[dict]) -> None:
    """Write an append plan into the working tree and stage it."""
    for item in plan:
        dest = repo / item["path"]
        if "content" in item:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(item["content"])
        else:
            added = item["added"]
            if not added:
                continue
            text = dest.read_text(encoding="utf-8")
            if text and not text.endswith("\n"):
                text += "\n"
            if text:
                last = text.rstrip("\n").split("\n")[-1]
                if last.strip() and added[0].strip():
                    text += "\n"
            text += "\n".join(added) + "\n"
            dest.write_text(text, encoding="utf-8")
        _git(repo, "add", "--", item["path"])


def move_tip_commit(
    repo: Path, commit: str, target: str, mode: str = "pick"
) -> dict:
    """Move the current branch's tip commit to another branch.

    The commit's changes land on the target branch as staged
    changes, so they can be modified before being committed
    there, and the commit is removed from the source branch.
    Everything is local -- neither branch is pushed. The move
    ends with the target branch checked out.

    In "pick" mode the change is a cherry-pick that does not
    commit; when it does not apply cleanly, the cherry-pick
    is abandoned and nothing is moved. In "append" mode no
    merge is attempted: the lines the commit added are
    appended to the ends of the target's files, and files the
    commit added are copied over -- the way to move an entry
    whose insertion point differs between the branches.

    The target may be ``CREATE_SENTINEL``: a new ``b<N>``
    branch is created from main's tip and the commit is moved
    onto it.
    """
    if mode not in ("pick", "append"):
        raise BranchError(f"unknown move mode: {mode}")
    if merge_in_progress(repo):
        raise BranchError(
            "a merge is in progress with unresolved conflicts: "
            + ", ".join(conflicted_files(repo))
        )
    source = current_branch(repo)
    if target == source:
        raise BranchError("the target is the current branch")
    if target == MAIN:
        raise BranchError("a commit cannot be moved to main")
    if target != CREATE_SENTINEL and target not in local_branches(repo):
        raise BranchError(f"no such branch: {target}")
    if _ref(repo, "HEAD") != _ref(repo, commit):
        raise BranchError("only the branch's tip commit can be moved")
    if (
        _git(
            repo, "merge-base", "--is-ancestor", commit, MAIN,
            check=False,
        ).returncode
        == 0
    ):
        raise BranchError("the tip commit is already on main")
    parents = _git(
        repo, "rev-list", "--parents", "-n", "1", commit
    ).stdout.split()
    if len(parents) != 2:
        raise BranchError("a merge commit cannot be moved")
    parent = parents[1]
    dirty = _git(
        repo, "status", "--porcelain", "--untracked-files=no"
    ).stdout.strip()
    if dirty:
        raise BranchError(
            "the working tree has uncommitted changes; "
            "commit them first"
        )
    subject = _git(
        repo, "log", "-1", "--format=%s", commit
    ).stdout.strip()
    if target == CREATE_SENTINEL:
        fetch(repo)
        target = f"b{next_number(repo)}"
        if target in local_branches(repo):
            raise BranchError(f"local branch {target} already exists")
        _git(repo, "branch", target, f"origin/{MAIN}")
    plan = (
        _append_plan(repo, parent, commit, target)
        if mode == "append"
        else None
    )
    _git(repo, "checkout", target)
    if plan is not None:
        try:
            _apply_append_plan(repo, plan)
        except BranchError:
            _git(repo, "reset", "--hard", "HEAD", check=False)
            _git(repo, "checkout", source, check=False)
            raise
    else:
        picked = _git(
            repo, "cherry-pick", "--no-commit", commit, check=False
        )
        if picked.returncode != 0:
            conflicts = conflicted_files(repo)
            _git(repo, "cherry-pick", "--abort", check=False)
            _git(repo, "reset", "--hard", "HEAD", check=False)
            pick_head = _git_dir(repo) / "CHERRY_PICK_HEAD"
            if pick_head.exists():
                pick_head.unlink()
            _git(repo, "checkout", source, check=False)
            detail = (
                "conflicts in " + ", ".join(conflicts)
                if conflicts
                else picked.stderr.strip()
            )
            raise BranchError(
                f"the commit does not apply cleanly to {target} "
                f"({detail}); nothing was moved"
            )
    staged = [
        p
        for p in _git(
            repo, "diff", "--cached", "--name-only"
        ).stdout.splitlines()
        if p
    ]
    _git(repo, "update-ref", f"refs/heads/{source}", parent)
    return {
        "source": source,
        "target": target,
        "mode": mode,
        "commit": _git(
            repo, "rev-parse", "--short", commit
        ).stdout.strip(),
        "subject": subject,
        "staged": staged,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="nest.core")
    parser.add_argument("--repo", type=Path, default=DEFAULT_REPO)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("current")
    sub.add_parser("branches")
    sub.add_parser("next-number")
    sub.add_parser("create")
    sub.add_parser("push")
    switch = sub.add_parser("switch")
    switch.add_argument("name")
    delete = sub.add_parser("delete")
    delete.add_argument("name")
    sub.add_parser("changes")
    sub.add_parser("uncommitted")
    sub.add_parser("commits")
    commit_diff = sub.add_parser("commit-diff")
    commit_diff.add_argument("hash")
    commit_diff.add_argument("path")
    soft_reset_parser = sub.add_parser("soft-reset")
    soft_reset_parser.add_argument("hash")
    move_tip_parser = sub.add_parser("move-tip")
    move_tip_parser.add_argument("hash")
    move_tip_parser.add_argument("target")
    move_tip_parser.add_argument("--mode", default="pick")
    diff = sub.add_parser("diff")
    diff.add_argument("path")
    file_delete = sub.add_parser("file-delete")
    file_delete.add_argument("path")
    file_rename = sub.add_parser("file-rename")
    file_rename.add_argument("path")
    file_rename.add_argument("new_path")
    file_move = sub.add_parser("file-move")
    file_move.add_argument("path")
    file_move.add_argument("target")
    file_submit = sub.add_parser("file-submit")
    file_submit.add_argument("path")
    bulk_delete = sub.add_parser("bulk-delete")
    bulk_delete.add_argument("paths", nargs="+")
    bulk_submit = sub.add_parser("bulk-submit")
    bulk_submit.add_argument("paths", nargs="+")
    file_submit_together = sub.add_parser("file-submit-together")
    file_submit_together.add_argument("paths", nargs="+")
    bulk_move = sub.add_parser("bulk-move")
    bulk_move.add_argument("target")
    bulk_move.add_argument("paths", nargs="+")
    bulk_rename_parser = sub.add_parser("bulk-rename")
    bulk_rename_parser.add_argument("book")
    bulk_rename_parser.add_argument("--payee", default="")
    bulk_rename_parser.add_argument("--amount", default="")
    bulk_rename_parser.add_argument("--narrative", default="")
    bulk_rename_parser.add_argument("--date", default="")
    bulk_rename_parser.add_argument("paths", nargs="+")
    create_entry_parser = sub.add_parser("create-entry")
    create_entry_parser.add_argument("--book", required=True)
    create_entry_parser.add_argument("--date", required=True)
    create_entry_parser.add_argument("--amount", required=True)
    create_entry_parser.add_argument("--payee", default="")
    create_entry_parser.add_argument("--narrative", default="")
    create_entry_parser.add_argument("--from-account", default="")
    create_entry_parser.add_argument("--to-account", default="")
    create_entry_parser.add_argument("--doc-styles", default="")
    create_entry_parser.add_argument("paths", nargs="+")
    stage_parser = sub.add_parser("stage")
    stage_parser.add_argument("paths", nargs="+")
    unstage_parser = sub.add_parser("unstage")
    unstage_parser.add_argument("paths", nargs="+")
    sub.add_parser("staged")
    stage_entry_parser = sub.add_parser("stage-entry")
    stage_entry_parser.add_argument("path")
    stage_entry_parser.add_argument("entry_id")
    entry_get_parser = sub.add_parser("entry-get")
    entry_get_parser.add_argument("path")
    entry_get_parser.add_argument("entry_id")
    entry_get_parser.add_argument("--staged", action="store_true")
    entry_edit_parser = sub.add_parser("entry-edit")
    entry_edit_parser.add_argument("path")
    entry_edit_parser.add_argument("entry_id")
    entry_edit_parser.add_argument("--staged", action="store_true")
    entry_edit_parser.add_argument("--date", default="")
    entry_edit_parser.add_argument("--payee", default="")
    entry_edit_parser.add_argument("--narrative", default="")
    entry_edit_parser.add_argument("--amount", default="")
    entry_edit_parser.add_argument("--from-account", default="")
    entry_edit_parser.add_argument("--to-account", default="")
    entry_edit_parser.add_argument("--docs", default="[]")
    entry_edit_parser.add_argument("--postings", default="")
    entry_edit_parser.add_argument("--start-line", type=int, default=0)
    entry_edit_parser.add_argument("--end-line", type=int, default=0)
    entry_undo_parser = sub.add_parser("entry-undo")
    entry_undo_parser.add_argument("path")
    entry_undo_parser.add_argument("entry_id")
    entry_undo_parser.add_argument("--staged", action="store_true")
    open_edit_parser = sub.add_parser("open-edit")
    open_edit_parser.add_argument("path")
    open_edit_parser.add_argument("entry_id")
    open_edit_parser.add_argument("--staged", action="store_true")
    open_edit_parser.add_argument("--date", default="")
    open_edit_parser.add_argument("--account", default="")
    open_edit_parser.add_argument("--currency", default="")
    open_edit_parser.add_argument("--docs", default="[]")
    open_edit_parser.add_argument("--start-line", type=int, default=0)
    open_edit_parser.add_argument("--end-line", type=int, default=0)
    sub.add_parser("entry-candidates")
    entry_add_doc_parser = sub.add_parser("entry-add-doc")
    entry_add_doc_parser.add_argument("path")
    entry_add_doc_parser.add_argument("entry_id")
    entry_add_doc_parser.add_argument("doc_path")
    entry_add_doc_parser.add_argument("--staged", action="store_true")
    commit_staged_parser = sub.add_parser("commit-staged")
    commit_staged_parser.add_argument("--message", default="")
    args = parser.parse_args(argv)

    repo: Path = args.repo
    try:
        if args.command == "current":
            result: object = {
                "branch": current_branch(repo),
                "dirty": is_dirty(repo),
                "merge_in_progress": merge_in_progress(repo),
                "conflicts": conflicted_files(repo) if merge_in_progress(repo) else [],
            }
        elif args.command == "branches":
            result = branch_info(repo)
        elif args.command == "next-number":
            result = {"next_number": next_number(repo)}
        elif args.command == "create":
            result = create_branch(repo)
        elif args.command == "push":
            result = push_branch(repo)
        elif args.command == "switch":
            result = switch_to(repo, args.name)
        elif args.command == "delete":
            result = delete_branch(repo, args.name)
        elif args.command == "changes":
            result = changed_files(repo)
        elif args.command == "uncommitted":
            result = uncommitted_files(repo)
        elif args.command == "commits":
            result = branch_commits(repo)
        elif args.command == "commit-diff":
            print(commit_file_diff(repo, args.hash, args.path)["diff"])
            return 0
        elif args.command == "soft-reset":
            result = soft_reset(repo, args.hash)
        elif args.command == "move-tip":
            result = move_tip_commit(
                repo, args.hash, args.target, args.mode
            )
        elif args.command == "diff":
            print(file_diff(repo, args.path))
            return 0
        elif args.command == "file-delete":
            result = delete_file(repo, args.path)
        elif args.command == "file-rename":
            result = rename_file(repo, args.path, args.new_path)
        elif args.command == "file-move":
            result = move_file(repo, args.path, args.target)
        elif args.command == "file-submit":
            result = submit_file(repo, args.path)
        elif args.command == "bulk-delete":
            result = bulk_delete_files(repo, args.paths)
        elif args.command == "bulk-submit":
            result = bulk_submit_files(repo, args.paths)
        elif args.command == "file-submit-together":
            result = submit_files_together(repo, args.paths)
        elif args.command == "bulk-move":
            result = bulk_move_files(repo, args.paths, args.target)
        elif args.command == "bulk-rename":
            result = bulk_rename(
                repo,
                args.paths,
                args.book,
                args.payee,
                args.amount,
                args.narrative,
                args.date,
            )
        elif args.command == "create-entry":
            result = create_entry(
                repo,
                args.paths,
                args.book,
                args.date,
                args.amount,
                args.payee,
                args.narrative,
                args.from_account,
                args.to_account,
                args.doc_styles.split(",") if args.doc_styles else None,
            )
        elif args.command == "stage":
            result = stage_files(repo, args.paths)
        elif args.command == "unstage":
            result = unstage_files(repo, args.paths)
        elif args.command == "staged":
            result = staged_files(repo)
        elif args.command == "stage-entry":
            result = stage_entry(repo, args.path, args.entry_id)
        elif args.command == "entry-get":
            result = entry_get(
                repo, args.path, args.entry_id, args.staged
            )
        elif args.command == "entry-edit":
            result = entry_edit(
                repo,
                args.path,
                args.entry_id,
                args.staged,
                date=args.date,
                payee=args.payee,
                narrative=args.narrative,
                amount=args.amount,
                from_account=args.from_account,
                to_account=args.to_account,
                docs=json.loads(args.docs),
                postings=(
                    json.loads(args.postings) if args.postings else None
                ),
                start_line=args.start_line,
                end_line=args.end_line,
            )
        elif args.command == "entry-undo":
            result = entry_undo(
                repo, args.path, args.entry_id, args.staged
            )
        elif args.command == "open-edit":
            result = open_edit(
                repo,
                args.path,
                args.entry_id,
                args.staged,
                date=args.date,
                account=args.account,
                currency=args.currency,
                docs=json.loads(args.docs),
                start_line=args.start_line,
                end_line=args.end_line,
            )
        elif args.command == "entry-candidates":
            result = entry_candidates(repo)
        elif args.command == "entry-add-doc":
            result = entry_add_doc(
                repo, args.path, args.entry_id, args.staged, args.doc_path
            )
        elif args.command == "commit-staged":
            result = commit_staged(repo, args.message)
        else:  # pragma: no cover
            result = None
    except BranchError as err:
        print(json.dumps({"error": str(err)}), file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
