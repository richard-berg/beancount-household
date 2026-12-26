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
    income: dict[str | None, Decimal] = field(default_factory=lambda: defaultdict(Decimal))
    expenses: dict[str | None, Decimal] = field(default_factory=lambda: defaultdict(Decimal))
    fixes: list[str] = field(default_factory=list)

    def record(self, transaction, posting, meta, line):
        amount = posting.units.number
        missing = []
        if posting.account.startswith("Income:"):
            amount = -amount
            client = meta.get("client")
            self.income[client] += amount
            if not client:
                missing.append("no client")
        else:
            self.expenses[line] += amount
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
        lines.extend(_groups(self.income, NO_CLIENT))
        lines.extend(["", _row("Expenses", expenses)])
        lines.extend(_groups(self.expenses, NO_LINE))
        lines.extend(["", _row("Profit", income - expenses)])
        if self.fixes:
            lines.extend(["", "To fix", *self.fixes])
        return "\n".join(lines)


def _groups(groups, missing):
    for name, amount in groups.items():
        if name is not None:
            # Quote a real name that would look like the missing group.
            label = f'"{name}"' if name == missing else name
            yield _row(f"  {label}", amount)
    if None in groups:
        yield _row(f"  {missing}", groups[None])


def _name(transaction):
    return f"{transaction.date} {transaction.payee or transaction.narration}"


def _row(name, amount):
    return f"{name:<28} {due.money(amount):>12}"


class _Sources:
    """Match the checked source scopes to the amounts Beancount booked."""

    def __init__(self, entries, files, settings):
        # Most postings have no business labels. Keep just their locations
        # so they can inherit a transaction label without retaining empty sets.
        self.scopes = {
            (scope.filename, scope.line, scope.place): scope if scope.keys else None
            for scope in labels.checked_scopes(entries, files, settings, keys=REPORT_LABELS)
        }
        self.accounts = {e.account: e.meta for e in entries if isinstance(e, data.Open)}
        self.commodities = {e.currency: e.meta for e in entries if isinstance(e, data.Commodity)}

    def checked(self, meta, place, issues):
        if not meta:
            return None
        location = (meta.get("filename"), meta.get("lineno"), place)
        if location not in self.scopes:
            # Generated padding copies the pad and balance metadata. Neither
            # source is a transaction or posting in the ledger.
            return None
        scope = self.scopes[location]
        if scope is None:
            return {}
        values = {key: meta.get(key) for key in scope.keys}
        for line, key, message in scope.errors:
            issues.append(f"{scope.filename}:{line}: {message}")
            # An invalid override still hides the less specific value.
            values[key] = None
        return values

    def tax_line(self, posting, issues):
        if posting.units is not None:
            self.checked(self.commodities.get(posting.units.currency), "commodity", issues)
        names = account.parents(posting.account) if posting.account.startswith("Expenses:") else [posting.account]
        for name in names:
            values = self.checked(self.accounts.get(name), "account", issues)
            if values and "tax_line" in values:
                return values["tax_line"]
        return None


def report(entries, files, settings: Household, year: int, key: str | None):
    totals = {k: Totals() for k in settings.businesses if key is None or k == key}
    problems: list[str] = []
    sources = _Sources(entries, files, settings)
    for transaction in entries:
        if not isinstance(transaction, data.Transaction) or transaction.date.year != year:
            continue
        issues: list[str] = []
        defaults = sources.checked(transaction.meta, "transaction", issues)
        if defaults is None:
            continue
        for posting in transaction.postings:
            local = sources.checked(posting.meta, "posting", issues)
            if local is None:
                continue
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
        problems.extend(f"{_name(transaction)}: {issue}" for issue in dict.fromkeys(issues))

    sections = [amounts.show(settings.businesses[k], year) for k, amounts in totals.items()]
    sections.append("This lists what you labelled. It doesn't decide what can be deducted.")
    return "\n\n".join(sections), problems
