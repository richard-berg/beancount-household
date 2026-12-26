"""Check labels at their original locations, before merging and plugin edits."""

import re
from collections import defaultdict
from dataclasses import dataclass, field
from difflib import get_close_matches
from itertools import groupby

from beancount.core import data
from beancount.parser import lexer
from beancount.parser.grammar import ParserError

from .household import Household, reserved


class LabelProblem(str):
    """The CLI always displays these, even beyond its usual problem limit."""


@dataclass(frozen=True)
class _Occurrence:
    line: int
    key: str
    token: str
    text: str | None


def _occurrence(tokens) -> _Occurrence:
    # INDENT (or PUSHMETA), KEY, COLON, then an optional value.
    _, line, _, key = tokens[1]
    value = tokens[3:]
    if not value:
        return _Occurrence(line, key, "NONE", None)
    kind, _, _, text = value[0]
    # Beancount evaluates arithmetic. The trailing currency distinguishes an
    # amount from a number, even for signed or parenthesized expressions.
    if any(t[0] == "NUMBER" for t in value):
        kind = "AMOUNT" if value[-1][0] in ("CURRENCY", "CAPITAL") else "NUMBER"
    return _Occurrence(line, key, kind, text if kind in ("STRING", "ACCOUNT") else None)


def _blocks(filename):
    """Group each directive or posting with the labels that follow it."""
    header = None
    labels = []
    # Lexer EOL tokens respect quoted text spanning multiple physical lines.
    for eol, group in groupby(lexer.lex_iter(filename), key=lambda t: t[0] == "EOL"):
        if eol:
            continue
        tokens = list(group)
        if len(tokens) < 2:
            continue
        if tokens[0][0] == "INDENT":
            if tokens[1][0] == "KEY":
                labels.append(_occurrence(tokens))
                continue
            if not any(t[0] == "ACCOUNT" for t in tokens):
                continue  # Tags, links and comments don't start postings.
        if header:
            yield header, labels
        header, labels = tokens, []
    if header:
        yield header, labels


def _scopes(filename):
    """Keep the directive line for parser errors and the posting line for booked amounts."""
    defaults: dict[str, list[_Occurrence]] = defaultdict(list)
    transaction_line = None
    for header, labels in _blocks(filename):
        kind, line, _, _ = header[0]
        second, _, _, key = header[1]
        if kind == "INDENT":
            if transaction_line is not None:
                yield transaction_line, line, "posting", labels
            continue

        transaction_line = None
        if kind == "PUSHMETA" and second == "KEY":
            defaults[key].append(_occurrence(header))
        elif kind == "POPMETA" and second == "KEY" and defaults[key]:
            defaults[key].pop()
        elif kind == "DATE":
            if second == "OPEN":
                yield line, line, "account", labels
            elif second == "COMMODITY":
                yield line, line, "commodity", labels
            elif second in ("TXN", "ASTERISK", "FLAG", "CAPITAL", "HASH"):
                transaction_line = line
                if defaults:
                    # Explicit transaction labels override pushed defaults.
                    keys = {label.key for label in labels}
                    labels.extend(stack[-1] for name, stack in defaults.items() if stack and name not in keys)
                yield line, line, "transaction", labels


def _single_typo(key: str, name: str) -> bool:
    if len(key) != len(name):
        shorter, longer = sorted((key, name), key=len)
        if len(longer) != len(shorter) + 1:
            return False
        # Skip the extra character at the first mismatch, or at the end.
        for i, char in enumerate(shorter):
            if char != longer[i]:
                return shorter[i:] == longer[i + 1:]
        return True

    differences = [(a, b) for a, b in zip(key, name) if a != b]
    return len(differences) == 1 or (len(differences) == 2 and differences[0] == differences[1][::-1])


def _suggestion(key, known):
    matches = get_close_matches(key, known, n=1, cutoff=0.75)
    # Similarity scores can miss one typo in short keys or repeated letters.
    if not matches:
        matches = [name for name in known if _single_typo(key, name)]
    return matches[0] if matches else None


def _problem(source: _Occurrence, place: str, settings: Household, accounts: set[str]) -> str | None:
    key, token, value = source.key, source.token, source.text
    label = settings.labels.get(key)
    if label is None:
        suggestion = _suggestion(key, settings.labels)
        hint = f"; did you mean {suggestion!r}?" if suggestion else ""
        return f"unknown label {key!r}{hint}"
    if place not in label.on:
        allowed = " or ".join("commodities" if p == "commodity" else p + "s" for p in label.on)
        return f"label {key!r} on {place} is only for {allowed}"
    if token == "NONE" or (value is not None and not value.strip()):
        return f"label {key!r} must not be empty (expected {label.type})"

    kind = label.type
    if kind == "text" and token != "STRING":
        return f"label {key!r} needs quoted text"
    if kind == "date" and token != "DATE":
        return f"label {key!r} needs a date"
    if kind == "amount" and token != "AMOUNT":
        return f"label {key!r} needs an amount (number and currency)"
    if kind == "number" and token != "NUMBER":
        return f"label {key!r} needs a number"
    if kind == "yes/no" and token != "BOOL":
        return f"label {key!r} needs TRUE or FALSE (yes/no)"
    if kind == "account" and (token not in ("ACCOUNT", "STRING") or value not in accounts):
        return f"label {key!r} needs an account the ledger opens"
    if kind == "business":
        if token != "STRING":
            return f'label {key!r} needs a quoted business key or "none"'
        if value != "none" and value not in settings.businesses:
            return f"label {key!r}: no business called {value!r}"
    return None


@dataclass
class CheckedScope:
    """The labels on one directive or posting, including pushed defaults."""

    filename: str
    entry_line: int
    line: int
    place: str
    keys: set[str] = field(default_factory=set)
    errors: list[tuple[int, str, str]] = field(default_factory=list)
    duplicates: set[str] = field(default_factory=set)


def checked_scopes(entries, files, settings: Household, *, keys: set[str] | None = None):
    """Check authored labels, optionally limiting diagnostics to a report's keys."""
    accounts = {e.account for e in entries if isinstance(e, data.Open)}
    for filename in files:
        for entry_line, line, place, labels in _scopes(filename):
            scope = CheckedScope(filename, entry_line, line, place)
            seen: dict[str, int] = {}
            for source in labels:
                key = source.key
                if reserved(key):
                    continue
                if keys is not None:
                    relevant = key if key in settings.labels else _suggestion(key, settings.labels)
                    if relevant not in keys:
                        continue
                if key in seen:
                    message = f"label {key!r} given twice (first on line {seen[key]})"
                    scope.errors.append((source.line, key, message))
                    scope.duplicates.add(key)
                else:
                    seen[key] = source.line
                    scope.keys.add(key)
                problem = _problem(source, place, settings, accounts)
                if problem:
                    scope.errors.append((source.line, key, problem))
            yield scope


def problems(entries, files, settings: Household):
    """Return diagnostics and any parser duplicates located more precisely here."""
    errors = set()  # A pushed label may apply to multiple transactions.
    duplicates = set()
    for scope in checked_scopes(entries, files, settings):
        for line, _, message in scope.errors:
            errors.add((scope.filename, line, message))
        for key in scope.duplicates:
            duplicates.add((scope.filename, scope.entry_line, scope.place, key))
    return [LabelProblem(f"{path}:{line}: {message}") for path, line, message in sorted(errors)], duplicates


def already_reported(error, duplicates):
    """Beancount 3.2 reports some repeats at the transaction header."""
    if not isinstance(error, ParserError):
        return False
    match = re.match(r"Duplicate (posting metadata field|metadata field on entry): KeyValue\(key='([^']+)',", error.message)
    if not match:
        return False
    place = "posting" if match[1].startswith("posting") else "transaction"
    return (error.source.get("filename"), error.source.get("lineno"), place, match[2]) in duplicates
