"""Enter a business purchase when it happens, before the bank has a record of it."""

import os
import re
from datetime import date
from decimal import Decimal

from beancount.core import getters

from . import due, household
from .bank_import import MATCH_DAYS
from .ledger_edit import Ledger, money

QUESTIONS = {
    "date": "Date (YYYY-MM-DD)", "amount": "Amount (USD)", "payee": "Payee", "source": "Paid from (account)",
    "category": "Category (account)", "business": "Business (key)", "purpose": "Purpose", "receipt": "Receipt (blank if none)",
}


def run(args) -> list[str]:
    """Add the purchase to its year's file. Return lines to print. Raise ValueError if it can't be added; nothing changes then."""
    given = _details(args)
    today = due.parse_day(args.today) if args.today else date.today()
    day = due.parse_day(given["date"])
    if day > today:
        raise ValueError(f"{day} is in the future")
    if not re.fullmatch(r"[0-9]+(\.[0-9]+)?|\.[0-9]+", given["amount"]) or not Decimal(given["amount"]):
        raise ValueError(f"amount {given['amount']!r} must be a number above zero, such as 25 or 19.95")
    amount = Decimal(given["amount"])
    if not given["source"].startswith(("Assets:", "Liabilities:")):
        raise ValueError(f"{given['source']}: pay from an account under Assets: or Liabilities:")
    if not given["category"].startswith("Expenses:"):
        raise ValueError(f"{given['category']}: the category must be under Expenses:")

    path = os.path.expandvars(os.path.expanduser(args.ledger))
    if given["business"] not in household.load(path, args.settings).businesses:
        raise ValueError(f"no business called {given['business']!r} in the household settings")
    ledger = Ledger(path)
    accounts = getters.get_account_open_close(ledger.entries)
    for account in (given["source"], given["category"]):
        opened, closed = accounts.get(account, (None, None))
        if not opened or opened.date > day or (closed and closed.date < day):
            raise ValueError(f"{account} isn't open on {day}")

    lines = [
        f"{day} ! {_quote(given['payee'])} {_quote(given['purpose'])}",
        f"  {given['source']}  -{money(amount)} USD",
        f"  {given['category']}  {money(amount)} USD",
        f"    business: {_quote(given['business'])}",
        f"    purpose: {_quote(given['purpose'])}",
        *([f"    receipt: {_quote(given['receipt'])}"] if given["receipt"] else []),
        f"    added: {today}",
    ]
    similar = [
        f"note: {t.meta['filename']}:{t.meta['lineno']} already takes {money(amount)} from this account on {t.date}. "
        "If that's this purchase, keep only one" for t in ledger.transactions
        if abs((t.date - day).days) <= MATCH_DAYS and any(p.account == given["source"] and p.units.number == -amount for p in t.postings)
    ]
    ledger.insert(day, "\n".join(lines))
    changed, = ledger.render()
    ledger.write()
    return [f"added to {changed}:", *lines, *similar]


def _details(args) -> dict[str, str]:
    given = {key: getattr(args, key) for key in QUESTIONS}
    if all(value is None for value in given.values()):
        try:
            given = {key: input(f"{question}: ") for key, question in QUESTIONS.items()}
        except (EOFError, KeyboardInterrupt):
            raise ValueError("stopped; nothing was added") from None
    given["receipt"] = given["receipt"] or ""
    for key, value in given.items():
        if key != "receipt" and not (value or "").strip():
            raise ValueError(f"{QUESTIONS[key]} is missing")
        if len(value.splitlines()) > 1:
            raise ValueError(f"{QUESTIONS[key]} must be on one line")
    return {key: value.strip() for key, value in given.items()}


def _quote(text: str) -> str:
    """Keep the text exactly as typed, unlike ledger_edit.quote, which swaps quotes and backslashes."""
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'
