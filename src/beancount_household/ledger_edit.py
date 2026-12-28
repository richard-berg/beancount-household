"""Change a ledger's files in place, leaving every line that isn't part of the change exactly as it was.

Edits are collected first and written together. Nothing is written if a file changed since it was read, and the
original files are put back if the edited ledger doesn't load.
"""

import difflib
import hashlib
import os
import re
from collections import defaultdict
from contextlib import suppress
from datetime import date
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from beancount import loader
from beancount.core import data, getters
from beancount.parser import lexer

from . import labels
from .household import reserved

HEADER = re.compile(r"(\d{4}-\d\d-\d\d\s+)([*!]|txn)(?=\s|$)")
LABEL = re.compile(r"\s+([a-z][\w-]*):\s*(.*)")
POSTING = re.compile(r"(\s+)([*!] +)?([A-Z][\w-]*(?::[\w-]+)+)")


class EditError(ValueError):
    """An edit that can't be made safely."""


def load(main: str):
    """Load without Beancount's cache.

    A copied ledger brings a cache that still names the original's files, and edits made through it would change the
    original. A cache saved while the files were changing can also stay out of date.
    """
    main = os.path.abspath(os.path.expandvars(os.path.expanduser(main)))
    return loader._uncached_load_file(main, log_timings=None, extra_validations=None, encoding=None)


def quote(text) -> str:
    """Text as a Beancount string, on one line."""
    return '"' + re.sub(r"\s+", " ", (text or "").replace("\\", "/").replace('"', "'")).strip() + '"'


def quote_exact(text: str) -> str:
    """Text as a Beancount string, exactly as typed. `quote` swaps quotes and backslashes instead."""
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def money(amount) -> str:
    whole, _, cents = format(amount, "f").partition(".")
    return f"{whole}.{cents.rstrip('0').ljust(2, '0')}"


def lines(text: str) -> list[str]:
    """Split as Beancount counts lines. str.splitlines also splits on characters that can appear inside text."""
    return [line for line in re.split(r"(?<=\n)", text) if line]


def _safe_to_replace(text: str) -> bool:
    """Refuse comments and partial strings. A quoted string can span several lines of a transaction."""
    chars = iter(text)
    quoted = False
    for char in chars:
        if quoted and char == "\\":
            next(chars, None)  # An escaped quote or backslash is part of the string.
        elif char == '"':
            quoted = not quoted
        elif not quoted and char == ";":
            return False
    return not quoted


class Ledger:
    def __init__(self, main):
        self.main = str(Path(main).resolve())
        loaded, errors, options = load(self.main)
        self.entries: list[Any] = loaded
        if errors:
            first = errors[0]
            raise EditError(f"fix the ledger first: {first.source.get('filename')}:{first.source.get('lineno')}: {first.message}")
        self.transactions: list[Any] = [e for e in self.entries if isinstance(e, data.Transaction)]
        self.files = [f for f in options["include"] if Path(f).is_file()]
        if self.main not in (str(Path(f).resolve()) for f in self.files):
            raise EditError(f"{self.main} isn't one of the files that were loaded")
        self._hashes = {f: hashlib.sha256(Path(f).read_bytes()).hexdigest() for f in self.files}
        texts = {f: Path(f).read_bytes().decode("utf-8") for f in self.files}
        self._windows = {f for f, t in texts.items() if t.count("\n") == t.count("\r\n") > 0}  # put back when writing
        self._lines = {f: lines(t.replace("\r\n", "\n") if f in self._windows else t) for f, t in texts.items()}
        self._owner_plugin = any(module == "beancount_household.plugins.owner" for module, _ in options["plugin"])
        self._postings_without_owner: dict[str, set[int]] = {}
        self._changed: dict[tuple[str, int], str] = {}
        self._after: dict[tuple[str, int], list[str]] = defaultdict(list)
        self._deleted: set[tuple[str, int]] = set()
        self._inserted: dict[str, list[tuple[date, str]]] = defaultdict(list)
        self._expect = len(self.entries)

    # -- reading --

    def labels(self, item) -> dict[str, str]:
        """Copy labels as typed only when we can account for every parsed label."""
        name, n = item.meta["filename"], item.meta["lineno"]
        source_line = n
        if isinstance(item, data.Transaction) and not _safe_to_replace(self._lines[name][n - 1]):
            # The first logical EOL points to the line after the whole payee and narration.
            _, start, end = self.block(item)
            for kind, line, _, _ in lexer.lex_iter_string("".join(self._lines[name][start:end])):
                if kind == "error":
                    raise EditError(f"{name}:{n}: can't read the transaction header safely; tidy it by hand first")
                if kind == "EOL":
                    n = start + line - 1
                    break
            else:
                raise EditError(f"{name}:{n}: can't find the end of the transaction header; tidy it by hand first")
        out = {}
        while n < len(self._lines[name]) and (m := LABEL.match(self._lines[name][n])):
            if m[1] in out or not _safe_to_replace(m[2]):
                raise EditError(f"{name}:{n + 1}: can't copy this label safely; tidy it by hand first")
            out[m[1]] = m[2].strip()
            n += 1
        parsed = {key for key in item.meta if not reserved(key)}
        if self._owner_plugin and isinstance(item, data.Posting) and "owner" in parsed and "owner" not in out:
            # A comment can interrupt the label list. Check the original posting before treating owner as generated.
            if name not in self._postings_without_owner:
                source = BytesIO("".join(self._lines[name]).encode("utf-8"))
                self._postings_without_owner[name] = {
                    line for _, line, place, fields in labels._scopes(source)
                    if place == "posting" and not any(field.key == "owner" for field in fields)
                }
            if source_line in self._postings_without_owner[name]:
                parsed.remove("owner")
        if mismatch := parsed ^ out.keys():
            keys = ", ".join(sorted(mismatch))
            raise EditError(f"{name}:{item.meta['lineno']}: can't copy {keys} safely; put labels directly under the header or posting")
        return out

    def require_open(self, account: str, day: date) -> None:
        opened, closed = getters.get_account_open_close(self.entries).get(account, (None, None))
        if not opened or opened.date > day or (closed and closed.date < day):
            raise EditError(f"{account} isn't open on {day}")

    def similar(self, account: str, amount, day: date, days: int) -> list[str]:
        """Notes about entries with the same amount on this account around this day. One may be the same thing."""
        moves = f"takes {money(-amount)} from" if amount < 0 else f"puts {money(amount)} in"
        return [f"note: {t.meta['filename']}:{t.meta['lineno']} already {moves} this account on {t.date}. "
                "If that's the same one, keep only one" for t in self.transactions
                if abs((t.date - day).days) <= days and any(p.account == account and p.units.number == amount for p in t.postings)]

    # -- edits --

    def _at(self, item) -> tuple[str, int]:
        key = item.meta["filename"], item.meta["lineno"] - 1
        if key[0] not in self._lines:
            raise EditError(f"{key[0]} isn't one of the ledger's files")
        if key in self._deleted:
            raise EditError(f"{key[0]}:{key[1] + 1} was already removed")
        return key

    def _line(self, key) -> str:
        return self._changed.get(key, self._lines[key[0]][key[1]])

    def label(self, item, name: str, value, on_posting: bool) -> None:
        """Add a label under a transaction or posting. Dates are bare and bank IDs keep their exact text."""
        if name in item.meta:
            if item.meta[name] != value:
                raise EditError(f"{item.meta['filename']}:{item.meta['lineno']} already has {name} {item.meta[name]!r}, not {value!r}")
            return
        if isinstance(value, date):
            shown = value.isoformat()
        elif name == "bank_id":
            shown = quote_exact(value)
        else:
            shown = quote(value)
        self._after[self._at(item)].append(f"{'    ' if on_posting else '  '}{name}: {shown}\n")

    def flag(self, txn, flag: str) -> None:
        key = self._at(txn)
        new, n = HEADER.subn(lambda m: m[1] + flag, self._line(key), count=1)
        if n != 1:
            raise EditError(f"{key[0]}:{key[1] + 1}: can't find the transaction's flag")
        self._changed[key] = new

    def posting(self, posting, account: str | None = None, flag: str | None = "keep", units: str | None = None) -> None:
        """Change a posting's account, its flag (None removes it), or everything after the account."""
        key = self._at(posting)
        line = self._line(key)
        m = POSTING.match(line)
        if not m:
            raise EditError(f"{key[0]}:{key[1] + 1}: can't find the posting's account")
        mark = m[2] or "" if flag == "keep" else f"{flag} " if flag else ""
        if units is not None and ";" in line:
            raise EditError(f"{key[0]}:{key[1] + 1} has a comment that would be lost; move it first")
        rest = f"  {units}\n" if units is not None else line[m.end():]
        self._changed[key] = m[1] + mark + (account or m[3]) + rest

    def block(self, txn) -> tuple[str, int, int]:
        """The file and line range of a transaction, including its labels and postings."""
        name, start = self._at(txn)
        text = self._lines[name]
        end = start + 1
        while end < len(text) and text[end].strip() and text[end][0] in " \t":
            end += 1
        return name, start, end

    def delete(self, txn) -> None:
        name, start, end = self.block(txn)
        if not _safe_to_replace("".join(self._lines[name][start:end])):
            raise EditError(f"{name}:{start + 1} has a comment or incomplete quoted text that would be lost; tidy it by hand first")
        if txn.tags or txn.links:
            raise EditError(f"{name}:{start + 1} has tags or links that would be lost; move them first")
        if any((name, n) in self._changed or (name, n) in self._after for n in range(start, end)):
            raise EditError(f"{name}:{start + 1} is already being changed")
        self._deleted.update((name, n) for n in range(start, end))
        if end < len(self._lines[name]) and not self._lines[name][end].strip():
            self._deleted.add((name, end))
        self._expect -= 1

    def append(self, txn, text: str) -> None:
        """Add postings at the end of a transaction."""
        name, _, end = self.block(txn)
        self._after[name, end - 1].append(text)

    def insert(self, when: date, text: str) -> None:
        """Add an entry to the file that holds its year, in date order."""
        self._inserted[self._file_for(when.year)].append((when, text.rstrip("\n") + "\n"))
        self._expect += 1

    def _file_for(self, year: int) -> str:
        for name in self.files:
            if Path(name).name == f"{year}.beancount":
                return name
        yearly = [Path(f) for f in self.files if re.fullmatch(r"\d{4}\.beancount", Path(f).name)]
        if not yearly:
            raise EditError(f"no file for {year}: keep one file for each year, such as history/{year}.beancount")
        name = str(yearly[-1].with_name(f"{year}.beancount"))
        if Path(name).exists():
            raise EditError(f"{name} exists, but the ledger doesn't include it")
        self._lines.setdefault(name, [])
        return name

    # -- writing --

    def render(self) -> dict[str, str]:
        """The new text of each file that changes."""
        out = {}
        starts = defaultdict(list)
        for e in self.entries:
            if e.meta.get("filename") in self._lines:
                starts[e.meta["filename"]].append((e.meta["lineno"] - 1, e.date))
        touched = {k[0] for k in (*self._changed, *self._after, *self._deleted)} | set(self._inserted)
        for name in touched:
            before: dict[int, list[str]] = defaultdict(list)
            old, dated = self._lines[name], sorted(starts[name])
            for when, text in sorted(self._inserted[name], key=lambda x: x[0]):
                at = next((n for n, d in dated if d > when), len(old))
                before[at].append(text)
            new: list[str] = []
            for n, line in enumerate(old):
                for text in before.pop(n, ()):
                    new += [text, "\n"]
                if (name, n) not in self._deleted:
                    new.append(self._changed.get((name, n), line))
                    new += self._after.get((name, n), ())
            while new and not new[-1].strip():
                new.pop()
            for text in before.pop(len(old), ()):
                new += ["\n", text] if new else [text]
            out[name] = "".join(new)
        return {k: v for k, v in out.items() if v != "".join(self._lines[k])}

    def diff(self) -> str:
        return "".join(line for name, text in sorted(self.render().items())
                       for line in difflib.unified_diff(self._lines[name], lines(text), name, name, n=0))

    def _bytes(self, name: str, text: str) -> bytes:
        return (text.replace("\n", "\r\n") if name in self._windows else text).encode("utf-8")

    def _install(self, temp: Path, name: str) -> None:
        if name in self._hashes:
            os.replace(temp, name)
            return
        # A link installs the complete year without replacing a file created after the checks.
        try:
            os.link(temp, name)
        except FileExistsError as e:
            raise EditError(f"{name} changed since the edit was planned; run this again") from e
        except OSError as e:
            raise EditError(f"can't create {name} safely: {e.strerror}") from e

    def _undo_write(self, name: str, staged: os.stat_result, text: str) -> None:
        path = Path(name)
        with suppress(FileNotFoundError):
            # Leave another writer's replacement or in-place edit alone.
            if not os.path.samestat(staged, path.lstat()) or path.read_bytes() != self._bytes(name, text):
                return
            if name in self._hashes:
                path.write_bytes(self._bytes(name, "".join(self._lines[name])))
            else:
                path.unlink()

    def write(self) -> int:
        """Write every edit, then load the ledger. Put the files back if it has errors or the wrong number of entries."""
        new = self.render()
        for name, digest in self._hashes.items():
            if hashlib.sha256(Path(name).read_bytes()).hexdigest() != digest:
                raise EditError(f"{name} changed since it was read; run this again")
        # Every file that existed when loaded has a hash, even a zero-byte file.
        for name in new.keys() - self._hashes.keys():
            if os.path.lexists(name):
                raise EditError(f"{name} changed since the edit was planned; run this again")

        written: dict[str, os.stat_result] = {}
        try:
            for name, text in new.items():
                with TemporaryDirectory(dir=Path(name).parent) as folder:
                    temp = Path(folder) / "ledger.new"
                    temp.write_bytes(self._bytes(name, text))
                    staged = temp.stat()
                    self._install(temp, name)
                    written[name] = staged
            entries, errors, _ = load(self.main)
            if errors:
                raise EditError(f"the ledger would have errors, so nothing was changed: {errors[0].message}")
            if len(entries) != self._expect:
                raise EditError(f"the ledger would have {len(entries)} entries, not {self._expect}, so nothing was changed")
        except BaseException:
            for name, staged in written.items():
                self._undo_write(name, staged, new[name])
            raise
        return len(new)
