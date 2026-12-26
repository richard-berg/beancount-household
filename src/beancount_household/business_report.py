"""Yearly business totals from labelled income and expense postings."""

from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal

from beancount.core import account, data

from . import due, labels
from .household import Household

REPORT_LABELS = {"business", "purpose", "receipt", "added", "client", "tax_line"}
NO_LINE = "No tax form line yet"
NO_CLIENT = "No client yet"


@dataclass
class Totals:
    income: dict[str, Decimal] = field(default_factory=lambda: defaultdict(Decimal))
    expenses: dict[str, Decimal] = field(default_factory=lambda: defaultdict(Decimal))
    fixes: list[str] = field(default_factory=list)

    def record(self, transaction, posting, meta, line):
        amount = posting.units.number
        missing = []
        if posting.account.startswith("Income:"):
            amount = -amount
            client = meta.get("client")
            self.income[client or NO_CLIENT] += amount
            if not client:
                missing.append("no client")
        else:
            self.expenses[line or NO_LINE] += amount
            added = meta.get("added")
            if amount >= 0:
                if not meta.get("purpose"):
                    missing.append("no purpose")
                if not meta.get("receipt"):
                    missing.append("no receipt")
            if not line:
                missing.append("no tax form line")
            if not added and amount >= 0:
                missing.append("no added date")
            if added and (days := (added - transaction.date).days) > 60:
                missing.append(f"labelled {days} days after the purchase")
            if transaction.flag == "!" or posting.flag == "!":
                missing.append("not confirmed by the bank yet")
        if missing:
            self.fixes.append(f"  {_name(transaction)}, {due.money(amount)}: {'; '.join(missing)}")

    def show(self, business, year):
        income = sum(self.income.values(), Decimal(0))
        expenses = sum(self.expenses.values(), Decimal(0))
        lines = [f"{business.name} ({business.owner}), {year}", "", _row("Income", income)]
        lines.extend(_row(f"  {name}", amount) for name, amount in sorted(self.income.items(), key=lambda pair: pair[0] == NO_CLIENT))
        lines.extend(["", _row("Expenses", expenses)])
        lines.extend(_row(f"  {name}", amount) for name, amount in sorted(self.expenses.items(), key=lambda pair: pair[0] == NO_LINE))
        lines.extend(["", _row("Profit", income - expenses)])
        if self.fixes:
            lines.extend(["", "To fix", *self.fixes])
        return "\n".join(lines)


def _name(transaction):
    return f"{transaction.date} {transaction.payee or transaction.narration}"


def _row(name, amount):
    return f"{name:<28} {due.money(amount):>12}"


class _Labels:
    """Use the same source checks as `check`, with the transaction that uses each label."""

    def __init__(self, entries, files, settings):
        self.issues: dict[tuple[str, int], list[labels.Issue]] = defaultdict(list)
        for issue in labels.issues(entries, files, settings, keys=REPORT_LABELS):
            self.issues[issue.filename, issue.scope_line].append(issue)
        self.accounts = {e.account: e.meta for e in entries if isinstance(e, data.Open)}
        self.commodities = {e.currency: e.meta for e in entries if isinstance(e, data.Commodity)}

    def checked(self, meta, problems):
        if not meta:
            return {}
        issues = self.issues.get((meta.get("filename", ""), meta.get("lineno", 0)))
        if not issues:
            return meta
        problems.extend(issues)
        # An invalid posting label still overrides the transaction value.
        return meta | dict.fromkeys(issue.key for issue in issues)

    def tax_line(self, posting, problems):
        # Check for misplaced labels on the accounts and commodities in use,
        # even when the posting itself has no business.
        if posting.units is not None and posting.units.currency in self.commodities:
            self.checked(self.commodities[posting.units.currency], problems)
        names = account.parents(posting.account) if posting.account.startswith("Expenses:") else [posting.account]
        for name in names:
            if name in self.accounts:
                values = self.checked(self.accounts[name], problems)
                if "tax_line" in values:
                    return values["tax_line"]
        return None


def report(entries, files, settings: Household, year: int, key: str | None):
    totals = {k: Totals() for k in settings.businesses if key is None or k == key}
    problems: list[str] = []
    sources = _Labels(entries, files, settings)
    for transaction in entries:
        if not isinstance(transaction, data.Transaction) or transaction.date.year != year:
            continue
        issues: list[labels.Issue] = []
        defaults = sources.checked(transaction.meta, issues)
        for posting in transaction.postings:
            local = sources.checked(posting.meta, issues)
            line = sources.tax_line(posting, issues)
            if not posting.account.startswith(("Expenses:", "Income:")):
                if "business" in local:
                    problems.append(f"{_name(transaction)}: business on {posting.account} is only allowed on Expenses: or Income: postings")
                continue
            meta = defaults | local
            business = meta.get("business")
            if business not in totals:
                continue
            if posting.units is None:
                problems.append(f"{_name(transaction)}: {posting.account} has no amount")
                continue
            if posting.units.currency != "USD":
                problems.append(f"{_name(transaction)}: {posting.account} uses {posting.units.currency}, expected USD")
                continue
            totals[business].record(transaction, posting, meta, line)
        for issue in dict.fromkeys(issues):
            problems.append(f"{_name(transaction)}: {issue.filename}:{issue.line}: {issue.message}")

    sections = [amounts.show(settings.businesses[k], year) for k, amounts in totals.items()]
    sections.append("This lists what you labelled. It doesn't decide what can be deducted.")
    return "\n\n".join(sections), problems
