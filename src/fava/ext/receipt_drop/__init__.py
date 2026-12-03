"""Task Status extension for Fava.

One status page for the background tasks around the books. (The
module keeps its original name, fava.ext.receipt_drop, so the
enablement customs already in the books keep working; the page
itself is titled Task Status.)

Sections:

Receipt Drop -- the ``receipt-drop-sync`` systemd user service
moves OneDrive's TeamHenry/ReceiptDrop files into a local stage
every five minutes (rclone move: each file is deleted from
OneDrive once it lands), and each batch that arrives is added
under t/ to the single stash named "ReceiptDrop" -- created
when it does not exist, added to when it does, in a throwaway
worktree -- so dropped files never land in ~/bc's working tree
or ride along on the current branch. Shows when
it last ran, what that run moved in (from the service's journal,
which rclone writes at -v), what is currently waiting in ~/bc/t,
which files are waiting in the ReceiptDrop stash, and a Run Now
button that starts the service immediately.

Booking Flow -- the pass where Muse scans the inboxes for
bookable items and files whatever is waiting in the drop, staging
entries as PRs. That work is done by Muse, not by a program on
this machine, so its Run button cannot start it directly. Instead
the button writes a request file (~/.booking-flow/request.json);
a hook on Muse's side polls for that file every couple of
minutes and wakes Muse to run the pass. Muse keeps
~/.booking-flow/status.json updated (running, then done with a
summary and item list) and appends each finished run to
~/.booking-flow/runs.log, which is what this section shows as the
last run and its results.

Submitted to Muse -- files sent to Muse from the Branch
Picker page (one at a time, or a group together). Each submission
is a record in ~/.branch-review/file-submit/; a hook on Muse's
side wakes Muse to decipher the file and book it. A record
still in that folder is waiting or in progress; when Muse
finishes one it appends a line to
~/.branch-review/file-submit-log.jsonl and deletes the record,
and this section shows both lists.

Enable in a beancount file with::

    2026-01-01 custom "fava-extension" "fava.ext.receipt_drop"
"""

from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from flask import Response
from flask import jsonify
from flask import request as http_request

from fava.ext import extension_endpoint
from fava.ext import FavaExtensionBase

if TYPE_CHECKING:  # pragma: no cover
    from typing import Any


SERVICE = "receipt-drop-sync.service"
TIMER = "receipt-drop-sync.timer"
DROP_DIR = Path.home() / "bc" / "t"

FLOW_DIR = Path.home() / ".booking-flow"
REQUEST_FILE = FLOW_DIR / "request.json"
LAST_REQUEST_FILE = FLOW_DIR / "last_request.json"
LAST_CHECK_FILE = FLOW_DIR / "last_check"
STATUS_FILE = FLOW_DIR / "status.json"
RUNS_FILE = FLOW_DIR / "runs.log"

SUBMIT_DIR = Path.home() / ".branch-review" / "file-submit"
SUBMIT_LOG = Path.home() / ".branch-review" / "file-submit-log.jsonl"

_COPIED = re.compile(r"INFO\s+: (.+): Copied \((new|replaced existing)\)")
_STAMP = re.compile(r"(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})")


def _ago(ts_text: str) -> str:
    """A ' (x minutes ago)' suffix for a timestamp, or ''.

    Accepts systemd's "Thu 2026-11-26 15:30:24 EST" form (read as
    local time) and ISO timestamps with an offset. Computed when
    the page renders, so it is as of the page load.
    """
    if not ts_text:
        return ""
    when: datetime | None = None
    try:
        parsed = datetime.fromisoformat(ts_text)
        when = parsed if parsed.tzinfo else parsed.astimezone()
    except ValueError:
        match = _STAMP.search(ts_text)
        if match:
            naive = datetime.strptime(
                f"{match.group(1)} {match.group(2)}", "%Y-%m-%d %H:%M:%S"
            )
            when = naive.replace(tzinfo=datetime.now().astimezone().tzinfo)
    if when is None:
        return ""
    seconds = (datetime.now().astimezone() - when).total_seconds()
    if seconds < 60:
        return " (< 1 minute ago)"
    minutes = round(seconds / 60)
    if minutes < 60:
        return f" ({minutes} minute{'s' if minutes != 1 else ''} ago)"
    hours = round(minutes / 60)
    if hours < 48:
        return f" ({hours} hour{'s' if hours != 1 else ''} ago)"
    days = round(hours / 24)
    return f" ({days} day{'s' if days != 1 else ''} ago)"


def _env() -> dict[str, str]:
    env = dict(os.environ)
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    return env


def _run(*args: str) -> str:
    res = subprocess.run(args, capture_output=True, text=True, env=_env())
    return res.stdout


def _show(unit: str, *props: str) -> dict[str, str]:
    args = ["systemctl", "--user", "show", unit]
    for prop in props:
        args.append(f"--property={prop}")
    out: dict[str, str] = {}
    for line in _run(*args).splitlines():
        key, sep, value = line.partition("=")
        if sep:
            out[key] = value
    return out


def _drop_files() -> list[dict[str, str]]:
    files: list[dict[str, str]] = []
    if DROP_DIR.is_dir():
        entries = [p for p in DROP_DIR.rglob("*") if p.is_file()]
        entries.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        for path in entries:
            stat = path.stat()
            if stat.st_size >= 1_000_000:
                size_text = f"{stat.st_size / 1_000_000:.1f} MB"
            else:
                size_text = f"{stat.st_size / 1_000:.0f} KB"
            files.append(
                {
                    "name": str(path.relative_to(DROP_DIR)),
                    "size_text": size_text,
                    "mtime_text": datetime.fromtimestamp(
                        stat.st_mtime
                    ).strftime("%b %d, %H:%M"),
                }
            )
    return files


def _drop_stash() -> list[str]:
    """Files waiting in the ReceiptDrop stash.

    Each sync batch is added under t/ to the one stash named
    "ReceiptDrop"; its files wait there until they are
    processed out of it. Read straight from the refs -- no
    checkout -- so the list is right whatever branch the
    worktree is on.
    """
    repo = DROP_DIR.parent
    out = _run(
        "git", "-C", str(repo), "for-each-ref",
        "--format=%(objectname) %(subject)", "refs/stash",
    )
    for line in out.splitlines():
        commit, _, subject = line.partition(" ")
        if subject.rsplit(": ", 1)[-1] != "ReceiptDrop":
            continue
        listing = _run(
            "git", "-C", str(repo), "diff", "--name-only",
            f"{commit}^1", commit, "--", "t/",
        )
        return sorted(
            line[2:]
            for line in listing.splitlines()
            if line.startswith("t/")
        )
    return []


def _last_run_lines() -> list[str]:
    """The journal lines of the most recent sync run.

    The slice runs from the last "Starting ..." line to the line
    that ends that run, so it holds exactly what rclone logged for
    that run (copied files, the transfer summary, any errors).
    """
    out = _run(
        "journalctl", "--user", "-u", SERVICE,
        "--no-pager", "-o", "cat", "-n", "600",
    )
    lines = out.splitlines()
    start = None
    for idx, line in enumerate(lines):
        if line.startswith(f"Starting {SERVICE}"):
            start = idx
    if start is None:
        return []
    run: list[str] = []
    for line in lines[start + 1:]:
        if (
            line.startswith(f"Starting {SERVICE}")
            or line.startswith(f"Finished {SERVICE}")
            or line.startswith("Failed to start")
            or line.startswith(f"{SERVICE}:")
        ):
            break
        run.append(line)
    return run


def sync_data() -> dict[str, Any]:
    """State of the receipt-drop sync, for the template."""
    service = _show(
        SERVICE,
        "ActiveState",
        "ExecMainStartTimestamp",
        "ExecMainExitTimestamp",
        "ExecMainStatus",
        "Result",
    )
    timer = _show(TIMER, "LastTriggerUSec", "NextElapseUSecRealtime")
    copied: list[dict[str, str]] = []
    errors: list[str] = []
    transferred = ""
    nothing = False
    for line in _last_run_lines():
        match = _COPIED.search(line)
        if match:
            copied.append({"name": match.group(1), "how": match.group(2)})
        elif "There was nothing to transfer" in line:
            nothing = True
        elif line.strip().startswith("Transferred:"):
            transferred = line.strip()
        elif line.startswith("ERROR") or "Failed to" in line:
            errors.append(line.strip())
    return {
        "running": service.get("ActiveState") in ("active", "activating"),
        "last_start": service.get("ExecMainStartTimestamp", ""),
        "last_finish": service.get("ExecMainExitTimestamp", ""),
        "last_start_ago": _ago(service.get("ExecMainStartTimestamp", "")),
        "last_finish_ago": _ago(service.get("ExecMainExitTimestamp", "")),
        "last_result": service.get("Result", ""),
        "last_status": service.get("ExecMainStatus", ""),
        "next_run": timer.get("NextElapseUSecRealtime", ""),
        "last_trigger": timer.get("LastTriggerUSec", ""),
        "copied": copied,
        "nothing_to_transfer": nothing,
        "transferred": transferred,
        "errors": errors,
        "drop_files": _drop_files(),
        "drop_stash": _drop_stash(),
    }


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


_STATUS_LABELS = {
    "running": "Running",
    "done": "Finished",
    "failed": "Failed",
    "stood_down": "Stood down",
}

# Booking Flow phases, in dropdown order: value -> label. A run
# request carries one phase; the pass runs only that phase.
PHASES = {
    "full": "Full pass (inboxes + drop)",
    "inboxes": "All inboxes",
    "gmail": "Gmail",
    "outlook": "Outlook (marvhen@)",
    "mh": "mh@",
    "mg": "marvhens gardhens",
    "gg": "Great Little Getaway",
    "drop": "Receipt Drop",
}


def _replace_ids(text: str, id_labels: dict[str, str]) -> str:
    for request_id, label in id_labels.items():
        # "run <id>" in prose becomes the label alone, so the text
        # reads "duplicate of Run <timestamp>", not "run Run ...".
        text = text.replace(f"run {request_id}", label)
        text = text.replace(f"Run {request_id}", label)
        text = text.replace(request_id, label)
    return text


def _elapsed_text(run: dict[str, Any]) -> str:
    """Elapsed run time as 'N minutes' ('< 1 minute' when shorter).

    For a run still in flight, measured to now (as of page load).
    """
    try:
        start = datetime.fromisoformat(run.get("started_at", ""))
    except ValueError:
        return ""
    if start.tzinfo is None:
        start = start.replace(tzinfo=datetime.now().astimezone().tzinfo)
    end = datetime.now().astimezone()
    finished = run.get("finished_at", "")
    if finished:
        try:
            parsed_end = datetime.fromisoformat(finished)
            end = (
                parsed_end
                if parsed_end.tzinfo
                else parsed_end.replace(tzinfo=datetime.now().astimezone().tzinfo)
            )
        except ValueError:
            pass
    seconds = (end - start).total_seconds()
    if seconds < 0:
        return ""
    if seconds < 60:
        return "< 1 minute"
    minutes = round(seconds / 60)
    return f"{minutes} minute{'s' if minutes != 1 else ''}"


def flow_data() -> dict[str, Any]:
    """State of the booking flow, for the template."""
    request = _read_json(REQUEST_FILE)
    status = _read_json(STATUS_FILE)
    last_request = _read_json(LAST_REQUEST_FILE)
    try:
        last_check = LAST_CHECK_FILE.read_text().strip()
    except OSError:
        last_check = ""
    # The run history: the latest status (an in-flight run lives
    # only there) plus the logged runs, newest first, de-duplicated
    # by request id, capped at the last 10.
    try:
        lines = RUNS_FILE.read_text().splitlines()
    except OSError:
        lines = []
    logged: list[dict[str, Any]] = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            logged.append(entry)
    runs: list[dict[str, Any]] = []
    seen = {entry.get("request_id") for entry in logged}
    if status and status.get("request_id") not in seen:
        runs.append(status)
    runs.extend(logged)
    runs.sort(
        key=lambda entry: entry.get("started_at") or entry.get("finished_at") or "",
        reverse=True,
    )
    runs = runs[:10]
    for run in runs:
        run["started_ago"] = _ago(run.get("started_at", ""))
        run["finished_ago"] = _ago(run.get("finished_at", ""))
        run["title_ago"] = (
            run["started_ago"] if run.get("started_at") else run["finished_ago"]
        )
        run["status_label"] = _STATUS_LABELS.get(
            run.get("state", ""), run.get("state", "")
        )
        # Runs recorded before the stood_down state existed logged a
        # deliberate stand-down as "failed" with a "Stood down"
        # summary — keep those reading as stood down.
        if run.get("state") == "failed" and run.get("summary", "").startswith(
            "Stood down"
        ):
            run["status_label"] = "Stood down"
        run["request_type_label"] = (
            "Automatic" if run.get("request_type") == "automatic" else "Manual"
        )
        run["elapsed"] = _elapsed_text(run)
        run["progress_ago"] = _ago(run.get("progress_at", ""))
        run["phase_label"] = PHASES.get(
            run.get("phase") or "full", run.get("phase") or ""
        )
    # Notes and items sometimes mention another run by its request
    # id, which means nothing on the page — rewrite known ids to
    # that run's "Run <timestamp>" title.
    id_labels = {
        run["request_id"]: f"Run {run.get('started_at') or run.get('finished_at', '')}"
        for run in runs
        if run.get("request_id")
    }
    if id_labels:
        for run in runs:
            run["summary"] = _replace_ids(run.get("summary", ""), id_labels)
            if run.get("items"):
                run["items"] = [
                    _replace_ids(str(entry), id_labels) for entry in run["items"]
                ]
    return {
        "pending": bool(request),
        "requested_at": request.get("requested_at", ""),
        "requested_phase_label": PHASES.get(request.get("phase") or "", ""),
        "phases": [
            {"value": value, "label": label} for value, label in PHASES.items()
        ],
        "last_request_at": last_request.get("requested_at", ""),
        "last_request_ago": _ago(last_request.get("requested_at", "")),
        "last_check_at": last_check,
        "last_check_ago": _ago(last_check),
        "status": status,
        "runs": runs,
        "drop_files": _drop_files(),
    }


def submissions_data() -> dict[str, Any]:
    """Files submitted to Muse from the Inbound page.

    A record still in the submit folder is waiting or in
    progress (the record is deleted when the submission is
    finished); finished submissions are the log's lines, newest
    first, capped at the last 10 like the booking-flow runs.
    """
    pending: list[dict[str, Any]] = []
    if SUBMIT_DIR.is_dir():
        for record_file in SUBMIT_DIR.glob("*.json"):
            record = _read_json(record_file)
            if not record:
                continue
            files = record.get("paths") or (
                [record["path"]] if record.get("path") else []
            )
            pending.append(
                {
                    "branch": record.get("branch", ""),
                    "files": files,
                    "together": record.get("mode") == "together",
                    "submitted_at": record.get("submitted_at", ""),
                    "submitted_ago": _ago(record.get("submitted_at", "")),
                }
            )
    pending.sort(key=lambda entry: entry["submitted_at"], reverse=True)
    completed: list[dict[str, Any]] = []
    try:
        lines = SUBMIT_LOG.read_text().splitlines()
    except OSError:
        lines = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict):
            continue
        files = entry.get("files") or (
            [entry["path"]] if entry.get("path") else []
        )
        completed.append(
            {
                "branch": entry.get("branch", ""),
                "files": files,
                "together": entry.get("mode") == "together",
                "finished_at": entry.get("finished_at", ""),
                "finished_ago": _ago(entry.get("finished_at", "")),
                "result": entry.get("result", ""),
                "commit": entry.get("commit", ""),
            }
        )
    completed.sort(key=lambda entry: entry["finished_at"], reverse=True)
    return {"pending": pending, "completed": completed[:10]}


class TaskStatus(FavaExtensionBase):
    """Status page for the receipt-drop sync, the booking flow
    and the files submitted to Muse."""

    report_title = "Task Status"

    has_js_module = True

    def sync_data(self) -> dict[str, Any]:
        return sync_data()

    def flow_data(self) -> dict[str, Any]:
        return flow_data()

    def submissions_data(self) -> dict[str, Any]:
        return submissions_data()

    @extension_endpoint
    def state(self) -> Response:
        """GET endpoint: the sync state as JSON (for polling)."""
        return jsonify(sync_data())

    @extension_endpoint("run", ["POST"])
    def run(self) -> Response:
        """POST endpoint: start the sync service right now."""
        if sync_data()["running"]:
            return jsonify({"ok": True, "already_running": True})
        res = subprocess.run(
            ["systemctl", "--user", "start", "--no-block", SERVICE],
            capture_output=True,
            text=True,
            env=_env(),
        )
        if res.returncode != 0:
            return jsonify(
                {"ok": False, "error": res.stderr.strip() or "start failed"}
            )
        return jsonify({"ok": True, "already_running": False})

    @extension_endpoint
    def bf_state(self) -> Response:
        """GET endpoint: the booking-flow state as JSON."""
        return jsonify(flow_data())

    @extension_endpoint("bf_run", ["POST"])
    def bf_run(self) -> Response:
        """POST endpoint: record a request for a booking-flow run."""
        if REQUEST_FILE.exists():
            return jsonify({"ok": True, "already_requested": True})
        FLOW_DIR.mkdir(parents=True, exist_ok=True)
        body = http_request.get_json(silent=True) or {}
        phase = body.get("phase", "full")
        if phase not in PHASES:
            phase = "full"
        payload = {
            "id": secrets.token_hex(4),
            "requested_at": datetime.now()
            .astimezone()
            .isoformat(timespec="seconds"),
            "source": "manual",
            "phase": phase,
        }
        tmp = REQUEST_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload))
        tmp.replace(REQUEST_FILE)
        # The request file is deleted when the run finishes; keep a
        # persistent copy so the page can show the last manual
        # request time after the run is over.
        LAST_REQUEST_FILE.write_text(json.dumps(payload))
        return jsonify({"ok": True, "already_requested": False, **payload})
