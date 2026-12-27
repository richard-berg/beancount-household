"""Split each loan payment into principal, interest and escrow, from terms kept as labels on the loan's account.

The regular payment covers interest and principal, so whatever is paid beyond it is escrow. The result is a
calculation. It is proven later, when the lender reports a balance. A payment that doesn't fit the pattern is left
alone, with every later one for that loan, because their interest depends on it.
"""

from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP
from decimal import Decimal as D
from typing import Any

from beancount.core import data

from .ledger_edit import Ledger, money

NEEDED = ("loan_rate", "loan_payment", "loan_waiting", "loan_interest")
TERMS = (*NEEDED, "loan_escrow")
CENT = D("0.01")
RATE_PLACES = D("1e-9")  # a lender was seen to round the monthly rate this way; it can move interest by a cent
DAYS_APART = range(20, 46)  # monthly payments, allowing for weekends and holidays
ESCROW_CHANGE = D("0.10")  # of the regular payment; a bigger change could be extra principal


class LoanProblem(ValueError):
    """Loan labels that can't be used."""


@dataclass(frozen=True)
class Loan:
    account: str
    rate: D  # for one month
    payment: D  # interest and principal, without escrow
    waiting: str  # where payments wait to be split
    interest: str
    escrow: str | None


@dataclass
class Split:
    txn: Any
    posting: Any  # the one in the waiting account
    loan: Loan
    interest: D
    principal: D
    escrow: D


@dataclass
class LoanPlan:
    splits: list[Split] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    ask: list[str] = field(default_factory=list)


def read_loans(entries) -> list[Loan]:
    """The loans whose accounts have terms."""
    opened = {e.account: e.meta for e in entries if isinstance(e, data.Open)}
    out: list[Loan] = []
    for account, meta in opened.items():
        if not any(k in meta for k in TERMS):
            continue
        missing = [k for k in NEEDED if k not in meta]
        if missing:
            raise LoanProblem(f"{account} needs {', '.join(missing)}")
        rate, payment = meta["loan_rate"], meta["loan_payment"]
        if not account.startswith("Liabilities:"):
            raise LoanProblem(f"{account}: loan labels go on a Liabilities account")
        if not isinstance(rate, D) or not 0 < rate < 100:
            raise LoanProblem(f"{account}: loan_rate must be a yearly percentage, such as 6.5")
        if not isinstance(payment, data.Amount) or payment.currency != "USD" or not payment.number or payment.number <= 0:
            raise LoanProblem(f"{account}: loan_payment must be an amount in USD, such as 1000.00 USD")
        loan = Loan(account, (rate / 1200).quantize(RATE_PLACES, ROUND_HALF_UP), payment.number,
                    meta["loan_waiting"], meta["loan_interest"], meta.get("loan_escrow"))
        for name in filter(None, (loan.waiting, loan.interest, loan.escrow)):
            if name not in opened:
                raise LoanProblem(f"{account}: the ledger doesn't open {name}")
        if any(loan.waiting == other.waiting for other in out):
            raise LoanProblem(f"{loan.waiting} is used by two loans; give each its own")
        out.append(loan)
    return out


def accounts(entries) -> set[str]:
    """Accounts the lender keeps: each loan with terms, and its escrow."""
    terms = [e for e in entries if isinstance(e, data.Open) and "loan_rate" in e.meta]
    return {a for e in terms for a in (e.account, e.meta.get("loan_escrow")) if a}


def plan_loans(ledger: Ledger) -> LoanPlan:
    plan = LoanPlan()
    for loan in read_loans(ledger.entries):
        owed = D(0)
        last: tuple[date, D] | None = None  # the previous regular payment, and its escrow
        for n, t in enumerate(ledger.transactions):
            waiting = [p for p in t.postings if p.account == loan.waiting]
            if not waiting:
                change = _sum(t, loan.account)
                owed -= change
                if change > 0 and _sum(t, loan.interest) > 0:
                    last = t.date, _sum(t, loan.escrow)
                continue
            result = _split(ledger, loan, t, waiting[0], owed, last)
            if isinstance(result, str):
                later = sum(any(p.account == loan.waiting for p in x.postings) for x in ledger.transactions[n + 1:])
                plan.ask.append(f"{t.date} payment on {loan.account}: {result}. Split it by hand"
                                + (f"; {later} later ones wait for it" if later else ""))
                break
            before = last[1] if last else None
            if result.escrow != before and (result.escrow or before):
                was = f"was {money(before)}" if before is not None else "this is the first"
                plan.notes.append(f"{t.date}: escrow for {loan.account} is {money(result.escrow)}; {was}")
            plan.splits.append(result)
            owed -= result.principal
            last = t.date, result.escrow
    return plan


def _sum(txn, account: str | None) -> D:
    return sum((p.units.number for p in txn.postings if p.account == account and p.units.currency == "USD"), D(0))


def _split(ledger: Ledger, loan: Loan, txn, posting, owed: D, last: tuple[date, D] | None) -> Split | str:
    """The split, or why this payment needs a person."""
    paid = posting.units.number
    if len(txn.postings) != 2 or posting.units.currency != "USD" or paid <= 0 or ledger.labels(posting):
        return "it isn't a plain payment"
    if last and (txn.date - last[0]).days not in DAYS_APART:
        return f"it's {(txn.date - last[0]).days} days after the one before, on {last[0]}"
    interest = (owed * loan.rate).quantize(CENT, ROUND_HALF_UP)
    principal, escrow = loan.payment - interest, paid - loan.payment
    if owed <= 0:
        return "the ledger shows nothing owed"
    if principal <= 0:
        return f"the regular payment doesn't cover {money(interest)} of interest"
    if principal > owed or (principal == owed and paid >= loan.payment):
        return f"only {money(owed)} is owed, so it's the last one"
    if escrow < 0:
        return f"it's {money(-escrow)} less than the regular payment"
    if escrow and not loan.escrow:
        return f"it's {money(escrow)} more than the regular payment, and the loan has no loan_escrow account"
    if last and abs(escrow - last[1]) > loan.payment * ESCROW_CHANGE:
        return f"{money(escrow)} would be escrow, but it was {money(last[1])} before; it may include extra principal"
    return Split(txn, posting, loan, interest, principal, escrow)


def apply_loans(ledger: Ledger, plan: LoanPlan) -> None:
    for s in plan.splits:
        ledger.posting(s.posting, account=s.loan.interest, units=f"{money(s.interest)} USD")
        parts = [(s.loan.escrow, s.escrow)] if s.escrow else []
        ledger.append(s.txn, "".join(f"  {account}  {money(amount)} USD\n" for account, amount in (*parts, (s.loan.account, s.principal))))
        ledger.flag(s.txn, "!")  # the loan's side isn't proven yet
