"""Business declarations, hand-entered purchases and annual totals in a Beancount ledger."""

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

from beancount import loader
from beancount.core import data
from beancount.parser import parser

from .due import write_text

HAND_FILE = "by-hand.beancount"
NO_LINE = "No tax form line yet"
NO_CLIENT = "No client yet"


class BusinessError(ValueError):
    pass


def parse_date(text):
    try:
        day = date.fromisoformat(text)
        if day.isoformat() == text:
            return day
    except (TypeError, ValueError):
        pass
    raise BusinessError(f"invalid date {text!r}, use YYYY-MM-DD")


def _text(value):
    return value if isinstance(value, str) and value.strip() else ""


def _declarations(entries):
    names: dict[str, str] = {}
    problems = []
    for entry in entries:
        if not isinstance(entry, data.Custom) or entry.type != "business":
            continue
        where = f"{entry.date} business at {entry.meta['filename']}:{entry.meta['lineno']}"
        if len(entry.values) != 2 or any(v.dtype is not str for v in entry.values):
            problems.append(f"{where}: give a quoted key and name")
            continue
        key, name = (v.value for v in entry.values)
        if key == "none" or not re.fullmatch(r"[a-z]+(-[a-z]+)*", key):
            problems.append(f"{where}: invalid key {key!r}, use lowercase words joined by hyphens ('none' is reserved)")
            continue
        if key in names:
            problems.append(f"{where}: repeated business key {key!r}")
            continue
        if not _text(name):
            problems.append(f"{where}: business {key!r} needs a name")
        owner = _text(entry.meta.get("owner"))
        if not owner:
            problems.append(f"{where}: business {key!r} needs an owner")
        names[key] = f"{_text(name) or key} ({owner or 'owner missing'})"
    return names, problems


def _check_include(ledger, hand, errors, options):
    if hand.exists():
        if str(hand) in options["include"]:
            return
    else:
        # Only excuse an unmatched include of this file in the main ledger.
        # A comment or a missing file with the same name elsewhere doesn't qualify.
        _, _, main_options = parser.parse_file(str(ledger))
        for name in main_options["include"]:
            if (ledger.parent / name).resolve() != hand:
                continue
            message = f'File glob "{name}" does not match any files'
            for error in errors:
                if isinstance(error, loader.LoadError) and error.message == message:
                    errors.remove(error)
                    return
    raise BusinessError(f'Add this line to {ledger}: include "{HAND_FILE}"')


def _load(ledger: Path, *, hand: Path | None = None):
    # load_file can write a pickle cache, and disabling its cache can delete one.
    # Read the files afresh, including when checking the result of an append.
    entries, errors, options = loader._uncached_load_file(str(ledger), log_timings=None, extra_validations=None, encoding=None)
    if hand is not None:
        _check_include(ledger, hand, errors, options)
    if errors:
        raise BusinessError("\n".join(f"{e.source.get('filename', '?')}:{e.source.get('lineno', '?')}: {e.message}" for e in errors))
    return entries


# --- purchases ---


def _quote(text):
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _check_accounts(entries, day, source, category):
    if not source.startswith(("Assets:", "Liabilities:")):
        raise BusinessError("--from must be under Assets: or Liabilities:")
    if not category.startswith("Expenses:"):
        raise BusinessError("--category must be under Expenses:")
    opened = {e.account for e in entries if isinstance(e, data.Open) and e.date <= day}
    # Beancount orders a close after all transactions on the closing day.
    closed = {e.account for e in entries if isinstance(e, data.Close) and e.date < day}
    for account in (source, category):
        if account not in opened or account in closed:
            raise BusinessError(f"{account} isn't open on {day}")


def add(ledger: Path, *, day, amount, payee, source, category, key, purpose, receipt, today):
    """Append one purchase, undoing it if the whole ledger no longer validates."""
    day = parse_date(day)
    if day > today:
        raise BusinessError(f"{day} is in the future")
    if not re.fullmatch(r"(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)", amount) or Decimal(amount) <= 0:
        raise BusinessError("amount must be above zero in USD, for example 25 or 19.95")
    amount = Decimal(amount)
    for label, text in (("payee", payee), ("purpose", purpose), ("receipt", receipt)):
        if text and text.splitlines() != [text]:
            raise BusinessError(f"{label} must be on one line")
        if label != "receipt" and not _text(text):
            raise BusinessError(f"a {label} is required")
    hand = ledger.with_name(HAND_FILE)
    if hand == ledger or hand.is_symlink() or (hand.exists() and not hand.is_file()):
        raise BusinessError(f"{hand} must be a separate regular file")
    entries = _load(ledger, hand=hand)
    names, problems = _declarations(entries)
    if problems:
        raise BusinessError("\n".join(problems))
    if key not in names:
        raise BusinessError(f"unknown business {key!r}")
    _check_accounts(entries, day, source, category)

    lines = [
        f"{day} ! {_quote(payee)} {_quote(purpose)}",
        f"  {source}  -{amount:f} USD",
        f"  {category}  {amount:f} USD",
        f"    business: {_quote(key)}",
        f"    purpose: {_quote(purpose)}",
    ]
    if receipt:
        lines.append(f"    receipt: {_quote(receipt)}")
    lines.append(f"    added: {today}")
    # Avoid universal newline conversion in the existing text, including on Windows.
    original = hand.read_bytes().decode("utf-8") if hand.exists() else None
    prefix = original or ""
    if prefix:
        prefix += "\n" if prefix.endswith("\n") else "\n\n"
    write_text(hand, prefix + "\n".join(lines) + "\n")
    try:
        _load(ledger, hand=hand)
    except BaseException:
        if original is None:
            hand.unlink()
        else:
            write_text(hand, original)
        raise
    return hand


# --- yearly reports ---


def _tax_line(account, lines):
    while account:
        if account in lines:
            return lines[account]
        account = account.rpartition(":")[0]
    return ""


@dataclass
class Totals:
    income: dict[str, Decimal] = field(default_factory=dict)
    expenses: dict[str, Decimal] = field(default_factory=dict)
    fixes: list[str] = field(default_factory=list)

    def record(self, txn, posting, labels, lines, added):
        issues = []
        amount = posting.units.number
        if posting.account.startswith("Income:"):
            amount = -amount
            client = _text(labels.get("client"))
            if not client:
                issues.append("no client")
            group = client or NO_CLIENT
            self.income[group] = self.income.get(group, Decimal(0)) + amount
        else:
            line = _tax_line(posting.account, lines)
            group = line or NO_LINE
            self.expenses[group] = self.expenses.get(group, Decimal(0)) + amount
            if amount >= 0:
                if not _text(labels.get("purpose")):
                    issues.append("no purpose")
                if not _text(labels.get("receipt")):
                    issues.append("no receipt")
            if not line:
                issues.append("no tax form line")
            if amount >= 0 and "added" not in labels:
                issues.append("no added date")
            if added and (days := (added - txn.date).days) > 60:
                issues.append(f"labelled {days} days after the purchase")
            if txn.flag == "!":
                issues.append("not confirmed by the bank yet")
        if issues:
            self.fixes.append(f"  {txn.date} {txn.payee or txn.narration}, ${amount:,f}: {'; '.join(issues)}")

    def format(self, name, year):
        def row(title, amount):
            dollars = f"${amount:,f}"
            return f"{title:<28} {dollars:>10}"

        income = sum(self.income.values(), Decimal(0))
        expenses = sum(self.expenses.values(), Decimal(0))
        out = [f"{name}, {year}", "", row("Income", income)]
        for client in sorted(self.income, key=lambda c: (c == NO_CLIENT, c)):
            out.append(row(f"  {client}", self.income[client]))
        out += ["", row("Expenses", expenses)]
        for line in sorted(self.expenses, key=lambda line: (line == NO_LINE, line)):
            out.append(row(f"  {line}", self.expenses[line]))
        out += ["", row("Profit", income - expenses)]
        if self.fixes:
            out += ["", "To fix", *self.fixes]
        return "\n".join(out)


def _labelled_postings(txn, names, key, problems):
    """Check the transaction's key once, even on a transfer with no category."""
    who = f"{txn.date} {txn.payee or txn.narration}"
    default = txn.meta.get("business")
    if key is None and "business" in txn.meta and _text(default) not in names:
        problems.append(f"{who}: undeclared business {default!r}")
    for posting in txn.postings:
        meta = posting.meta or {}
        business = meta.get("business", default)
        if key is not None and business != key:
            continue
        if "business" not in meta and _text(default) not in names:
            continue
        where = f"{who} ({posting.account})"
        if not posting.account.startswith(("Expenses:", "Income:")):
            if "business" in meta:
                problems.append(f"{where}: put business on an Expenses: or Income: posting")
            continue
        if business == "none":
            continue
        if _text(business) not in names:
            problems.append(f"{where}: undeclared business {business!r}")
            continue
        if posting.units is None:
            problems.append(f"{where}: missing amount in USD")
            continue
        if posting.units.currency != "USD":
            problems.append(f"{where}: expected USD, found {posting.units.currency}")
            continue
        labels = txn.meta | meta
        added = labels.get("added")
        if "added" in labels and not isinstance(added, date):
            try:
                added = parse_date(added)
            except BusinessError as e:
                problems.append(f"{where}: bad added date, {e}")
                added = None
        yield business, posting, labels, added


def report(ledger: Path, year: int, key: str | None = None):
    entries = _load(ledger)
    names, problems = _declarations(entries)
    if key is not None and key not in names:
        raise BusinessError(f"unknown business {key!r}")
    totals = {k: Totals() for k in names if key is None or k == key}
    lines = {e.account: _text(e.meta["tax_line"]) for e in entries if isinstance(e, data.Open) and "tax_line" in e.meta}
    for txn in entries:
        if isinstance(txn, data.Transaction) and txn.date.year == year:
            for business, posting, labels, added in _labelled_postings(txn, names, key, problems):
                totals[business].record(txn, posting, labels, lines, added)
    sections = [total.format(names[k], year) for k, total in totals.items()]
    sections.append("This lists what you labelled. It doesn't decide what can be deducted.")
    return "\n\n".join(sections), problems
