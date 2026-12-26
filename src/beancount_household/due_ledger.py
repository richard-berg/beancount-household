"""Read-only figures for due. Keep the typed records separate from the view."""

import glob
from decimal import Decimal

from beancount import loader
from beancount.core import data
from beancount.ops import validation
from beancount.parser import booking, parser

from . import due


class LedgerError(ValueError):
    pass


def _read(path):
    """Parse includes and validate with Beancount, without a disk cache or running user-supplied code."""
    pending = [path.resolve()]
    seen = set()
    entries = []
    options = []
    while pending:
        current = pending.pop()
        if current in seen or not current.is_file():
            raise LedgerError("missing or repeated ledger file")
        seen.add(current)
        batch, errors, settings = parser.parse_file(str(current))
        if errors:
            raise LedgerError("ledger has parse errors")
        if any(name != "beancount_household.plugins.owner" for name, _ in settings["plugin"]):
            raise LedgerError("ledger requests an unsupported plugin")
        for pattern in settings["include"]:
            matches = glob.glob(pattern, root_dir=current.parent)
            if not matches:
                raise LedgerError("missing ledger include")
            pending.extend((current.parent / name).resolve() for name in matches)
        entries.extend(batch)
        options.append(settings)

    settings = loader.aggregate_options_map(options[0], options[1:])
    entries, errors = booking.book(data.sorted(entries), settings)
    if errors:
        raise LedgerError("ledger has booking errors")
    entries, errors = loader.run_transformations(entries, [], settings, None)
    if errors or validation.validate(entries, settings):
        raise LedgerError("ledger has errors")
    return entries


def figures(path, items, today, *, statement=False):
    """Return display items and warnings. Statements never receive raw ledger diagnostics."""
    if statement and not any("link" in item for item in items):
        return items, []
    try:
        transactions = [t for t in _read(path) if isinstance(t, data.Transaction) and t.date <= today]
    except (OSError, ValueError, ArithmeticError, RuntimeError) as e:
        reason = str(e) if isinstance(e, LedgerError) else "cannot read ledger"
        return items, [f"{reason}, using typed figures"]
    results = []
    warnings = []
    for item in items:
        if statement and "link" not in item:
            results.append(item)
            continue
        try:
            view = dict(item)
            if "link" in item:
                view["ledger_payments"] = _payments(item, transactions)
            view["steps"] = [_progress(item, step, transactions) if "counts_account" in step else step for step in item["steps"]]
        except LedgerError as e:
            # A non-USD counted posting invalidates every calculated figure for this item.
            reason = "non-USD ledger posting" if statement else str(e)
            warnings.append(f"{item['name']}: {reason}, using typed figures")
            view = item
        results.append(view)
    return results, warnings


def _postings(transaction, account):
    for posting in transaction.postings:
        if posting.account == account or posting.account.startswith(account + ":"):
            yield posting


def _dollars(transaction, posting):
    if posting.units.currency != "USD":
        label = " ".join(filter(None, (transaction.payee, transaction.narration)))
        raise LedgerError(f"{transaction.date} {label} uses {posting.units.currency}, expected USD")
    return posting.units.number


def _payments(item, transactions):
    people = {s["name"].casefold(): s["name"] for s in item.get("shares", [])}
    payments = []
    for t in transactions:
        if item["link"] not in t.links:
            continue
        for p in _postings(t, item["account"]):
            if p.units.number >= 0:
                continue
            payment = {"date": str(t.date), "amount": -_dollars(t, p)}
            payer = (p.meta or {}).get("from", t.meta.get("from"))
            if payer is None and len(people) == 1:
                payment["from"] = next(iter(people.values()))
            elif isinstance(payer, str) and payer.casefold() in people:
                payment["from"] = people[payer.casefold()]
            payments.append(payment)
    return payments


def _progress(item, step, transactions):
    end = due.resolve(item, step)
    if end is None:
        return step
    start = due.parse_day(step["counts_from"])
    kind = step["kind"]
    latest = None
    total = Decimal(0)
    for t in transactions:
        for p in _postings(t, step["counts_account"]):
            # Even a card payment or excluded fee tells us how current the account is.
            latest = t.date
            if not start <= t.date <= end or "not-counted" in t.tags:
                continue
            if kind == "spending":
                if any(other.account.startswith(("Expenses:", "Income:")) for other in t.postings):
                    total -= _dollars(t, p)
            elif kind == "deductible":
                total += _dollars(t, p)
            elif p.units.number < 0:  # credit
                total -= _dollars(t, p)
    if latest is None or latest < start or str(latest) < step.get("progress_on", ""):
        return step
    return {**step, "progress": max(Decimal(0), total), "progress_on": str(latest), "progress_source": "ledger"}
