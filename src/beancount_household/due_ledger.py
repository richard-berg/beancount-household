"""Read what others owe, and progress toward targets, from the ledger. Nothing here changes a file.

`read` gives a copy of the list with these figures added, for due.py to show. They are worked out each time.
"""

import copy
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from beancount.core import data as bc

from . import due, ledger_edit
from .due import DueError

NOT_COUNTED = "not-counted"  # a tag for fees and other things an offer excludes
CURRENCY = "USD"


@dataclass
class Person:
    name: str | None  # None when a posting doesn't say who
    share: Decimal = Decimal(0)
    paid: list[tuple[date, Decimal]] = field(default_factory=list)

    @property
    def left(self) -> Decimal:
        return self.share - sum((amount for _, amount in self.paid), Decimal(0))

    def __str__(self) -> str:
        return self.name or "not matched to a person"

    def describe(self) -> str:
        paid = self.share - self.left
        if not self.name and not self.share:
            return f"{self}: paid {dollars(paid)}"
        return f"{self}: owes {dollars(self.share)}, paid {dollars(paid)}, {describe_left(self.left)}"


@dataclass
class Owed:
    """What an item's link adds up to in the ledger."""

    cost: Decimal = Decimal(0)
    people: list[Person] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def shared(self) -> bool:
        return any(p.share for p in self.people)

    @property
    def unpaid(self) -> bool:
        return any(p.left > 0 for p in self.people)

    @property
    def left(self) -> Decimal:
        return sum((p.left for p in self.people), Decimal(0))

    def summary(self) -> str:
        if not self.shared:
            return "no share in the ledger yet"
        return f"{total(self.left)} left" if self.unpaid else "paid in full, so mark it done"

    def lines(self) -> list[str]:
        return [p.describe() for p in self.people]


def dollars(amount: Decimal) -> str:
    """Whole dollars without cents, as in the list: $40, but $19.95."""
    return due.money(ledger_edit.money(amount).removesuffix(".00"))


def total(amount: Decimal) -> str:
    return f"-{dollars(-amount)}" if amount < 0 else dollars(amount)


def describe_left(amount: Decimal) -> str:
    if amount < 0:
        return f"overpaid by {dollars(-amount)}"
    return f"{dollars(amount)} left" if amount else "nothing left"


def under(name: str, parent: str) -> bool:
    return name == parent or name.startswith(parent + ":")


# --- the ledger ---


@dataclass
class Book:
    """The ledger's transactions through one day."""

    transactions: list[Any]
    opened: set[str]


def path_of(file, data) -> Path | None:
    """The remembered ledger, found from the list's own folder."""
    return Path(file).resolve().parent / data["ledger"] if "ledger" in data else None


def book(entries, today: date) -> Book:
    return Book([e for e in entries if isinstance(e, bc.Transaction) and e.date <= today],
                {e.account for e in entries if isinstance(e, bc.Open)})


def load(path: Path, today: date) -> Book:
    if not path.is_file():
        raise DueError(f"{path} doesn't exist")
    entries, errors, _ = ledger_edit.load(str(path))
    if errors:
        first = errors[0]
        raise DueError(f"{path} has {due.plural(len(errors), 'error')}, such as {first.source.get('filename')}:"
                       f"{first.source.get('lineno')}: {first.message}")
    return book(entries, today)


def uses_ledger(items) -> bool:
    return any("link" in i or any("counts_account" in s for s in i["steps"]) for i in items)


def read(file, data, items, today: date, skip=False):
    """Return (a copy of the list with the ledger's figures on these items, warnings, problems)."""
    data = copy.deepcopy(data)
    ids = {i["id"] for i in items}
    items = [i for i in data["items"] if i["id"] in ids]
    path = path_of(file, data)
    if skip or (path is None and not uses_ledger(items)):
        return data, [], []
    if path is None:
        return data, ["the list needs a ledger for some items; set it with: due ledger PATH"], []
    if path.is_file() and not uses_ledger(items):
        return data, [], []  # a big ledger takes seconds to load
    try:
        loaded = load(path, today)
    except (DueError, OSError) as e:
        return data, [f"the ledger wasn't used: {e}"], []
    warnings: list[str] = []
    for item in items:
        if "link" in item and item["account"] in loaded.opened:
            item["owed"] = owed(item, loaded)
            warnings += item["owed"].warnings
        for step in item["steps"]:
            if "counts_account" in step and step["counts_account"] in loaded.opened:
                warnings += _count(item, step, loaded, today)
    return data, list(dict.fromkeys(warnings)), unopened(items, loaded.opened)


def unopened(items, opened: set[str]) -> list[str]:
    """Accounts named in the list that the ledger doesn't open."""
    out = []
    for item in items:
        if "account" in item and item["account"] not in opened:
            out.append(f"{item['name']}: the ledger doesn't open {item['account']}")
        out += [f"{item['name']}: step {s['id']}: the ledger doesn't open {s['counts_account']}"
                for s in item["steps"] if "counts_account" in s and s["counts_account"] not in opened]
    return out


def _is_counted(txn, posting, warnings: list[str]) -> bool:
    if posting.units.currency == CURRENCY:
        return True
    warnings.append(f"{txn.date} {txn.payee or txn.narration or 'transaction'}: {posting.units.number} {posting.units.currency} "
                    "isn't in US dollars, so it isn't counted")
    return False


# --- what's owed ---


def owed(item, loaded: Book) -> Owed:
    out = Owed()
    people: dict[str | None, Person] = {}
    for txn in loaded.transactions:
        if item["link"] not in txn.links:
            continue
        has_share = False
        for p in txn.postings:
            if under(p.account, item["account"]) and _is_counted(txn, p, out.warnings) and p.units.number:
                name = _who(txn, p)
                person = people.setdefault(name and name.casefold(), Person(name))
                if p.units.number > 0:
                    person.share += p.units.number
                    has_share = True
                else:
                    person.paid.append((txn.date, -p.units.number))
        if has_share:
            out.cost -= sum((p.units.number for p in txn.postings
                             if p.account.startswith(("Assets:", "Liabilities:")) and not under(p.account, item["account"])
                             and _is_counted(txn, p, out.warnings)), Decimal(0))
    out.people = list(people.values())
    return out


def _who(txn, posting) -> str | None:
    """`from` on the posting, or else on the transaction."""
    name = (posting.meta or {}).get("from", txn.meta.get("from"))
    return " ".join(name.split()) or None if isinstance(name, str) else None


# --- progress ---


def _count(item, step, loaded: Book, today: date) -> list[str]:
    """Use the ledger's total for a target, unless a newer one was typed. Return warnings."""
    start = due.parse_day(step["counts_from"])
    end = min(today, due.resolve(item, step) or today)
    last, amount = None, Decimal(0)
    warnings: list[str] = []
    for txn in loaded.transactions:
        postings = [p for p in txn.postings if under(p.account, step["counts_account"])]
        if not postings:
            continue
        last = txn.date  # any posting shows how far the ledger's records go
        if not start <= txn.date <= end or NOT_COUNTED in txn.tags:
            continue
        if step["kind"] == "spending" and not any(p.account.startswith(("Expenses:", "Income:")) for p in txn.postings):
            continue
        for p in postings:
            if step["kind"] == "credit" and p.units.number >= 0:
                continue
            if _is_counted(txn, p, warnings):
                amount += p.units.number if step["kind"] == "deductible" else -p.units.number
    if last is None or last < start:
        step["uncovered"] = True
    elif "progress" not in step or last >= due.parse_day(step["progress_on"]):
        step.update(progress=ledger_edit.money(max(amount, Decimal(0))).removesuffix(".00"), progress_on=str(last), counted=True)
    return warnings


# --- a statement for one group ---


def statement(file, data, group: str, today: date, everything=False):
    """Return (what one group owes, as text to send them, and warnings about its own items)."""
    items = [i for i in data["items"] if i.get("group", "").casefold() == group.strip().casefold()]
    if not items:
        groups = sorted({i["group"] for i in data["items"] if "group" in i})
        raise DueError(f"no group called {group!r}" + (f"; use one of: {', '.join(groups)}" if groups else ""))
    path = path_of(file, data)
    if path is None:
        raise DueError("a statement needs the ledger; set it with: due ledger PATH")
    linked = [i for i in items if "link" in i and i["state"] != "given up"]
    loaded = load(path, today)
    if missing := unopened([{**i, "steps": []} for i in linked], loaded.opened):
        raise DueError(missing[0])

    title, blocks, warnings = items[0]["group"], [], []
    people: dict[str | None, tuple[Person, Decimal]] = {}
    for item in linked:
        figures = owed(item, loaded)
        warnings += figures.warnings
        if not figures.shared:
            warnings.append(f"{item['name']} has no share in the ledger yet, so it was left out")
        if not figures.shared or not (figures.unpaid or everything):
            continue
        blocks += ["", f"{item['name']}, {total(figures.cost)}", *(f"  {_statement_line(p)}" for p in figures.people)]
        for p in figures.people:
            first, left = people.get(p.name and p.name.casefold(), (p, Decimal(0)))
            people[p.name and p.name.casefold()] = first, left + p.left
    if not blocks:
        return f"{title}: nothing owed, as of {today}", warnings
    lefts = [_left_to_pay(p, left) for p, left in people.values() if left]
    summary = f"{', '.join(lefts)}. Total {total(sum((left for _, left in people.values()), Decimal(0)))}" if lefts else "nothing"
    return "\n".join([f"{title}: what's owed, as of {today}", *blocks, "", f"Left to pay: {summary}"]), warnings


def _left_to_pay(person: Person, left: Decimal) -> str:
    if left > 0:
        return f"{person} {dollars(left)}"
    return f"{person} {describe_left(left)}" if person.name else f"{dollars(-left)} paid but {person}"


def _statement_line(person: Person) -> str:
    paid = " and ".join(f"{dollars(amount)} on {day}" for day, amount in person.paid)
    if not person.name and not person.share:
        return f"{person}: paid {paid}"
    parts = [f"{dollars(person.share)} share", *([f"paid {paid}"] if paid else []), describe_left(person.left)]
    return f"{person}: {', '.join(parts)}"
