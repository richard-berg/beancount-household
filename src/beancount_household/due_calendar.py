"""Turn the dated list into a calendar file (iCalendar, RFC 5545) that can be imported again and again.

Each step keeps one event ID for good, so a calendar can update its event instead of adding another. An import doesn't
remove events, so a step that's finished stays in the file with a new title, such as "Done: ...".
"""

import datetime
import re
from decimal import Decimal

from . import due

EPOCH = datetime.datetime(2020, 1, 1, tzinfo=datetime.UTC)
NUMBER = r"\d+(?:,\d{3})*(?:\.\d+)?"
START, END = r"(?<![\w#.,/-])", r"(?![\w/-]|[.,]\d)"  # so "#4", "2030-03-15" and "1.2.3" aren't amounts
LOOKS_LIKE_MONEY = re.compile("|".join((
    rf"(?:US)?\$ ?{NUMBER}[km]?",
    rf"{START}{NUMBER} ?(?:dollars|bucks|USD)\b",
    rf"{START}\d{{1,3}}(?:,\d{{3}})+(?:\.\d+)?{END}",  # 1,200
    rf"{START}\d+\.\d\d{END}",  # 19.95
    rf"{START}\d{{1,2}}(?:\.\d)?k{END}",  # 5k, but not 401k
)), re.IGNORECASE)
PLAIN_NUMBER = re.compile(f"{START}{NUMBER}{END}")
HIDDEN = "[amount]"


def export(data, now):
    """Return (the file's text, how many events it has, titles that still contain a number)."""
    stamp = now.astimezone(datetime.UTC)
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//beancount-household//due//EN", "CALSCALE:GREGORIAN", "METHOD:PUBLISH"]
    titles = []
    for item in data["items"]:
        _check_event_id(item)
        for step in item["steps"]:
            if due.is_blocked(item, step):
                continue  # quiet until the step it waits for is done
            titles.append(title(item, step))
            lines += _event(item, step, titles[-1], stamp)
    if not titles:
        raise due.DueError("the list is empty, so there's nothing to put in a calendar")
    text = "".join(_fold(line) + "\r\n" for line in [*lines, "END:VCALENDAR"])
    return text, len(titles), [t for t in titles if re.search(r"\d{3}", t)]


def _check_event_id(item):
    """An old id can contain a private number from the name. Replacing a UID would create a second event."""
    if not re.search(r"\d", item["id"]):
        return
    for match in PLAIN_NUMBER.finditer(item["name"]):
        token = match[0]
        slug = re.sub(r"[,.]", "-", token)
        if f"-{slug}-" in f"-{item['id']}-" and hide_shared(item, token) == HIDDEN:
            raise due.DueError("a permanent calendar ID contains a private amount; export stopped to protect it")


def _event(item, step, name, stamp):
    day = due.resolve(item, step)
    return [
        "BEGIN:VEVENT",
        f"UID:{item['id']}-{step['id']}@due.beancount-household",
        f"DTSTAMP:{stamp:%Y%m%dT%H%M%SZ}",
        f"SEQUENCE:{(stamp - EPOCH) // datetime.timedelta(minutes=1)}",  # a later file must have a higher number
        f"DTSTART;VALUE=DATE:{day:%Y%m%d}",
        f"DTEND;VALUE=DATE:{day + datetime.timedelta(days=1):%Y%m%d}",
        f"SUMMARY:{_escape(name)}",
        f"DESCRIPTION:{_escape(description(item, step))}",
        "TRANSP:TRANSPARENT",  # doesn't make the day look busy
        "END:VEVENT",
    ]


def title(item, step):
    if "done" in step:
        prefix = "Done: "
    elif step not in due.open_steps(item):
        prefix = f"{item['state'].capitalize()}: "
    else:
        prefix = ""
    unsure = " (date unconfirmed)" if "unconfirmed" in step else ""
    return hide_amounts(item, f"{prefix}{item['name']}: {step['type']}, {step['text']}") + unsure


def description(item, step):
    """More about the step. Amounts are left out here too, because calendars are often shared or synced."""
    lines = [f"{due.describe_state(item)}, {item['owner']}"]
    _, behind = due.next_deadline(item, step)
    if behind and "done" not in step:
        lines.append(f"Then: {behind['text']}, {behind['type']} {due.describe_date(behind)}")
    lines = [hide_amounts(item, line) for line in lines]
    if "source" in item:
        lines.append("Source: " + hide_shared(item, item["source"]))
    return "\n".join(lines)


def hide_shared(item, text):
    """A share or payment can also appear in a title, a source, or a later period's text."""
    if "link" in item:
        # A ledger payment may have been typed into free text. Calendar export also works offline.
        text = PLAIN_NUMBER.sub(HIDDEN, LOOKS_LIKE_MONEY.sub(HIDDEN, text))
    records = [*item.get("shares", []), *item.get("payments", [])]
    for period in item.get("history", []):
        records.extend(period.get("payments", []))
    amounts = {Decimal(r["amount"]) for r in records}

    def hide(match):
        return HIDDEN if Decimal(match[0].replace(",", "")) in amounts else match[0]

    return re.sub(NUMBER, hide, text) if amounts else text


def hide_amounts(item, text):
    """Replace anything written like money, and any number that equals an amount recorded in the item."""
    known = {Decimal(r[key]) for r in (item, *item["steps"]) for key in ("amount", "held", "target", "progress") if key in r}

    def hide_known(match):
        return HIDDEN if Decimal(match[0].replace(",", "")) in known else match[0]

    return hide_shared(item, PLAIN_NUMBER.sub(hide_known, LOOKS_LIKE_MONEY.sub(HIDDEN, text)))


def _escape(text):
    return re.sub(r"([\\;,])", r"\\\1", text).replace("\n", "\\n")


def _fold(line):
    """Split a line so none is over 75 bytes, never inside a character."""
    out, size = [], 0
    for char in line:
        width = len(char.encode())
        if size + width > 75:
            out.append("\r\n ")
            size = 1
        out.append(char)
        size += width
    return "".join(out)
