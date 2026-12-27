"""Put pay stubs into a ledger, replacing the bank deposits they explain.

One stub becomes one entry with every deposit, tax and deduction. Each deposit keeps its own bank ID, date and text,
so an account still adds up to the bank's balance. A stub whose pay is already split gets a `paystub` label, plus any
employer contributions it lacks. If anything about any stub doesn't fit, nothing is changed.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal as D
from pathlib import Path

from .bank_import import balance_dates, common_date, open_days
from .entries import BENEFITS, employer_for, legs
from .ledger_edit import Ledger, money, quote
from .paystubs import Stub, StubError, read

DAYS = 6  # a deposit can post this long before or after the check date


@dataclass
class Leg:
    account: str
    amount: D
    when: date | None = None
    labels: list[tuple[str, str]] = field(default_factory=list)  # as written in the file


@dataclass
class Result:
    counts: Counter = field(default_factory=Counter)
    problems: list[str] = field(default_factory=list)


class PayImport:
    def __init__(self, ledger: Ledger, config: dict):
        self.ledger, self.config = ledger, config
        if "waiting" not in config:
            raise StubError('the config needs `waiting`, the account that holds pay without a stub, such as "Income:Uncategorized:Paycheck"')
        self.exceptions: dict[tuple[date, str], dict] = {}
        for item in config.get("deposit", ()):
            if not {"check_date", "bank"} <= set(item) <= {"check_date", "bank", "account"}:
                raise StubError("each [[deposit]] needs check_date and bank, and can have account")
            self.exceptions[item["check_date"], item["bank"]] = item
        self.balances, self.open = balance_dates(ledger), open_days(ledger)
        self.used: set[int] = set()
        banks = set(config["banks"].values())
        self.waiting = [(t, p) for t in ledger.transactions if len(t.postings) == 2 and any(q.account == config["waiting"] for q in t.postings)
                        for p in t.postings if p.account in banks]
        self.known = {t.meta["paystub"]: t for t in ledger.transactions if "paystub" in t.meta}

    def _deposit(self, stub: Stub, last4: str, account: str, amount: D, split_problem: str) -> Leg:
        exception = self.exceptions.get((stub.check_date, last4))
        near = [(abs((_posted(t, p) - stub.check_date).days), _posted(t, p), n) for n, (t, p) in enumerate(self.waiting)
                if id(t) not in self.used and p.account == account and p.units.number == amount and p.units.currency == "USD"]
        near = sorted(x for x in near if x[0] <= DAYS)
        if exception and near:
            raise StubError(f"{_where(stub)}: the ledger has the {amount} deposit to {account} that [[deposit]] says is missing")
        if exception and "account" in exception:
            return Leg(exception["account"], amount, None, [("memo", quote(f"Deposit to {account} was returned"))])
        if exception:
            return Leg(account, amount, None, [("from", quote("pay stub; no bank record"))])
        if not near:
            if split_problem:
                raise StubError(f"{_where(stub)}: {split_problem}")
            raise StubError(f"{_where(stub)}: no uncategorized deposit of {amount} to {account} within {DAYS} days. "
                            "If the bank never showed it, add it under [[deposit]]")
        txn, posting = self.waiting[near[0][2]]
        kept, whole = self.ledger.labels(posting), self.ledger.labels(txn)
        other = next(q for q in txn.postings if q is not posting)
        if not set(whole) <= {"ace_id", "bank_id"} or set(whole) & set(kept) or self.ledger.labels(other):
            raise StubError(f"{_where(stub)}: the deposit on {txn.date} has labels that would be lost; move them first")
        labels = [(k, v) for k, v in (whole | kept).items() if k not in ("bank_date", "bank_text")]
        labels.append(("bank_text", kept.get("bank_text") or quote(_said(txn))))
        self.used.add(id(txn))
        self.ledger.delete(txn)
        return Leg(account, amount, _posted(txn, posting), labels)

    def _split_already(self, stub: Stub):
        """Find a USD split, keeping a currency error in case there are no matching USD deposits."""
        gross = employer_for(stub, self.config)["gross"]
        paid: dict[str, D] = defaultdict(D)
        for last4, amount in stub.deposits:
            paid[self.config["banks"][last4]] += amount
        near, foreign = [], []
        for t in self.ledger.transactions:
            days = abs((t.date - stub.check_date).days)
            if id(t) in self.used or "paystub" in t.meta or days > DAYS:
                continue
            totals = _totals(t)
            if not any(gross in have for have in totals.values()):
                continue
            if not all(_possible_deposit(totals, a, v) for a, v in paid.items()):
                continue
            if mismatch := _currency_problem(totals):
                foreign.append((days, t.date, mismatch))
            else:
                near.append((days, t.date, id(t), t, totals["USD"]))
        if near:
            return min(near, key=lambda x: x[:3])[3:], ""
        if foreign:
            _, day, mismatch = min(foreign)
            return None, f"the entry on {day} doesn't match the stub: {mismatch}"
        return None, ""

    def add(self, stub: Stub) -> str:
        """Plan one stub. Returns what was done with it."""
        source, parts = _where(stub), legs(stub, self.config)
        want: Counter = Counter()
        for a, v, _ in parts:
            want[a] += v
        if source in self.known:
            expected = want.copy()
            for last4, amount in stub.deposits:
                exception = self.exceptions.get((stub.check_date, last4), {})
                if "account" in exception:
                    expected[self.config["banks"][last4]] -= amount
                    expected[exception["account"]] += amount
            totals = _totals(self.known[source])
            if mismatch := _currency_problem(totals):
                raise StubError(f"{source}: the ledger's entry differs from the stub: {mismatch}")
            if _nonzero(expected) != _nonzero(totals["USD"]):
                raise StubError(f"{source}: the ledger's entry differs from the stub")
            return "already in the ledger"
        found, split_problem = self._split_already(stub)
        if found:
            return self._complete(stub, source, parts, want, *found)
        if split_problem and not stub.deposits:
            raise StubError(f"{source}: {split_problem}")
        paid = [self._deposit(stub, n, self.config["banks"][n], a, split_problem) for n, a in stub.deposits]
        rest = parts[len(stub.deposits):]
        dated = [(x.account, x.when) for x in paid if x.when]
        day = common_date(dated or [(x.account, stub.check_date) for x in paid], self.balances, self.open)
        if day is None:
            raise StubError(f"{source}: no date suits every deposit, because of a bank balance or a day an account wasn't open")
        out = [f"{day} ! {quote(employer_for(stub, self.config)['payee'])} {quote(f'Paycheck {stub.check_date}')}", f"  paystub: {quote(source)}"]
        for x in paid:
            out.append(f"  {x.account}  {money(x.amount)} USD")
            if x.when and x.when != day:
                out.append(f"    bank_date: {x.when}")
            out += [f"    {k}: {v}" for k, v in x.labels]
        self.ledger.insert(day, "\n".join(out + _lines(rest)))
        return "entered"

    def _complete(self, stub: Stub, source: str, parts, want: Counter, txn, have: Counter) -> str:
        employer = employer_for(stub, self.config)["employer_match"]
        missing = Counter(want)
        missing.subtract(have)
        benefits = {k for k, v in stub.current.get(BENEFITS, {}).items() if v}
        # legs() puts each employer contribution straight after the account it went to
        extra = [x for n, x in enumerate(parts) if x[2] in benefits and employer in (x[0], *(y[0] for y in parts[n + 1:n + 2]))]
        added: Counter = Counter()
        for a, v, _ in extra:
            added[a] += v
        gaps = _nonzero(missing)
        if gaps and gaps != _nonzero(added):
            detail = ", ".join(f"{a} {have[a]}, not {want[a]}" for a in sorted(gaps))
            raise StubError(f"{source}: the entry on {txn.date} doesn't match the stub: {detail}")
        self.used.add(id(txn))
        self.ledger.label(txn, "paystub", source, False)
        if gaps:
            self.ledger.append(txn, "\n".join(_lines(extra)) + "\n")
            return "already split; employer contributions added"
        return "already split; labelled"


def _where(stub: Stub) -> str:
    return f"{Path(stub.source).name} p{stub.page}"


def _posted(txn, posting) -> date:
    return posting.meta.get("bank_date", txn.date)


def _said(txn) -> str:
    """What the bank called it. Some banks repeat the same text in both places."""
    return " ".join(dict.fromkeys(x for x in (txn.payee, txn.narration) if x))


def _totals(txn) -> dict[str, Counter]:
    out: dict[str, Counter] = defaultdict(Counter)
    for p in txn.postings:
        out[p.units.currency][p.account] += p.units.number
    return out


def _possible_deposit(totals: dict[str, Counter], account: str, amount: D) -> bool:
    # A mixed account can only lead to a currency diagnostic. Its amounts cannot be added.
    amounts = [have[account] for have in totals.values() if account in have]
    if not amounts:
        return amount == 0
    return len(amounts) > 1 or amount in amounts


def _currency_problem(totals: dict[str, Counter]) -> str:
    foreign = sorted(totals.keys() - {"USD"})
    return f"expected USD, found {', '.join(foreign)}" if foreign else ""


def _nonzero(totals: Counter) -> dict[str, D]:
    return {k: D(v) for k, v in totals.items() if v}


def _lines(parts) -> list[str]:
    out = []
    for account, amount, line in parts:
        out.append(f"  {account}  {money(amount)} USD")
        if line:
            out.append(f"    line: {quote(line)}")
    return out


def run(files, config: dict, main, write: bool) -> list[str]:
    """Print what entering these stubs would do, and do it if asked. Returns problems; with any, nothing is written."""
    ledger, result = Ledger(main), Result()
    plan = PayImport(ledger, config)
    stubs: list[Stub] = []
    for f in files:
        try:
            stubs += read(f)
        except StubError as e:
            result.problems.append(str(e))
    for name, n in Counter(_where(s) for s in stubs).items():
        if n > 1:
            result.problems.append(f"{name}: two files with this name; `paystub` labels need to tell them apart")
    for stub in sorted(stubs, key=lambda s: s.check_date):
        try:
            result.counts[plan.add(stub)] += 1
        except StubError as e:
            result.problems.append(str(e))
    print(f"{len(stubs)} pay stubs: " + ", ".join(f"{n} {k}" for k, n in sorted(result.counts.items())))
    if result.problems:
        print("nothing was changed")
    elif write:
        print(f"changed {ledger.write()} files; run `bank reconcile` to mark what is proven")
    else:
        print(ledger.diff() or "nothing to change")
        print("nothing was changed; add --write to do it")
    return result.problems
