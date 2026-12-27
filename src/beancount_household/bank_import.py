"""Bring downloaded bank files into a ledger, in steps you can review and repeat.

`rows` adds what the ledger doesn't have, and puts the bank's ID on what it does. `transfers` joins the two halves of
each transfer. `loans` splits payments on loans that have terms. `reconcile` adds bank balances, then marks the entries
whose numbers are proven. Each step prints what it would do, and changes nothing without `--write`. Running a step
again adds nothing.

When a match isn't certain, the step says so and leaves the money visible. It never picks one.
"""

import itertools
import re
import tomllib
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal as D
from pathlib import Path
from typing import Any

from beancount.core import data

from . import bank_files, household, loans, status
from .bank_files import Row, Statement
from .ledger_edit import Ledger, money, quote, quote_exact

MATCH_DAYS = 6  # a bank row and the entry for it can be this far apart
TRANSFER_DAYS = 7  # and the two halves of a transfer, this far


class ImportProblem(ValueError):
    """Something to fix before importing."""


@dataclass
class Account:
    account: str
    files: list[str] = field(default_factory=list)
    names: str = ""  # a pattern for how other banks' records name this account's bank
    number: str = ""  # the ending in the file, when it isn't the ending in the ledger
    balance: D | None = None
    balance_date: date | None = None


@dataclass
class Place:
    text: re.Pattern
    account: str
    waiting: bool


@dataclass
class Config:
    ledger: Path
    folder: Path
    accounts: list[Account]
    places: list[Place]
    since: date
    never: re.Pattern | None  # text that is never a transfer, such as an employer's name
    pairs: list[tuple[str, str]]  # approved by hand: bank IDs, or "ace:123" for an entry from AceMoney without one


def load_config(path) -> Config:
    path = Path(path)
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"), parse_float=D)
        accounts = [Account(**a) for a in raw.pop("account")]
        places = [Place(re.compile(p["text"], re.IGNORECASE), p["account"], ":Uncategorized:" in p["account"]) for p in raw.pop("place", ())]
        transfers = raw.pop("transfers", {})
        never = transfers.pop("never", None)
        config = Config(path.parent / raw.pop("ledger"), path.parent / raw.pop("folder"), accounts, places,
                        transfers.pop("since", date.min), re.compile(never, re.IGNORECASE) if never else None,
                        [(a, b) for a, b in transfers.pop("pairs", ())])
    except (OSError, KeyError, TypeError, ValueError, re.error) as e:
        raise ImportProblem(f"{path}: {type(e).__name__}: {e}") from e
    if raw or transfers:
        raise ImportProblem(f"{path}: unknown setting {', '.join((*raw, *transfers))}")
    for a in accounts:
        if (a.balance is None) != (a.balance_date is None):
            raise ImportProblem(f"{path}: {a.account} needs both balance and balance_date, or neither")
        if a.balance is not None:
            a.balance = D(a.balance)
    return config


# -- reading --


@dataclass
class Source:
    """Everything the files say about one account."""

    account: Account
    rows: list[Row]
    balance: D | None
    balance_date: date | None
    notes: list[str]


def _ending_differs(statement: Statement, ending: str) -> bool:
    groups = re.findall(r"\d{4,}", statement.number)
    return bool(ending and groups) and not any(g.endswith(ending) for g in groups)


def read_all(config: Config, ledger: Ledger) -> list[Source]:
    opened = {e.account: e.meta for e in ledger.entries if isinstance(e, data.Open)}
    out, used = [], set()
    for account in config.accounts:
        if account.account not in opened:
            raise ImportProblem(f"the ledger doesn't open {account.account}")
        ending = account.number or re.sub(r"\D", "", str(opened[account.account].get("number", "")))[-4:]
        statements: list[Statement] = []
        for pattern in account.files:
            paths = sorted(config.folder.glob(pattern))
            if not paths:
                raise ImportProblem(f"{account.account}: no file matches {pattern}")
            for path in paths:
                if path in used:
                    raise ImportProblem(f"{path.name} is listed for two accounts")
                used.add(path)
                statement = bank_files.read(path)
                if _ending_differs(statement, ending):
                    raise ImportProblem(f"{path.name} is for {statement.number}, but {account.account} ends in {ending}")
                statements.append(statement)
        out.append(_combine(account, statements))
    return out


def _combine(account: Account, statements: list[Statement]) -> Source:
    rows: dict[str, Row] = {}
    for s in statements:
        for r in s.rows:
            old = rows.setdefault(r.bank_id, r)
            if (old.date, old.amount) != (r.date, r.amount):
                raise ImportProblem(f"{s.source}: bank ID {r.bank_id} is {r.date} {r.amount}, but another file has {old.date} {old.amount}")
    running = sorted((s for s in statements if s.opening is not None), key=lambda s: min(r.date for r in s.rows))
    for a, b in itertools.pairwise(running):
        if max(r.date for r in a.rows) < min(r.date for r in b.rows) and a.balance != b.opening:
            raise ImportProblem(f"{a.source} ends at {a.balance}, but {b.source} starts at {b.opening}; a file is missing between them")
    known = [s for s in statements if s.balance is not None and s.balance_date is not None]
    latest = max(known, key=lambda s: s.balance_date or date.min, default=None)
    balance, when = (latest.balance, latest.balance_date) if latest else (None, None)
    if account.balance is not None:
        if balance is not None and account.balance_date == when and account.balance != balance:
            raise ImportProblem(f"{account.account}: you gave {account.balance} on {when}, but its file says {balance}")
        balance, when = account.balance, account.balance_date
    return Source(account, sorted(rows.values(), key=lambda r: (r.date, r.bank_id)), balance, when, [n for s in statements for n in s.notes])


# -- step 1: rows --


@dataclass
class RowPlan:
    known: int = 0
    matched: list = field(default_factory=list)  # (source, row, transaction, posting)
    covered: list = field(default_factory=list)  # (source, row, transaction): booked another way, such as one reinvested dividend
    added: list = field(default_factory=list)  # (source, row)
    unexplained: list[str] = field(default_factory=list)


def pair_closest(left, right, days: int):
    """Pair equal amounts one to one, closest dates first. Items are (date, amount, thing)."""
    by_amount = defaultdict(list)
    for j, r in enumerate(right):
        by_amount[r[1]].append(j)
    options = sorted((abs((right[j][0] - item[0]).days), i, j) for i, item in enumerate(left) for j in by_amount[item[1]]
                     if abs((right[j][0] - item[0]).days) <= days)
    a: dict[int, int] = {}
    b: dict[int, int] = {}
    for _, i, j in options:
        if i not in a and j not in b:
            a[i], b[j] = j, i
    return a, b


def _ids(ledger: Ledger, account: str) -> dict[str, tuple]:
    """Bank IDs already recorded for an account. A fund's rows can be recorded on its shares or its income."""
    out = {}
    for t in ledger.transactions:
        if any(status.under(p.account, account) for p in t.postings):
            for p in t.postings:
                if "bank_id" in p.meta and (status.under(p.account, account) or not status.own(p)):
                    out[p.meta["bank_id"]] = (t, p)
    return out


def plan_rows(ledger: Ledger, sources: list[Source]) -> RowPlan:
    plan = RowPlan()
    for s in sources:
        name, known = s.account.account, _ids(ledger, s.account.account)
        fresh = []
        for r in s.rows:
            if r.bank_id not in known:
                fresh.append(r)
                continue
            plan.known += 1
            t, p = known[r.bank_id]
            if p.account == name and p.units.number != r.amount:
                plan.unexplained.append(f"{name}: bank ID {r.bank_id} is {r.amount} in the file, but {p.units.number} in the ledger on {t.date}")
        mine = [(p.meta.get("bank_date", t.date), p.units.number, (t, p)) for t in ledger.transactions for p in t.postings
                if p.account == name and p.units.currency == "USD" and "bank_id" not in p.meta]
        a, b = pair_closest([(r.date, r.amount, r) for r in fresh], mine, MATCH_DAYS)
        plan.matched += [(s, fresh[i], *mine[j][2]) for i, j in sorted(a.items())]
        rest = [r for i, r in enumerate(fresh) if i not in a]
        reinvested = _reinvested(ledger, name, rest)
        plan.covered += [(s, r, t, p) for r, t, p in reinvested]
        done = {r.bank_id for r, _, _ in reinvested}
        plan.added += [(s, r) for r in rest if r.bank_id not in done]
        if s.rows:
            first, last = s.rows[0].date, s.rows[-1].date
            for j, (when, amount, (t, _)) in enumerate(mine):
                # near the start, an entry's bank row may be just before the file begins
                if j not in b and first + timedelta(MATCH_DAYS) < when <= last:
                    plan.unexplained.append(f"{name}: {when} {amount} {status.text(t)!r} is in the ledger, but not in the bank's file")
    return plan


def _reinvested(ledger: Ledger, name: str, rows: list[Row]):
    """A dividend and its reinvestment are two bank rows that cancel out. A ledger can have them as one entry without cash."""
    out = []
    taken: set[Any] = set()
    for bought in rows:
        if not bought.symbol or bought.shares <= 0:
            continue
        paid = next((r for r in rows if r.date == bought.date and r.amount == -bought.amount and not r.shares and r.bank_id not in taken), None)
        if not paid:
            continue
        for t in ledger.transactions:
            holding = next((p for p in t.postings if p.account == f"{name}:{bought.symbol}" and p.units.number == bought.shares), None)
            income = next((p for p in t.postings if p.account.startswith("Income:") and p.units.number == bought.amount), None)
            if (holding and income and abs((t.date - bought.date).days) <= MATCH_DAYS and id(t) not in taken and "bank_id" not in holding.meta
                    and not any(p.account == name for p in t.postings)):
                out += [(bought, t, holding), (paid, t, income)]
                taken.update((id(t), paid.bank_id))
                break
    return out


def other_side(row: Row, account: str, places: list[Place]) -> tuple[str, str]:
    """The account and amount for the other side of a new row."""
    if row.symbol:
        # Shares can move at a price, so the money is kept exact with a total.
        return f"{account}:{row.symbol}", f"{money(row.shares)} {row.symbol} @@ {money(abs(row.amount))} USD"
    for place in places:
        if place.text.search(row.text):
            return place.account, f"{money(-row.amount)} USD"
    return ("Expenses" if row.amount < 0 else "Income") + ":Uncategorized", f"{money(-row.amount)} USD"


def apply_rows(ledger: Ledger, plan: RowPlan, places: list[Place]) -> None:
    for _, row, txn, posting in plan.matched + plan.covered:
        ledger.label(posting, "bank_id", row.bank_id, on_posting=True)
        if row.date != txn.date and status.own(posting):
            ledger.label(posting, "bank_date", row.date, on_posting=True)
    for s, row in plan.added:
        account, amount = other_side(row, s.account.account, places)
        ledger.insert(row.date, "\n".join((
            f"{row.date} ! {quote(row.payee)} {quote(row.memo)}", f"  {s.account.account}  {money(row.amount)} USD",
            f"    bank_id: {quote_exact(row.bank_id)}", f"  {account}  {amount}")))


# -- step 2: transfers --


@dataclass
class Half:
    """One side of a possible transfer: money in or out of one account, with nothing known about the other side."""

    txn: Any
    posting: Any
    when: date  # the bank's date
    amount: D
    account: str
    text: str


@dataclass
class TransferPlan:
    pairs: list[tuple[Half, Half]] = field(default_factory=list)  # (from, to)
    ask: list[str] = field(default_factory=list)


def _name(h: Half) -> str:
    return h.posting.meta.get("bank_id") or f"ace:{h.txn.meta.get('ace_id')}"


def halves(ledger: Ledger, config: Config) -> list[Half]:
    names = {a.account for a in config.accounts}
    out = []
    for t in ledger.transactions:
        if len(t.postings) != 2 or t.date < config.since:
            continue
        for p, q in (t.postings, t.postings[::-1]):
            if p.account in names and q.account.endswith(":Uncategorized") and p.units.currency == "USD" and p.units.number:
                out.append(Half(t, p, p.meta.get("bank_date", t.date), p.units.number, p.account, status.text(t)))
    return out


def plan_transfers(ledger: Ledger, config: Config) -> TransferPlan:
    plan = TransferPlan()
    accounts = {a.account: a for a in config.accounts}
    pool = halves(ledger, config)
    by_id = {h.posting.meta["bank_id"]: h for h in pool if "bank_id" in h.posting.meta}
    by_id |= {f"ace:{h.txn.meta['ace_id']}": h for h in pool if "ace_id" in h.txn.meta}
    done: set[int] = set()
    recorded = {p.meta["bank_id"] for t in ledger.transactions for p in t.postings if "bank_id" in p.meta}
    recorded |= {f"ace:{x.meta['ace_id']}" for t in ledger.transactions for x in (t, *t.postings) if "ace_id" in x.meta}
    for a, b in config.pairs:
        if a in by_id and b in by_id:
            x, y = sorted((by_id[a], by_id[b]), key=lambda h: h.amount)
            if x.amount != -y.amount or x.account == y.account:
                raise ImportProblem(f"the approved pair {a} and {b} isn't one transfer: {x.amount} and {y.amount}")
            plan.pairs.append((x, y))
            done.update((id(x), id(y)))
        elif not {a, b} <= recorded:
            raise ImportProblem(f"the approved pair {a} and {b} isn't in the ledger")

    def eligible(h: Half) -> bool:
        return id(h) not in done and bool(status.TRANSFER_WORDS.search(h.text)) and not (config.never and config.never.search(h.text))

    sent, options, wanted = defaultdict(list), defaultdict(list), defaultdict(list)
    for h in filter(eligible, pool):
        if h.amount < 0:
            sent[-h.amount].append(h)
    arrivals = [h for h in pool if eligible(h) and h.amount > 0]
    for i, h in enumerate(arrivals):
        for s in sent[h.amount]:
            named = accounts[h.account].names
            # A payment to a card has to name the card's bank. Amount and date alone aren't enough.
            card = h.account.startswith("Liabilities:")
            if (s.account != h.account and abs((s.when - h.when).days) <= TRANSFER_DAYS
                    and (not card or (named and re.search(named, s.text, re.IGNORECASE)))):
                options[i].append(s)
                wanted[id(s)].append(i)
    for i, found in options.items():
        h = arrivals[i]
        if len(found) == 1 and len(wanted[id(found[0])]) == 1:
            plan.pairs.append((found[0], h))
        else:
            plan.ask.append(f"{h.when} {h.amount} into {h.account} could be from any of: "
                            + "; ".join(f"{s.when} {s.account} {_name(s)}" for s in found)
                            + f" (this one is {_name(h)})")
    return plan


def balance_dates(ledger: Ledger) -> dict[str, list[date]]:
    out = defaultdict(list)
    for e in ledger.entries:
        if isinstance(e, data.Balance):
            out[e.account].append(e.date)
    return out


def open_days(ledger: Ledger) -> dict[str, tuple[date, date]]:
    closed = {e.account: e.date for e in ledger.entries if isinstance(e, data.Close)}
    return {e.account: (e.date, closed.get(e.account, date.max)) for e in ledger.entries if isinstance(e, data.Open)}


def common_date(parts: list[tuple[str, date]], balances: dict[str, list[date]], opened: dict[str, tuple[date, date]]) -> date | None:
    """One date for money that several accounts recorded on their own days.

    The earliest, unless an account isn't open yet, or it moves money across a bank balance. Then the next, or None if
    every date has a problem.
    """
    for day in sorted({when for _, when in parts}):
        if any(not opened[account][0] <= day <= opened[account][1] for account, _ in parts):
            continue
        if not any(min(day, when) < d <= max(day, when) for account, when in parts for d in balances.get(account, ())):
            return day
    return None


def apply_transfers(ledger: Ledger, plan: TransferPlan) -> None:
    balances, opened = balance_dates(ledger), open_days(ledger)
    for sent, got in list(plan.pairs):
        day = common_date([(sent.account, sent.when), (got.account, got.when)], balances, opened)
        if day is None:
            plan.pairs.remove((sent, got))
            plan.ask.append(f"{sent.when} {sent.amount} from {sent.account} to {got.account} can't take either date: one crosses a bank balance or a day the account wasn't open")
            continue
        ledger.insert(day, _joined(ledger, sent, got, day))
        ledger.delete(sent.txn)
        ledger.delete(got.txn)


def _joined(ledger: Ledger, sent: Half, got: Half, day: date) -> str:
    """One entry for both halves. It reads as the side that paid, and keeps everything each bank said."""
    head: dict[str, str] = {}
    out = []
    for h in (sent, got):
        other = next(p for p in h.txn.postings if p is not h.posting)
        if discarded := ledger.labels(other):
            keys = ", ".join(discarded)
            raise ImportProblem(f"{h.txn.date}: joining would lose {keys} on the uncategorized posting; join by hand")
        labels = ledger.labels(h.posting)
        for k, v in ledger.labels(h.txn).items():
            if k == "ace_id":
                if k in labels:
                    raise ImportProblem(f"{h.txn.date}: both the transaction and its posting have an ace_id; join by hand")
                labels[k] = v  # on its own side, so each keeps the line AceMoney imported
            elif head.setdefault(k, v) != v:
                raise ImportProblem(f"{h.txn.date}: the two halves have a different {k}; join them by hand")
        if h.when != day:
            labels.setdefault("bank_date", h.when.isoformat())
        if h is got and h.text:
            labels.setdefault("bank_text", quote(h.text))
        out.append(f"  {h.account}  {money(h.amount)} USD")
        out += [f"    {k}: {v}" for k, v in labels.items()]
    lines = [f"{day} ! {quote(sent.txn.payee)} {quote(sent.txn.narration)}", *(f"  {k}: {v}" for k, v in head.items())]
    return "\n".join(lines + out)


# -- step 3: reconcile --


@dataclass
class ReconcilePlan:
    balances: list[tuple[date, str, D]] = field(default_factory=list)
    proven: list = field(default_factory=list)  # `!` becomes `*`
    unproven: list = field(default_factory=list)  # `*` becomes `!`
    reasons: Counter = field(default_factory=Counter)


def balance_day(s: Source) -> date:
    """Beancount checks at the start of the day. Only a row posted on the balance date moves the check to the next day."""
    assert s.balance_date is not None
    if any(r.date == s.balance_date for r in s.rows):
        return s.balance_date + timedelta(days=1)
    return s.balance_date


def plan_reconcile(ledger: Ledger, sources: list[Source], settings: household.Household) -> ReconcilePlan:
    if not settings.statements:
        raise ImportProblem("set `statements` in household.toml first, to say which accounts get statements")
    plan = ReconcilePlan()
    have = {(e.date, e.account) for e in ledger.entries if isinstance(e, data.Balance)}
    totals: dict[str, list[tuple[date, D]]] = defaultdict(list)
    for t in ledger.transactions:
        for p in t.postings:
            if p.units.currency == "USD":
                totals[p.account].append((t.date, p.units.number))
    proof = status.Proof(ledger.entries, settings)
    for s in sources:
        if s.balance is None:
            continue
        day, name = balance_day(s), s.account.account
        total = sum((n for d, n in totals[name] if d < day), D(0))
        if total != s.balance:
            raise ImportProblem(f"{name}: the bank says {s.balance} on {s.balance_date}, but the ledger has {total}")
        if (day, name) not in have:
            plan.balances.append((day, name, s.balance))
        proof.through[name, "USD"] = max(day, proof.through.get((name, "USD"), day))
    for t in ledger.transactions:
        half = t.flag == "*" and any(p.flag == "!" and status.own(p) for p in t.postings)
        if t.flag != "!" and not half:
            continue
        missing = proof.missing(t)
        plan.reasons.update({re.sub(r"(for|from) \S+", r"\1 an account", m) for m in missing})
        if t.flag == "!" and not missing:
            plan.proven.append(t)
        elif half and missing:
            plan.unproven.append(t)
        elif half:
            plan.proven.append(t)
    return plan


def apply_reconcile(ledger: Ledger, plan: ReconcilePlan) -> None:
    for day, account, amount in plan.balances:
        ledger.insert(day, f"{day} balance {account}  {money(amount)} ~ 0.00 USD")
    for t in plan.proven:
        ledger.flag(t, "*")
        for p in t.postings:
            if p.flag == "!" and status.own(p):
                ledger.posting(p, flag=None)
    for t in plan.unproven:
        ledger.flag(t, "!")


# -- commands --


def run(step: str, config_file, write: bool) -> list[str]:
    """Print what a step would do, and do it if asked. Returns what needs an answer."""
    config = load_config(config_file)
    ledger = Ledger(config.ledger)
    questions: list[str] = []
    if step == "transfers":
        transfers = plan_transfers(ledger, config)
        apply_transfers(ledger, transfers)
        questions = transfers.ask
        print(f"{len(transfers.pairs)} transfers joined, {sum((h.amount for _, h in transfers.pairs), D(0))} USD; {len(questions)} to ask about")
    elif step == "loans":
        payments = loans.plan_loans(ledger)
        loans.apply_loans(ledger, payments)
        questions = payments.ask
        for note in payments.notes:
            print(f"note: {note}")
        print(f"{len(payments.splits)} loan payments split; {len(questions)} to ask about")
    else:
        sources = read_all(config, ledger)
        for note in (n for s in sources for n in s.notes):
            print(f"note: {note}")
        if step == "rows":
            rows = plan_rows(ledger, sources)
            apply_rows(ledger, rows, config.places)
            questions = rows.unexplained
            total = sum(len(s.rows) for s in sources)
            for s in sources:
                n = [sum(x[0] is s for x in group) for group in (rows.matched, rows.covered, rows.added)]
                print(f"{s.account.account}: {len(s.rows)} rows; {n[0]} matched, {n[1]} booked another way, {n[2]} new")
            counted = rows.known + len(rows.matched) + len(rows.covered) + len(rows.added)
            print(f"{total} rows = {rows.known} already imported + {len(rows.matched)} matched + {len(rows.covered)} booked another way + {len(rows.added)} new")
            if counted != total:
                raise ImportProblem(f"only {counted} of {total} rows are accounted for")
        else:
            settings = household.load(ledger.main)
            plan = plan_reconcile(ledger, sources, settings)
            apply_reconcile(ledger, plan)
            print(f"{len(plan.balances)} balances added; {len(plan.proven)} entries proven; {len(plan.unproven)} no longer marked reconciled")
            for reason, count in plan.reasons.most_common():
                print(f"still `!`: {count} {reason}")
    if write:
        print(f"changed {ledger.write()} files")
    else:
        print(ledger.diff() or "nothing to change", end="\n")
        print("nothing was changed; add --write to do it")
    return questions
