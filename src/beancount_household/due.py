"""One dated list of money owed, credits, offers and deadlines, kept in a JSON file beside the ledger.

An item has steps, each with a date. A step can wait for another one, and stays quiet until that one is done.
The commands in due_commands.py are the way to edit the file. Every read and write goes through `validate`.
"""

import calendar
import contextlib
import datetime
import json
import os
import re
import tempfile
from decimal import Decimal
from pathlib import Path

VERSION = 1
ITEM_KEYS = ("id", "name", "owner", "amount", "source", "state", "waiting_on", "reason", "steps")
STEP_KEYS = ("id", "type", "text", "date", "unconfirmed", "held", "after", "done")
TYPES = ("opens", "do by", "expires", "expect by", "hold until", "check")
STATES = ("unconfirmed", "planned", "in progress", "waiting", "arrived", "given up")
DEADLINES = ("do by", "expires", "check")
MONTH_IS_ENOUGH = ("expect by", "hold until")
NOT_LATE = {"opens": "open now", "hold until": "free now"}  # nothing is missed when these dates pass
SECTIONS = ("Overdue", "Next 14 days", "Next 60 days", "Waiting on others", "Later")

DAY = re.compile(r"(19|20|21)\d\d-\d\d-\d\d", re.ASCII)
MONTH = re.compile(r"((?:19|20|21)\d\d)-(0[1-9]|1[0-2])", re.ASCII)
RELATIVE = re.compile(r"\+([1-9]\d{0,2})([dwm])", re.ASCII)
UNITS = {"d": "day", "w": "week", "m": "month"}
AMOUNT = re.compile(r"\d+(\.\d\d)?", re.ASCII)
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
    """Check the data, then replace the file in one step, so a failure leaves the old file as it was."""
    validate(data)
    ordered = {"version": VERSION, "items": [
        {**_ordered(item, ITEM_KEYS), "steps": [_ordered(s, STEP_KEYS) for s in item["steps"]]} for item in data["items"]]}
    path = Path(path).resolve()
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    try:
        with open(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(ordered, indent=2, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise


def _ordered(record, keys):
    return {k: record[k] for k in keys if k in record}


def _no_repeated_keys(pairs):
    record = dict(pairs)
    if len(record) != len(pairs):
        raise DueError(f"a key appears twice in one record: {', '.join(k for k, _ in pairs)}")
    return record


# --- validation ---


def validate(data):
    if not isinstance(data, dict) or set(data) != {"version", "items"} or not isinstance(data["items"], list):
        raise DueError('expected {"version": 1, "items": [...]}')
    if data["version"] != VERSION:
        raise DueError(f"version {data['version']!r} isn't supported, only {VERSION}")
    seen = set()
    for n, item in enumerate(data["items"], 1):
        name = item.get("name") if isinstance(item, dict) else None
        try:
            check_item(item)
            if item["id"] in seen:
                raise DueError(f"another item already has the id {item['id']!r}")
        except DueError as e:
            raise DueError(f"{name or f'item {n}'}: {e}") from None
        seen.add(item["id"])


def check_item(item):
    _check_keys(item, ITEM_KEYS, ("id", "name", "owner", "state", "steps"))
    for key in ("name", "owner", "source", "waiting_on", "reason"):
        _check_text(item, key)
    if not isinstance(item["id"], str) or not SLUG.fullmatch(item["id"]):
        raise DueError(f"id {item['id']!r} must be lowercase words joined by hyphens")
    check_amount(item, "amount")
    state = item["state"]
    if state not in STATES:
        raise DueError(f"unknown state {state!r}; use one of: {', '.join(STATES)}")
    for key, needed_by in (("waiting_on", "waiting"), ("reason", "given up")):
        if (key in item) != (state == needed_by):
            raise DueError(f"{needed_by!r} needs {key}" if state == needed_by else f"{key} is only for {needed_by!r}, not {state!r}")
    if not isinstance(item["steps"], list) or not item["steps"]:
        raise DueError("needs at least one step")
    ids = set()
    for n, step in enumerate(item["steps"], 1):
        try:
            _check_step(step)
            if step["id"] in ids:
                raise DueError("another step has the same id")
        except DueError as e:
            label = step["id"] if isinstance(step, dict) and "id" in step else n
            raise DueError(f"step {label}: {e}") from None
        ids.add(step["id"])
    for step in item["steps"]:
        try:
            _check_waits(item, step, ids)
        except DueError as e:
            raise DueError(f"step {step['id']}: {e}") from None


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


def check_amount(record, key):
    value = record.get(key, "1")
    if not isinstance(value, str) or not AMOUNT.fullmatch(value) or not Decimal(value):
        raise DueError(f'{key} must be dollars as text, such as "400" or "19.95", not {value!r}')


def _check_step(step):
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


def money(text):
    return f"${Decimal(text):,}"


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
    return [describe_state(item), amount, item["owner"], item.get("source", "no source")]


def _place(item, step, today):
    """Return (section, day, deadline behind this step)."""
    day = resolve(item, step)
    limit, behind = next_deadline(item, step)
    first = min(day, limit) if limit else day
    if (day < today and step["type"] not in NOT_LATE) or (limit and limit < today):
        section = "Overdue"
    elif step["type"] == "expect by":
        section = "Waiting on others"
    elif (first - today).days <= 14:
        section = "Next 14 days"
    elif item["state"] == "waiting":
        section = "Waiting on others"
    else:
        section = "Next 60 days" if (first - today).days <= 60 else "Later"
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
        out += [f"{plural(len(rows['Later']), 'step')} later than that; see them with --all", ""]
    for item in finished:
        out += [f"{item['name']}: every step is done. Add a step, or run: due change {item['id']} --state arrived", ""]
    return "\n".join(out).rstrip()


def show_item(item):
    """Everything about one item, as text."""
    out = [f"{item['name']}  [{item['id']}]", f"  {', '.join(_details(item))}"]
    for s in item["steps"]:
        notes = [f"holding {money(s['held'])}"] if "held" in s else []
        if "done" in s:
            notes.append(f"done {s['done']}")
        elif "after" in s and not RELATIVE.fullmatch(s["date"]):
            notes.append(f"after step {s['after']}")
        elif RELATIVE.fullmatch(s["date"]) and (day := resolve(item, s)):
            notes.append(str(day))
        out.append(f"  {s['id']}. {s['type']} {describe_date(s)}: {s['text']}" + (f" ({', '.join(notes)})" if notes else ""))
    return "\n".join(out)
