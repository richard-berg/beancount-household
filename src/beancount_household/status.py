"""Answer two separate questions about an entry: do the numbers check out, and is it fully described?

Reconciled (`*`) means the numbers balance and cross-check. Each account with statements adds up to a balance its
provider reported on that day or later, and a transfer is matched to a record from both sides. Payees and categories
don't matter.

Complete means nothing is left to say about it. That is worked out from the entry each time and never stored, so it
can't go stale.
"""

import re
from datetime import date

from beancount.core import data

from . import loans
from .household import Household, Parts

# "reads like a transfer": money moving between accounts, not a purchase
TRANSFER_WORDS = re.compile(
    r"PAYMENT|\bPMT|AUTO ?PAY|TRANSFER|EPAY|XFER|MONEYLINE|ELECTRONIC FUNDS|ACCT ?FUND|\bACH\b", re.IGNORECASE)
RAW_TEXT = re.compile(r"[*#]|\d{3}")  # how banks write payees, such as "SQ *SHOP 0042"
KINDS = {
    "uncategorized": "no category yet",
    "waiting": "recognized, but waiting for details",
    "guessed": "a category nobody has confirmed",
    "missing parts": "looks finished, but parts are missing",
    "unclear payee": "the payee is blank or raw bank text",
}


def under(account: str, *parents: str) -> bool:
    return any(account == p or account.startswith(p + ":") for p in parents)


def text(txn) -> str:
    return f"{txn.payee or ''} {txn.narration or ''}".strip()


def own(posting) -> bool:
    return posting.account.startswith(("Assets:", "Liabilities:"))


def _missing_part(txn, rule: Parts) -> bool:
    accounts = [p.account for p in txn.postings]
    if rule.when and not any(under(a, *rule.when) for a in accounts):
        return False
    if rule.payee and not rule.payee.search(txn.payee or ""):
        return False
    if not rule.accounts and not rule.label:
        return True  # the payee itself is the problem, such as a payment service with no person named
    if any(not any(under(a, need) for a in accounts) for need in rule.accounts):
        return True
    return rule.label is not None and rule.label not in txn.meta and "ace_id" not in txn.meta


def incomplete(txn, settings: Household) -> list[str]:
    """Every reason this entry still needs work. A transfer between our own accounts never does."""
    if "accepted" in txn.meta or all(own(p) or p.account.startswith("Equity:") for p in txn.postings):
        return []
    out = []
    accounts = [p.account for p in txn.postings]
    if any(a.endswith(":Uncategorized") for a in accounts):
        out.append("uncategorized")
    if any(":Uncategorized:" in a for a in accounts):
        out.append("waiting")
    if any(p.flag == "!" and p.account.startswith(("Income:", "Expenses:")) and ":Uncategorized" not in p.account for p in txn.postings):
        out.append("guessed")
    if not out and any(_missing_part(txn, rule) for rule in settings.parts.values()):
        out.append("missing parts")
    if not (txn.payee or "").strip() or RAW_TEXT.search(txn.payee):
        out.append("unclear payee")
    return out


class Proof:
    """The bank balances in a ledger, and what each entry still needs before it can be reconciled."""

    def __init__(self, entries, settings: Household):
        self.statements = settings.statements
        self.loans = loans.accounts(entries)
        self.through: dict[tuple[str, str], date] = {}
        for e in entries:
            if isinstance(e, data.Balance):
                key = e.account, e.amount.currency
                self.through[key] = max(e.date, self.through.get(key, e.date))

    def missing(self, txn) -> list[str]:
        """Why this entry isn't reconciled. Empty when it is.

        AceMoney kept no bank IDs. A side it had reconciled counts as proven. A side it hadn't still needs a bank
        balance, and in a transfer it needs its own imported line, kept as an `ace_id` on the posting.

        A lender lists few payments one by one, so for a loan with terms its balance is enough: one wrong or missing
        payment would put it off.
        """
        if "estimated" in txn.meta:
            return ["an estimate, not a record"]  # the account can still add up when the amount or date is a guess
        out = []
        old = "ace_id" in txn.meta
        accounts = {p.account for p in txn.postings if own(p) and under(p.account, *self.statements)}
        # a fund held inside an account appears in the same bank record as the account's cash
        banks = {a for a in accounts if not any(a != b and under(a, b) for b in accounts)}
        for p in txn.postings:
            if p.account not in accounts or p.units is None or (old and p.flag != "!"):
                continue
            covered = self.through.get((p.account, p.units.currency))
            if covered is None or covered <= max(txn.date, p.meta.get("bank_date", txn.date)):
                out.append(f"no bank balance for {p.account} after this entry")
            if len(banks) > 1 and p.account in banks - self.loans and not {"bank_id", "ace_id"} & set(p.meta):
                out.append(f"not matched to a record from {p.account}")
        if len(banks) < 2 and any(p.account.endswith(":Uncategorized") for p in txn.postings) and TRANSFER_WORDS.search(text(txn)):
            out.append("reads like a transfer, but only one side is here")
        return out

    def checkable(self, txn) -> bool:
        """Entries reconciled in AceMoney have nothing to check again, unless a bank record was added since."""
        return "ace_id" not in txn.meta or "estimated" in txn.meta or any("bank_id" in p.meta for p in txn.postings)
