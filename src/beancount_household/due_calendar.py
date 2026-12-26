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
DATE = (  # after "USD", any other number is an amount
    r"\d{4}[-/]\d{1,2}(?!\d)|"
    r"\d{4}\.\d{1,2}(?![\d/])|"  # 2030.03.15 is a date, but USD 1200.50/month is a rate
    r"\d{1,2}([-/.])\d{1,2}\1\d{2,4}(?!\d)|"
    r"\d{1,2}[-/. ](?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*[-/. ]\d{2,4}(?!\d)"
)
LOOKS_LIKE_MONEY = re.compile("|".join((
    rf"(?:US)?\$ ?{NUMBER}[km]?",
    rf"\bUSD\s*(?!{DATE}){NUMBER}(?:[km]\b|(?!\w))",  # USD 75, USD 1,200.50/month or USD 5k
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
        for step in item["steps"]:
            if due.is_blocked(item, step):
                continue  # quiet until the step it waits for is done
            titles.append(title(item, step))
            lines += _event(item, step, titles[-1], stamp)
    if not titles:
        raise due.DueError("the list is empty, so there's nothing to put in a calendar")
    text = "".join(_fold(line) + "\r\n" for line in [*lines, "END:VCALENDAR"])
    return text, len(titles), [t for t in titles if re.search(r"\d{3}", t)]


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
        lines.append(f"Source: {item['source']}")
    return "\n".join(lines)


def hide_amounts(item, text):
    """Replace anything written like money, and any number that equals an amount recorded in the item."""
    known = {Decimal(r[key]) for r in (item, *item["steps"]) for key in ("amount", "held", "target", "progress") if key in r}

    def hide_known(match):
        return HIDDEN if Decimal(match[0].replace(",", "")) in known else match[0]

    return PLAIN_NUMBER.sub(hide_known, LOOKS_LIKE_MONEY.sub(HIDDEN, text))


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
