"""One dated list of money owed, credits, offers and deadlines, kept in a JSON file beside the ledger.

An item has steps, each with a date. A step can wait for another one, and stays quiet until that one is done.
A repeating item holds one period at a time. Finishing or skipping it moves that period to `history` and brings up the next.
The commands in due_commands.py are the way to edit the file. Every read and write goes through `validate`.
"""

import calendar
import contextlib
import copy
import datetime
import json
import os
import re
import tempfile
from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal
from pathlib import Path

from beancount.core import account

VERSION = 1
FILE_KEYS = ("version", "monthly_spending", "ledger", "items")
ITEM_KEYS = ("id", "name", "owner", "amount", "source", "state", "waiting_on", "reason", "repeats",
             "group", "shares", "payments", "link", "account", "steps", "history")
SHARE_KEYS = ("name", "amount")
PAYMENT_KEYS = ("date", "amount", "from")
STEP_KEYS = ("id", "type", "text", "date", "day", "unconfirmed", "held", "target", "kind", "progress", "progress_on",
             "counts_account", "counts_from", "after", "done")
PERIOD_KEYS = ("steps", "payments", "skipped")  # one finished or skipped period
PAST_KEYS = ("id", "date", "day", "progress", "progress_on", "counts_account", "counts_from", "done")
TYPES = ("opens", "do by", "expires", "expect by", "hold until", "check")
STATES = ("unconfirmed", "planned", "in progress", "waiting", "arrived", "given up")
DEADLINES = ("do by", "expires", "check")
WITH_TARGET = ("do by", "expires")
KINDS = ("spending", "credit", "deductible")  # what a target counts; only spending is compared with the monthly amount
REPEATS = {"monthly": 1, "quarterly": 3, "twice a year": 6, "yearly": 12, "membership year": 12}  # in months
MONTH_IS_ENOUGH = ("expect by", "hold until")
NOT_LATE = {"opens": "open now", "hold until": "free now"}  # nothing is missed when these dates pass
SECTIONS = ("Overdue", "Next 14 days", "Next 60 days", "Waiting on others", "Targets further out", "Later")

DAY = re.compile(r"(19|20|21)\d\d-\d\d-\d\d", re.ASCII)
MONTH = re.compile(r"((?:19|20|21)\d\d)-(0[1-9]|1[0-2])", re.ASCII)
RELATIVE = re.compile(r"\+([1-9]\d{0,2})([dwm])", re.ASCII)
UNITS = {"d": "day", "w": "week", "m": "month"}
AMOUNT = re.compile(r"\d+(\.\d\d)?", re.ASCII)
LINK = re.compile(r"[a-zA-Z0-9_./-]+")
SLUG = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")


class DueError(ValueError):
    pass


# --- the file ---


def load(path):
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        raise DueError(f"{path} doesn't exist; `due add` creates it") from None
    except UnicodeDecodeError as e:
        raise DueError(f"{path} isn't UTF-8 text: {e}") from None
    try:
        data = json.loads(text, object_pairs_hook=_no_repeated_keys)
        validate(data)
    except ValueError as e:
        raise DueError(f"{path}: {e}") from None
    return data


def save(path, data):
    """Check the data, then write it."""
    validate(data)
    ordered = {**_ordered(data, FILE_KEYS), "items": [_ordered_item(item) for item in data["items"]]}
    write_text(path, json.dumps(ordered, indent=2, ensure_ascii=False) + "\n")


def write_text(path, text):
    """Replace the file in one step, so a failure leaves the old file as it was."""
    path = Path(path).resolve()
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    try:
        with open(fd, "w", encoding="utf-8", newline="") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise


def _ordered(record, keys):
    out = {k: record[k] for k in keys if k in record}
    for field, order in (("shares", SHARE_KEYS), ("payments", PAYMENT_KEYS)):
        if field in out:
            out[field] = [_ordered(r, order) for r in out[field]]
    return out


def _ordered_item(item):
    out = _ordered(item, ITEM_KEYS)
    out["steps"] = [_ordered(s, STEP_KEYS) for s in item["steps"]]
    if "history" in item:
        out["history"] = [{**_ordered(p, PERIOD_KEYS), "steps": [_ordered(s, PAST_KEYS) for s in p["steps"]]} for p in item["history"]]
    return out


def _no_repeated_keys(pairs):
    record = dict(pairs)
    if len(record) != len(pairs):
        raise DueError(f"a key appears twice in one record: {', '.join(k for k, _ in pairs)}")
    return record


# --- validation ---


def validate(data):
    if not isinstance(data, dict) or not {"version", "items"} <= set(data) <= set(FILE_KEYS) or not isinstance(data["items"], list):
        raise DueError('expected {"version": 1, "items": [...]}')
    check_amount(data, "monthly_spending")
    _check_text(data, "ledger")
    if "ledger" in data and Path(data["ledger"]).is_absolute():
        raise DueError("ledger must be a path relative to the list")
    if data["version"] != VERSION:
        raise DueError(f"version {data['version']!r} isn't supported, only {VERSION}")
    seen = set()
    links = set()
    for n, item in enumerate(data["items"], 1):
        name = item.get("name") if isinstance(item, dict) else None
        try:
            check_item(item)
            if item["id"] in seen:
                raise DueError(f"another item already has the id {item['id']!r}")
            if "link" in item:
                if item["link"] in links:
                    raise DueError(f"another item already has the link {item['link']!r}")
                links.add(item["link"])
        except DueError as e:
            raise DueError(f"{name or f'item {n}'}: {e}") from None
        seen.add(item["id"])


def check_item(item):
    _check_keys(item, ITEM_KEYS, ("id", "name", "owner", "state", "steps"))
    for key in ("name", "owner", "source", "waiting_on", "reason", "group"):
        _check_text(item, key)
    if not isinstance(item["id"], str) or not SLUG.fullmatch(item["id"]):
        raise DueError(f"id {item['id']!r} must be lowercase words joined by hyphens")
    check_amount(item, "amount")
    _check_cost(item)
    _check_account_pair(item, "account", "link")
    if "link" in item:
        if not LINK.fullmatch(item["link"]):
            raise DueError("link must be a Beancount link without the ^, such as acme-dinner")
        if "repeats" in item:
            raise DueError("a repeating item can't have a link")
    state = item["state"]
    if state not in STATES:
        raise DueError(f"unknown state {state!r}; use one of: {', '.join(STATES)}")
    for key, needed_by in (("waiting_on", "waiting"), ("reason", "given up")):
        if (key in item) != (state == needed_by):
            raise DueError(f"{needed_by!r} needs {key}" if state == needed_by else f"{key} is only for {needed_by!r}, not {state!r}")
    if "repeats" in item:
        if not isinstance(item["repeats"], str) or item["repeats"] not in REPEATS:
            raise DueError(f"unknown repeat {item['repeats']!r}; use one of: {', '.join(REPEATS)}")
        if state == "arrived":
            raise DueError("repeats, so it never arrives for good: mark its steps done, skip this period, or give it up")
    if not isinstance(item["steps"], list) or not item["steps"]:
        raise DueError("needs at least one step")
    ids = set()
    for n, step in enumerate(item["steps"], 1):
        try:
            _check_step(step)
            if "repeats" in item and "counts_from" in step and RELATIVE.fullmatch(step["date"]):
                raise DueError("a repeating counted target needs a fixed date")
            if "repeats" in item and "day" not in step and month_end_unclear(step["date"], REPEATS[item["repeats"]]):
                raise DueError(f"{step['date']} ends its month; say if later ones should end theirs too, with --month-end yes or no")
            if step["id"] in ids:
                raise DueError("another step has the same id")
        except DueError as e:
            label = step["id"] if isinstance(step, dict) and "id" in step else n
            raise DueError(f"step {label}: {e}") from None
        ids.add(step["id"])
    for step in item["steps"]:
        try:
            _check_waits(item, step, ids)
            if "counts_from" in step and (day := resolve(item, step)) and parse_day(step["counts_from"]) > day:
                raise DueError("counts_from is after the deadline")
        except DueError as e:
            raise DueError(f"step {step['id']}: {e}") from None
    _check_history(item.get("history", []))


def _check_history(history):
    if not isinstance(history, list):
        raise DueError("history must be a list of periods")
    for n, period in enumerate(history, 1):
        try:
            _check_keys(period, PERIOD_KEYS, ("steps",))
            _check_text(period, "skipped")
            # Shares and costs can change between periods. Only the payment records survive.
            _check_payments(period)
            if not isinstance(period["steps"], list) or not period["steps"]:
                raise DueError("needs its steps")
            for step in period["steps"]:
                _check_keys(step, PAST_KEYS, ("id", "date"))
                _check_step({"type": "hold until", "text": "x", "after": 1, **step}, past=True)
        except DueError as e:
            raise DueError(f"history, period {n}: {e}") from None


def _check_keys(record, allowed, required):
    if not isinstance(record, dict):
        raise DueError(f"expected a record, not {record!r}")
    if unknown := sorted(set(record) - set(allowed)):
        raise DueError(f"unknown field {unknown[0]!r}")
    if missing := [k for k in required if k not in record]:
        raise DueError(f"{missing[0]} is missing")


def _check_text(record, key):
    value = record.get(key, "x")
    if not isinstance(value, str) or not value.strip() or value != value.strip() or not value.isprintable():
        raise DueError(f"{key} must be one line of text, not {value!r}")


def check_amount(record, key, zero=False):
    value = record.get(key, "1")
    if not isinstance(value, str) or not AMOUNT.fullmatch(value) or not (zero or Decimal(value)):
        raise DueError(f'{key} must be dollars as text, such as "400" or "19.95", not {value!r}')


def _check_account_pair(record, key, other):
    if (key in record) != (other in record):
        raise DueError(f"{key} and {other} go together")
    if key in record:
        _check_text(record, key)
        _check_text(record, other)
        if not account.is_valid(record[key]):
            raise DueError(f"{key} must be a Beancount account, such as Assets:Owed")


def _check_payments(record):
    if "payments" not in record:
        return
    if not isinstance(record["payments"], list) or not record["payments"]:
        raise DueError("payments must be a non-empty list")
    for payment in record["payments"]:
        _check_keys(payment, PAYMENT_KEYS, ("date", "amount"))
        parse_day(payment["date"])
        check_amount(payment, "amount")
        _check_text(payment, "from")


def _check_cost(item):
    if "shares" not in item and "payments" not in item:
        return
    if "amount" not in item:
        raise DueError("shares and payments need the full amount")
    shares = item.get("shares", [])
    if "shares" in item and (not isinstance(shares, list) or not shares):
        raise DueError("shares must be a non-empty list")
    remaining: dict[str, Decimal] = {}
    for share in shares:
        _check_keys(share, SHARE_KEYS, SHARE_KEYS)
        _check_text(share, "name")
        check_amount(share, "amount")
        name = share["name"].casefold()
        if name in remaining:
            raise DueError(f"two shares for {share['name']}")
        remaining[name] = Decimal(share["amount"])
    if sum(remaining.values(), Decimal(0)) > Decimal(item["amount"]):
        raise DueError("shares add up to more than the full amount")
    if not shares:
        remaining[""] = Decimal(item["amount"])
    _check_payments(item)
    for payment in item.get("payments", []):
        payer = payment.get("from", "")
        if not shares and payer:
            raise DueError("a payment without shares can't have a 'from' name")
        if payer.casefold() not in remaining:
            raise DueError(f"payment needs a person with a share, not {payer!r}")
        remaining[payer.casefold()] -= Decimal(payment["amount"])
        if remaining[payer.casefold()] < 0:
            raise DueError(f"payments exceed the share for {payer}" if payer else "payments exceed the amount")


def _check_step(step, past=False):
    _check_keys(step, STEP_KEYS, ("id", "type", "text", "date"))
    if type(step["id"]) is not int or step["id"] < 1:
        raise DueError("id must be a whole number from 1 up")
    if step["type"] not in TYPES:
        raise DueError(f"unknown type {step['type']!r}; use one of: {', '.join(TYPES)}")
    _check_text(step, "text")
    check_amount(step, "held")
    if "held" in step and step["type"] != "hold until":
        raise DueError("only a 'hold until' step can have an amount held")
    if step.get("unconfirmed", True) is not True:
        raise DueError("unconfirmed must be true, or left out")
    date = step["date"]
    if isinstance(date, str) and RELATIVE.fullmatch(date):
        if "after" not in step:
            raise DueError(f"date {date!r} counts from another step, so it must wait for one")
    elif isinstance(date, str) and MONTH.fullmatch(date):
        if step["type"] not in MONTH_IS_ENOUGH:
            raise DueError(f"date {date!r} needs a day, because it's a {step['type']!r} step")
    else:
        parse_day(date)
    if "done" in step:
        parse_day(step["done"])
    if "day" in step:
        day = parse_day(date) if isinstance(date, str) and DAY.fullmatch(date) else None
        if type(step["day"]) is not int or not day or not _ends_month(day) or not day.day <= step["day"] <= 31:
            raise DueError("day is only for a date on the last day of its month, and can't be before it")
    if ("progress" in step) != ("progress_on" in step):
        raise DueError("progress needs its date, and the date needs progress")
    if "progress" in step:
        parse_day(step["progress_on"])
        check_amount(step, "progress", zero=True)
    _check_account_pair(step, "counts_account", "counts_from")
    if "counts_from" in step:
        parse_day(step["counts_from"])
        if not past and "target" not in step:
            raise DueError("counts_account and counts_from need a target")
    if past:
        return
    check_amount(step, "target")
    if ("target" in step) != ("kind" in step) or ("progress" in step and "target" not in step):
        raise DueError("a target needs a kind, and a kind or progress needs a target")
    if "target" in step and step["type"] not in WITH_TARGET:
        raise DueError(f"only a {' or '.join(map(repr, WITH_TARGET))} step can have a target")
    if "kind" in step and step["kind"] not in KINDS:
        raise DueError(f"unknown kind of target {step['kind']!r}; use one of: {', '.join(KINDS)}")


def _check_waits(item, step, ids):
    chain, seen = [], {step["id"]}
    at = step
    while "after" in at:
        before = at["after"]
        if type(before) is not int or before not in ids:
            raise DueError(f"waits for step {before!r}, which doesn't exist")
        if before in seen:
            raise DueError(f"waits in a circle, through step {before}")
        seen.add(before)
        at = find_step(item, before)
        chain.append(at)
    for at in chain:
        if "done" in at:
            return  # nothing further back can hold this step up
        if "done" in step:
            raise DueError(f"is done, but step {at['id']} that it waits for isn't")
        if item["state"] == "arrived" and step["type"] == "hold until":
            raise DueError(f"is still a hold, but would never show: mark step {at['id']} done before calling this arrived")
        if not RELATIVE.fullmatch(step["date"]) and not RELATIVE.fullmatch(at["date"]) and resolve(item, step) < resolve(item, at):
            raise DueError(f"is dated {step['date']}, before step {at['id']} that it waits for ({at['date']})")


# --- dates ---


def parse_day(text):
    if isinstance(text, str) and DAY.fullmatch(text):
        with contextlib.suppress(ValueError):
            return datetime.date.fromisoformat(text)
    raise DueError(f"invalid date {text!r}; use a real date such as 2030-03-15")


def resolve(item, step):
    """The day a step falls on, or None while it counts from a step that isn't done. A month means its last day."""
    if m := RELATIVE.fullmatch(step["date"]):
        start = find_step(item, step["after"]).get("done")
        return shift(parse_day(start), int(m[1]), m[2]) if start else None
    if m := MONTH.fullmatch(step["date"]):
        year, month = int(m[1]), int(m[2])
        return datetime.date(year, month, calendar.monthrange(year, month)[1])
    return parse_day(step["date"])


def shift(day, count, unit):
    if unit != "m":
        return day + datetime.timedelta(days=count * (7 if unit == "w" else 1))
    years, month = divmod(day.month - 1 + count, 12)
    year, month = day.year + years, month + 1
    return day.replace(year=year, month=month, day=min(day.day, calendar.monthrange(year, month)[1]))


def _ends_month(day):
    return (day + datetime.timedelta(days=1)).day == 1


def month_end_unclear(date, months):
    """True for a date such as June 30, where December could mean the 30th or the 31st."""
    if not DAY.fullmatch(date):
        return False
    day = parse_day(date)
    return _ends_month(day) and day.day < 31 and (months < 12 or day.month == 2)


# --- repeats ---


def next_period(item, skipped=None):
    """Move this period to the history, and set the item up for the next one."""
    period = {"steps": [_ordered(s, PAST_KEYS) for s in item["steps"]]}
    if "payments" in item:
        period["payments"] = item.pop("payments")
    if skipped is not None:
        period["skipped"] = skipped
    item.setdefault("history", []).append(period)
    for step in item["steps"]:
        for key in ("done", "progress", "progress_on"):
            step.pop(key, None)
        if "counts_from" in step:
            step["counts_from"] = str(parse_day(step["date"]) + datetime.timedelta(days=1))
        _move(step, REPEATS[item["repeats"]])
    item.pop("waiting_on", None)
    item["state"] = "planned"


def previous_period(item, number):
    """Undo next_period, leaving one step not done."""
    past = {s["id"]: s for s in item["history"][-1]["steps"]}
    changed = "payments" in item or any("done" in s or "progress" in s for s in item["steps"])
    if changed or set(past) != {s["id"] for s in item["steps"]}:
        raise DueError(f"{item['name']}: can't go back a period, because this one has already changed")
    for step in item["steps"]:
        step.pop("day", None)
        step.update(past[step["id"]])
    find_step(item, number).pop("done", None)
    period = item["history"].pop()
    if "payments" in period:
        item["payments"] = period["payments"]
    if not item["history"]:
        del item["history"]


def _move(step, months):
    """Move a fixed date by some months. The day of the month survives shorter months: 31, 28, 31."""
    if RELATIVE.fullmatch(step["date"]):
        return
    if MONTH.fullmatch(step["date"]):
        step["date"] = str(shift(parse_day(step["date"] + "-01"), months, "m"))[:7]
        return
    day = parse_day(step["date"])
    wanted = step.pop("day", day.day)
    first = shift(day.replace(day=1), months, "m")
    step["date"] = str(first.replace(day=min(wanted, calendar.monthrange(first.year, first.month)[1])))
    if month_end_unclear(step["date"], months):
        step["day"] = wanted


def periods_missed(item, today):
    """How many periods in a row are over, starting with this one."""
    if "repeats" not in item:
        return 0
    item, count = copy.deepcopy(item), 0
    while max(filter(None, (resolve(item, s) for s in item["steps"] if "done" not in s)), default=today) < today:
        next_period(item)
        count += 1
    return count


def _not_started(item, step, today):
    """True when the last period was finished early and its date hasn't passed yet, so the next one can wait."""
    if "repeats" not in item or not item.get("history") or RELATIVE.fullmatch(step["date"]):
        return False
    return any(s["id"] == step["id"] and today <= (resolve(item, s) or today) for s in item["history"][-1]["steps"])


# --- money owed ---


@dataclass
class Balance:
    owed: Decimal
    paid: Decimal
    payments: list[dict]
    source: str
    difference: Decimal  # typed minus ledger, zero when there's no ledger comparison

    @property
    def left(self):
        return max(self.owed - self.paid, Decimal(0))


def balance(item, share=None) -> Balance:
    """Compare the two records independently for the whole item and for each share."""
    def matching(payments):
        if share is None:
            return payments
        return [p for p in payments if p.get("from", "").casefold() == share["name"].casefold()]

    typed = matching(item.get("payments", []))
    ledger = matching(item.get("ledger_payments", []))
    entered = sum((Decimal(p["amount"]) for p in typed), Decimal(0))
    posted = sum((Decimal(p["amount"]) for p in ledger), Decimal(0))
    if share:
        owed = Decimal(share["amount"])
    elif "shares" in item:
        owed = sum((Decimal(s["amount"]) for s in item["shares"]), Decimal(0))
    else:
        owed = Decimal(item["amount"])
    if "ledger_payments" not in item:
        return Balance(owed, entered, typed, "typed", Decimal(0))
    if entered > posted:
        return Balance(owed, entered, typed, "typed", entered - posted)
    return Balance(owed, posted, ledger, "ledger", entered - posted)


def _payment_dates(payments):
    return ", ".join(f"paid {money(p['amount'])} on {p['date']}" for p in payments)


def _remaining(b):
    if b.paid > b.owed:
        return f"overpaid by {money(b.paid - b.owed)}"
    return f"{money(b.left)} left"


def _describe_balance(b, statement, total=False):
    if statement:
        return ", ".join(filter(None, (_payment_dates(b.payments), _remaining(b))))
    paid = f"paid {money(b.paid)}"
    if b.payments:
        date = max(p["date"] for p in b.payments)
        paid += f" as of {date} ({b.source})"
        if not total and len(b.payments) > 1:
            paid += f" ({_payment_dates(b.payments)})"
    parts = [paid, _remaining(b)]
    if b.difference > 0:
        parts.append(f"{money(b.difference)} not in the ledger yet")
    if b.difference < 0:
        parts.append(f"{money(-b.difference)} more in the ledger")
    return ", ".join(parts)


def payment_lines(item, statement=False):
    if "amount" not in item:
        payments = item.get("ledger_payments", [])
        return [f"{_payment_dates(payments)} (ledger)"] if payments else []
    total = balance(item)
    lines = []
    if "shares" in item:
        people_left = Decimal(0)
        for share in item["shares"]:
            person = balance(item, share)
            people_left += person.left
            details = _describe_balance(person, statement)
            lines.append(f"{share['name']}: {money(share['amount'])} share, {details}")
        unmatched = [p for p in item.get("ledger_payments", []) if "from" not in p]
        if unmatched:
            lines.append(f"{_payment_dates(unmatched)}, not matched to a person" + ("" if statement else " (ledger)"))
        if not statement:
            lines.append("Total: " + _describe_balance(total, statement, total=True))
        elif people_left != total.left or total.paid > total.owed:
            lines.append("Total: " + _remaining(total))
    else:
        lines.append(_describe_balance(total, statement))
    if not statement and not total.left:
        lines.append("paid in full, so mark it done")
    return lines


def statement(group, items, today, everything=False):
    """Only the group's public payment fields. Never use item details or step descriptions here."""
    out = [f"{group}: what's owed, as of {today}"]
    names: dict[str, str] = {}
    totals: dict[str, Decimal] = {}
    total = Decimal(0)
    for item in items:
        if item.get("group", "").casefold() != group.casefold() or item["state"] == "given up" or "amount" not in item:
            continue
        remaining = balance(item).left
        if not remaining and not everything:
            continue
        out.extend(["", f"{item['name']}, {money(item['amount'])}"])
        out.extend(f"  {line}" for line in payment_lines(item, statement=True))
        total += remaining
        for share in item.get("shares", []):
            name = share["name"].casefold()
            names.setdefault(name, share["name"])
            totals[name] = totals.get(name, Decimal(0)) + balance(item, share).left
    people = ", ".join(f"{names[key]} {money(amount)}" for key, amount in totals.items())
    out.extend(["", "Left to pay: " + (f"{people}. " if people else "") + f"Total {money(total)}"])
    return "\n".join(out)


# --- targets ---


def left(step):
    return max(Decimal(step["target"]) - Decimal(step.get("progress", "0")), Decimal(0))


def open_targets(data, today):
    """Unfinished targets that can be worked on now, as (item, step, days left)."""
    for item in data["items"]:
        for step in open_steps(item):
            if "target" in step and not is_blocked(item, step) and left(step):
                day = resolve(item, step)
                if day >= today and not _not_started(item, step, today):
                    yield item, step, (day - today).days


def describe_target(step, day, today):
    done = f"{money(step['progress'])} of {money(step['target'])} as of {step['progress_on']}" if "progress" in step else (
        f"{money(step['target'])} target, no progress entered")
    if "progress" in step:
        done = f"{step.get('progress_source', 'typed')}: {done}"
    remaining, days = left(step), (day - today).days
    if not remaining:
        return f"{done}; reached, so mark it done"
    pace = f", {money(_whole(remaining * 7 / days))} a week" if days > 7 else ""
    return f"{done}; {money(remaining)} left{pace}"


def spending_warning(data, today):
    """Compare what open spending targets need in the next 30 days, spread evenly, with the monthly amount."""
    if "monthly_spending" not in data:
        return None
    needs = [(item["name"], left(step) * min(Decimal(30) / max(days, 1), 1))
             for item, step, days in open_targets(data, today) if step["kind"] == "spending"]
    total = sum((amount for _, amount in needs), Decimal(0))
    if total <= Decimal(data["monthly_spending"]):
        return None
    names = ", ".join(dict.fromkeys(name for name, _ in needs))
    limit = money(data["monthly_spending"])
    return f"Warning: spending targets need {money(_whole(total))} in the next 30 days, over your {limit}: {names}"


def tied_up(data, today):
    """Money in holds that have started, and when each is free."""
    holds = sorted((resolve(item, s), item["name"], s) for item in data["items"] for s in open_steps(item)
                   if "held" in s and not is_blocked(item, s))
    if not holds:
        return None
    total = sum((Decimal(s["held"]) for *_, s in holds), Decimal(0))
    free = ", ".join(f"{money(s['held'])} {'now' if day <= today else day}{'?' * ('unconfirmed' in s)} ({name})"
                     for day, name, s in holds)
    return f"Tied up in holds: {money(total)}. Free: {free}"


def _whole(amount):
    return amount.quantize(Decimal(1), ROUND_CEILING)


# --- finding things ---


def find_step(item, number):
    for step in item["steps"]:
        if step["id"] == number:
            return step
    raise DueError(f"{item['name']} has no step {number}")


def find_item(data, text):
    """Find an item by its id, or by any part of its name or id that only one item has."""
    for item in data["items"]:
        if item["id"] == text:
            return item
    hits = [i for i in data["items"] if text and (text.lower() in i["name"].lower() or text.lower() in i["id"])]
    if len(hits) == 1:
        return hits[0]
    if not hits:
        raise DueError(f"no item matches {text!r}")
    raise DueError(f"{text!r} matches several items: {', '.join(i['id'] for i in hits)}")


def is_blocked(item, step):
    return "after" in step and "done" not in find_step(item, step["after"])


def open_steps(item):
    """Steps not done yet. Once the money has arrived only holds matter, and after giving up nothing does."""
    if item["state"] == "given up":
        return []
    return [s for s in item["steps"] if "done" not in s and (item["state"] != "arrived" or s["type"] == "hold until")]


def next_deadline(item, step):
    """The first deadline that can't start until this step is done, as (day or None, step)."""
    behind, queue = [], [step["id"]]
    while queue:
        number = queue.pop()
        for s in item["steps"]:
            if s.get("after") == number:
                queue.append(s["id"])
                if s["type"] in DEADLINES:
                    behind.append((resolve(item, s), s))
    return min(behind, key=lambda pair: (pair[0] is None, pair[0] or datetime.date.max, pair[1]["id"]), default=(None, None))


# --- the view ---


def money(amount):
    return f"${Decimal(amount):,}"


def plural(n, word):
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def describe_date(step):
    if m := RELATIVE.fullmatch(step["date"]):
        text = f"{plural(int(m[1]), UNITS[m[2]])} after step {step['after']}"
    else:
        text = step["date"]
    return text + "?" * ("unconfirmed" in step)


def describe_state(item):
    return item["state"] + {"waiting": f" on {item.get('waiting_on')}", "given up": f": {item.get('reason')}"}.get(item["state"], "")


def _details(item):
    amount = money(item["amount"]) if "amount" in item else "no amount"
    repeats = [f"repeats {item['repeats']}".replace("membership", "by membership")] if "repeats" in item else []
    return [describe_state(item), amount, item["owner"], item.get("source", "no source"), *repeats]


def _place(item, step, today):
    """Return (section, day, deadline behind this step)."""
    day = resolve(item, step)
    limit, behind = next_deadline(item, step)
    first = min(day, limit) if limit else day
    if (day < today and step["type"] not in NOT_LATE) or (limit and limit < today):
        section = "Overdue"
    elif _not_started(item, step, today):
        section = "Later"
    elif step["type"] == "expect by":
        section = "Waiting on others"
    elif (first - today).days <= 14:
        section = "Next 14 days"
    elif item["state"] == "waiting":
        section = "Waiting on others"
    elif (first - today).days <= 60:
        section = "Next 60 days"
    else:
        section = "Targets further out" if "target" in step else "Later"
    return section, day, behind


def _when(step, day, today):
    days = (day - today).days
    if days <= 0 and step["type"] in NOT_LATE:
        return NOT_LATE[step["type"]]
    if days < 0:
        return f"{plural(-days, 'day')} late"
    return ("today", "tomorrow")[days] if days < 2 else f"in {days} days"


def view(data, today, everything=False):
    """What needs doing next, as text."""
    rows: dict[str, list] = {name: [] for name in SECTIONS}
    finished = []
    for item in data["items"]:
        steps = open_steps(item)
        if not steps and item["state"] not in ("arrived", "given up"):
            finished.append(item)
        for step in steps:
            if is_blocked(item, step):
                continue
            section, day, behind = _place(item, step, today)
            details = _details(item) if item["state"] != "planned" else _details(item)[1:]
            if "held" in step:
                details.insert(0, f"holding {money(step['held'])}")
            date = f"{day}{'?' if 'unconfirmed' in step else ' '} {_when(step, day, today):>12}"
            what = f"{item['name']}: {step['type']}, {step['text']}  [{item['id']} {step['id']}]"
            lines = [f"  {date}  {what}", f"{'':28}{', '.join(details)}"]
            lines.extend(f"{'':28}{line}" for line in payment_lines(item))
            if "target" in step:
                lines.append(f"{'':28}{describe_target(step, day, today)}")
            if (missed := periods_missed(item, today)) > 1:
                lines.append(f"{'':28}{missed} periods missed; to skip them all: due skip {item['id']} --missed")
            if behind:
                lines.append(f"{'':28}then: {behind['text']}, {behind['type']} {describe_date(behind)}")
            rows[section].append((day, item["name"], step["id"], lines))
    out = []
    for name in SECTIONS:
        if rows[name] and (name != "Later" or everything):
            out += [name, *(line for *_, lines in sorted(rows[name]) for line in lines), ""]
    if not out:
        out = ["Nothing overdue, due in the next 60 days, or waiting on others.", ""]
    if rows["Later"] and not everything:
        out += [f"{plural(len(rows['Later']), 'more step')} later; see with --all", ""]
    for note in (tied_up(data, today), spending_warning(data, today)):
        if note:
            out += [note, ""]
    for item in finished:
        out += [f"{item['name']}: every step is done. Add a step, or run: due change {item['id']} --state arrived", ""]
    return "\n".join(out).rstrip()


def show_item(item):
    """Everything about one item, as text."""
    out = [f"{item['name']}  [{item['id']}]", f"  {', '.join(_details(item))}"]
    if "group" in item:
        out.append(f"  Group: {item['group']}")
    if "link" in item:
        out.append(f"  Ledger: ^{item['link']} on {item['account']}")
    out.extend(f"  {line}" for line in payment_lines(item))
    for s in item["steps"]:
        notes = [f"holding {money(s['held'])}"] if "held" in s else []
        if "target" in s:
            notes.append(f"{s['kind']} target {money(s['target'])}")
        if "progress" in s:
            notes.append(f"{money(s['progress'])} as of {s['progress_on']} ({s.get('progress_source', 'typed')})")
        if "counts_account" in s:
            notes.append(f"count {s['counts_account']} from {s['counts_from']}")
        if "done" in s:
            notes.append(f"done {s['done']}")
        elif "after" in s and not RELATIVE.fullmatch(s["date"]):
            notes.append(f"after step {s['after']}")
        elif RELATIVE.fullmatch(s["date"]) and (day := resolve(item, s)):
            notes.append(str(day))
        out.append(f"  {s['id']}. {s['type']} {describe_date(s)}: {s['text']}" + (f" ({', '.join(notes)})" if notes else ""))
    if item.get("history"):
        last = item["history"][-1]
        ended = f"skipped: {last['skipped']}" if "skipped" in last else f"done {max(s['done'] for s in last['steps'])}"
        out.append(f"  Last period: {ended}. {plural(len(item['history']), 'period')} so far.")
    return "\n".join(out)
