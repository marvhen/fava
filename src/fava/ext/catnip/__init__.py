"""Catnip extension for Fava.

Cat, with mischief: concatenate a book's per-year files
(xxYY.bean) into one generated all-years ledger
(<prefix>All.bean), on demand, so fava's journal search,
queries and account pages can span every year instead of
just the most recent one. The page lists every book prefix
found beside the current ledger, with a checkbox each;
Rebuild regenerates the All file for the checked books.

The generator is text-level block filtering, preserving the
source formatting verbatim: from each year file, in year
order, it keeps transaction blocks (``YYYY-MM-DD *`` / ``!``
plus their indented continuation lines), balance assertion
blocks and pad directives, and drops everything else --
options, plugins, includes, customs, queries, opens/closes,
region markers and standalone comments. The Opening
Balances entry is kept from the earliest year file only
(it is the seed) and dropped from later years: an assertion
checks the cumulative balance before its date, and the All
file holds the true cumulative history, so assertions tie
exactly when each year's Opening Balances was a faithful
carry-forward. Balance assertions (and pads) on Income and
Expenses accounts are dropped: those accounts are not carried
forward year to year, so their assertions only work in the
year-specific files. The
generated header includes <prefix>Accounts.bean once (opens,
fava options, extension registrations), sets the title, and
re-declares the marvhen_shared_docs plugin.

One rewrite is applied to copied transactions: a bare doc-n
file name becomes "/<prefix>/<Payee>/<file>". The shared
docs plugin derives the entity from the ledger file's stem
(mb26 -> mb), so in mbAll.bean a bare name would resolve
under f/mbAll/ and break; the absolute form resolves under
f/ exactly as the plugin would have resolved the bare name
in the year file.

The year files remain the books of record. The All file
is generated -- do not edit it; rebuild instead. An
assertion failure in an All book is a finding, not a
generator bug: it pinpoints where an Opening Balances
entry adjusted history or an account was renamed.

Endpoints:

- ``rebuild`` (POST, {"prefixes": [...]}): regenerate the
  All file for each named book prefix; returns per-book
  years included, transaction count, file size and errors.

Enable in a beancount file with::

    2026-01-01 custom "fava-extension" "fava.ext.catnip"
"""

from __future__ import annotations

import re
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

# A year file: prefix + two-digit year, e.g. mb26.bean.
YEAR_FILE_RE = re.compile(r"^([a-z]+)(\d{2})\.bean$")
# A transaction directive line: date, flag, then payee/narration.
TXN_RE = re.compile(r'^\d{4}-\d{2}-\d{2}\s+(?:[*!]|txn\b)\s*(?:"([^"]*)")?')
# A balance assertion or pad directive line, capturing the account.
BALANCE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\s+(balance|pad)\s+(\S+)")
# A doc-n metadata line with a bare (no slash) file name.
BARE_DOC_RE = re.compile(r'^(\s+doc-\d+:\s+")([^"/]+)(".*)$')


def scan_books(folder: Path) -> dict[str, list[tuple[int, Path]]]:
    """Group the folder's xxYY.bean files by book prefix."""
    books: dict[str, list[tuple[int, Path]]] = {}
    if folder.is_dir():
        for path in folder.iterdir():
            match = YEAR_FILE_RE.match(path.name)
            if match and path.is_file():
                books.setdefault(match.group(1), []).append(
                    (int(match.group(2)), path)
                )
    for years in books.values():
        years.sort()
    return dict(sorted(books.items()))


def _size_text(size: int) -> str:
    if size >= 1_000_000:
        return f"{size / 1_000_000:.1f} MB"
    return f"{size / 1_000:.0f} KB"


def _year_blocks(
    prefix: str, path: Path, keep_opening: bool
) -> tuple[list[str], int, int, int, list[str]]:
    """The kept blocks of one year file, as text.

    Transactions, balance assertions and pads, in file order.
    Assertions and pads on Income/Expenses accounts are
    dropped (not carried forward year to year). The Opening
    Balances entry is kept only when keep_opening
    (the earliest year file). Returns (blocks, transactions,
    balances, skipped_opening, warnings). Each block is the
    directive line plus its indented continuation lines,
    verbatim except bare doc-n names on transactions rewritten
    to the absolute /<prefix>/<Payee>/<file> form.
    """
    blocks: list[str] = []
    kept_txn = 0
    kept_balance = 0
    skipped_opening = 0
    warnings: list[str] = []
    lines = path.read_text("utf-8").splitlines()
    i = 0
    while i < len(lines):
        match = TXN_RE.match(lines[i])
        balance = BALANCE_RE.match(lines[i])
        if not match and not balance:
            i += 1
            continue
        payee = (match.group(1) or "") if match else ""
        block = [lines[i]]
        i += 1
        while i < len(lines) and lines[i][:1] in (" ", "\t") and lines[i].strip():
            block.append(lines[i])
            i += 1
        if payee == "Opening Balances" and not keep_opening:
            skipped_opening += 1
            continue
        if balance and balance.group(2).startswith(("Income:", "Expenses:")):
            # Income/Expenses accounts reset each year; their
            # assertions only work in the year-specific files.
            continue
        rewritten = []
        for line in block:
            doc = BARE_DOC_RE.match(line)
            if doc:
                if payee:
                    line = (
                        f"{doc.group(1)}/{prefix}/{payee}/"
                        f"{doc.group(2)}{doc.group(3)}"
                    )
                else:
                    warnings.append(
                        f"{path.name}: bare {line.strip()[:60]} on a "
                        "transaction with no payee; left as-is, its "
                        "document link will not resolve in the All book"
                    )
            rewritten.append(line)
        blocks.append("\n".join(rewritten))
        if balance:
            kept_balance += 1
        else:
            kept_txn += 1
    return blocks, kept_txn, kept_balance, skipped_opening, warnings


def _harvested_header_lines(years: list[tuple[int, Path]]) -> list[str]:
    """Open/custom lines for a book with no Accounts file.

    ec has no ecAccounts.bean -- its opens and fava customs
    live in the year file itself. Copy those directive lines
    (with continuations) into the All header so accounts are
    opened and the extensions register.
    """
    harvested: list[str] = []
    seen: set[str] = set()
    for _, path in years:
        lines = path.read_text("utf-8").splitlines()
        i = 0
        while i < len(lines):
            if re.match(r'^\d{4}-\d{2}-\d{2}\s+(open|close)\s', lines[i]) or (
                re.match(r'^\d{4}-\d{2}-\d{2}\s+custom\s+"fava-', lines[i])
            ):
                block = [lines[i]]
                i += 1
                while (
                    i < len(lines)
                    and lines[i][:1] in (" ", "\t")
                    and lines[i].strip()
                ):
                    block.append(lines[i])
                    i += 1
                text = "\n".join(block)
                if text not in seen:
                    seen.add(text)
                    harvested.append(text)
            else:
                i += 1
    return harvested


def rebuild_all(folder: Path, prefix: str) -> dict[str, Any]:
    """Regenerate <prefix>All.bean in folder; return its result."""
    books = scan_books(folder)
    years = books.get(prefix)
    if not years:
        return {"prefix": prefix, "ok": False,
                "error": f"No {prefix}YY.bean files found."}
    year_names = [path.name for _, path in years]
    first_year = 2000 + years[0][0]
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    accounts = folder / f"{prefix}Accounts.bean"

    parts = [
        "; " + "=" * 60,
        f"; {prefix}All.bean -- GENERATED by the Catnip fava extension.",
        "; Do not edit: rebuild from the Catnip page instead.",
        f"; Generated {now} from {', '.join(year_names)}.",
        "; Transactions and balance assertions, concatenated",
        "; (Income/Expenses assertions dropped: those accounts",
        "; reset each year).",
        f"; The {first_year} Opening Balances entry is the seed; later",
        "; years' Opening Balances entries were dropped, so each",
        "; assertion checks the true cumulative balance. A failing",
        "; assertion pinpoints where an opening entry adjusted",
        "; history. The year files are the books of record.",
        "; " + "=" * 60,
        "",
    ]
    if accounts.is_file():
        parts += [f'include "{prefix}Accounts.bean"', ""]
    parts += [
        f'option "title" "{prefix}All"',
        'option "operating_currency" "USD"',
        'option "insert_pythonpath" "True"',
    ]
    # The documents root only when it exists (jp has no f/jp);
    # doc-n links resolve through the plugin either way.
    if (folder.parent / "f" / prefix).is_dir():
        parts.append(f'option "documents" "../f/{prefix}"')
    parts += [
        'plugin "marvhen_shared_docs" '
        "\"{'dir':'../f', 'account':'Assets:SharedDocs'}\"",
        "",
    ]
    if not accounts.is_file():
        parts += [
            f"; No {prefix}Accounts.bean -- opens and fava customs",
            "; harvested from the year file(s).",
            *_harvested_header_lines(years),
            "",
        ]

    total_txn = 0
    total_balance = 0
    total_skipped = 0
    warnings: list[str] = []
    for index, (_, path) in enumerate(years):
        blocks, kept_txn, kept_balance, skipped, warns = _year_blocks(
            prefix, path, keep_opening=(index == 0)
        )
        total_txn += kept_txn
        total_balance += kept_balance
        total_skipped += skipped
        warnings += warns
        parts += [
            "; " + "-" * 60,
            f"; {path.name} -- {kept_txn} transactions, "
            f"{kept_balance} balance assertions",
            "; " + "-" * 60,
            "",
            "\n\n".join(blocks),
            "",
        ]

    text = "\n".join(parts).rstrip() + "\n"
    target = folder / f"{prefix}All.bean"
    try:
        target.write_text(text, "utf-8")
    except OSError as exc:
        return {"prefix": prefix, "ok": False,
                "error": f"Could not write {target.name}: {exc}"}
    return {
        "prefix": prefix,
        "ok": True,
        "file": target.name,
        "years": [2000 + yy for yy, _ in years],
        "transactions": total_txn,
        "balances": total_balance,
        "skipped_opening": total_skipped,
        "size": len(text.encode("utf-8")),
        "size_text": _size_text(len(text.encode("utf-8"))),
        "warnings": warnings,
    }


class Catnip(FavaExtensionBase):
    """Concatenate each book's years into an all-years ledger."""

    report_title = "Catnip"

    has_js_module = True

    def _folder(self) -> Path:
        return Path(self.ledger.beancount_file_path).parent

    def books_data(self) -> dict[str, Any]:
        """The book prefixes, for the template's initial render."""
        folder = self._folder()
        books = []
        for prefix, years in scan_books(folder).items():
            all_path = folder / f"{prefix}All.bean"
            books.append(
                {
                    "prefix": prefix,
                    "years": [2000 + yy for yy, _ in years],
                    "year_range": (
                        f"{2000 + years[0][0]}–{2000 + years[-1][0]}"
                        if len(years) > 1
                        else f"{2000 + years[0][0]}"
                    ),
                    "count": len(years),
                    "all_exists": all_path.is_file(),
                    "all_size_text": (
                        _size_text(all_path.stat().st_size)
                        if all_path.is_file()
                        else ""
                    ),
                    "all_mtime_text": (
                        datetime.fromtimestamp(
                            all_path.stat().st_mtime
                        ).strftime("%b %d, %H:%M")
                        if all_path.is_file()
                        else ""
                    ),
                }
            )
        return {"books": books}

    @extension_endpoint("rebuild", ["POST"])
    def rebuild(self) -> Response:
        """POST endpoint: rebuild the All file for each prefix."""
        body = http_request.get_json(silent=True) or {}
        prefixes = body.get("prefixes")
        if not isinstance(prefixes, list) or not prefixes:
            return jsonify(
                {"ok": False, "error": "Check at least one book first."}
            )
        folder = self._folder()
        known = scan_books(folder)
        results = []
        for prefix in prefixes:
            if not isinstance(prefix, str) or prefix not in known:
                results.append(
                    {"prefix": str(prefix), "ok": False,
                     "error": "Not a book prefix here."}
                )
            else:
                results.append(rebuild_all(folder, prefix))
        return jsonify({"ok": True, "results": results})
