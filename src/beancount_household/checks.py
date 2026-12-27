"""Checks to run before every commit and in CI.

Beancount itself catches entries that don't balance and statement balances that don't match.
These catch what it can't. Known problems are counted against limits in a TOML file: the check
fails when a count goes up, and asks you to lower the limit when it goes down.
"""

import collections
import os
import re
import subprocess
import tomllib
from pathlib import Path

from beancount.core import data

from . import due, due_ledger, household, labels, ledger_edit, loans, status

IDS = ("ace_id", "paystub", "bank_id")  # each value may appear once. On a posting, a bank_id is only compared within its account
OPTIONAL = ("guessed_categories", "missing_parts", "waiting_for_details")  # shown when there are any; fail only if a limit is set
CARD_PAYMENT = re.compile(r"(?i)\b(auto ?pay(ment)?|payment[ -]+thank you|thank you|online payment|payment received|epayment|e-payment)\b")
SOURCE_FILES = (".pdf", ".xlsx", ".xml", ".amj", ".db")
SECRETS = {
    "Social Security number": re.compile(r"(?<![\d-])(?!000|666|9)\d{3}-(?!00)\d{2}-(?!0000)\d{4}(?![\d-])"),
    "password": re.compile(r"""(?i)\b(password|passwd|pwd)["']?\s*[:=]\s*["'][^"']+["']"""),
    "private key or token": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\bgh[pousr]_[A-Za-z0-9]{30,}|https?://[^\s/:\"']+:[^\s/@\"']+@"),
}


def ledger_problems(entries, settings=None):
    """Return (errors, counts of tolerated problems)."""
    settings = settings or household.Household({}, household.BUILTIN_LABELS)
    proof = status.Proof(entries, settings)
    errors: list[str] = []
    try:
        loans.read_loans(entries)
    except loans.LoanProblem as problem:
        errors.append(str(problem))
    counts: collections.Counter[str] = collections.Counter()
    seen: dict[str, set] = collections.defaultdict(set)
    closed = {e.account for e in entries if isinstance(e, data.Close)}
    for e in entries:
        if isinstance(e, data.Open) and e.account.startswith(("Assets:", "Liabilities:")) and "owner" not in e.meta:
            counts["accounts_without_owner"] += e.account not in closed
        if not isinstance(e, data.Transaction):
            continue
        for key in IDS:
            value = e.meta.get(key)
            if value and value in seen[key]:
                errors.append(f"{e.date} {e.payee}: {key} {value!r} was already imported")
            seen[key].add(value)
        for p in e.postings:
            for key in ("ace_id", "bank_id"):
                value = (p.meta or {}).get(key)
                scope = key if key == "ace_id" else f"{key} {p.account}"
                if value and value in seen[scope]:
                    errors.append(f"{e.date} {e.payee}: {key} {value!r} on {p.account} was already imported")
                seen[scope].add(value)
        accounts = {p.account for p in e.postings}
        reasons = status.incomplete(e, settings)
        counts["uncategorized"] += "uncategorized" in reasons
        found = [name for name, kind in zip(OPTIONAL, ("guessed", "missing parts", "waiting")) if kind in reasons]
        if settings.statements and e.flag == "*" and proof.checkable(e) and proof.missing(e):
            found.append("reconciled_without_proof")
        counts.update(found)
        counts["import_discrepancies"] += "Equity:Import-Discrepancy" in accounts
        paid_card = any(p.account.startswith("Liabilities:Cards:") and p.units and (p.units.number or 0) > 0 for p in e.postings)
        if paid_card and CARD_PAYMENT.search(f"{e.payee} {e.narration}") and any(a.startswith(("Expenses:", "Income:")) for a in accounts):
            counts["card_payments_with_category"] += 1
    return errors, counts


def due_problems(ledger, entries):
    """Accounts that the dated list beside this ledger names, but the ledger doesn't open."""
    path = Path(ledger).with_name("due.json")
    if not path.is_file():
        return []
    try:
        listed = due.load(path)
    except (due.DueError, OSError) as e:
        return [str(e)]
    named = due_ledger.path_of(path, listed)
    if named is not None and named.resolve() != Path(ledger).resolve():
        return []  # it goes with another ledger
    return due_ledger.unopened(listed["items"], {e.account for e in entries if isinstance(e, data.Open)})


def file_problems(root):
    """Look through the files git would commit for source documents and secrets."""
    files = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=root, capture_output=True, check=True)
    for name in filter(None, files.stdout.decode().split("\0")):
        path = Path(root, name)
        if not path.is_file():
            continue
        if path.suffix.lower() in SOURCE_FILES:
            yield f"{name}: source documents stay out of git"
            continue
        for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            for kind, pattern in SECRETS.items():
                if pattern.search(line):
                    yield f"{name}:{n}: looks like a {kind}"


def run(ledger, limits_file=None, settings_file=None):
    """Check a ledger. Without a limits file, no known problems are tolerated."""
    ledger = os.path.expandvars(os.path.expanduser(ledger))  # as Beancount does, so household.toml is found beside it
    entries, errors, options = ledger_edit.load(ledger)
    problems: list[str] = []
    duplicates = set()
    settings = None
    try:
        settings = household.load(ledger, settings_file)
        label_errors, duplicates = labels.problems(entries, options["include"], settings)
        problems.extend(label_errors)
    except (household.SettingsError, OSError) as exc:
        problems.append(str(exc))
    for error in errors:
        if not labels.already_reported(error, duplicates):
            problems.append(f"{error.source.get('filename', '?')}:{error.source.get('lineno', '?')}: {error.message}")
    more, counts = ledger_problems(entries, settings)
    problems += more
    problems += due_problems(ledger, entries)
    limits = tomllib.loads(Path(limits_file).read_text(encoding="utf-8")) if limits_file else {}
    notes = []
    for name in sorted(set(counts) | set(limits)):
        have, limit = counts[name], limits.get(name, 0)
        if type(limit) is not int or limit < 0:
            problems.append(f"{limits_file}: {name} must be a nonnegative integer")
        elif have > limit and (name in limits or name not in OPTIONAL):
            problems.append(f"{name}: {have}, up from {limit}")
        elif have < limit:
            notes.append(f"{name}: {have}, down from {limit}; lower the limit in {limits_file}")
    return problems, notes, counts, sum(isinstance(e, data.Transaction) for e in entries)
