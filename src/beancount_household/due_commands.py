"""The `due` command: see the dated list, and enter or change its items."""

import argparse
import datetime
import re
from pathlib import Path
from typing import Any

from . import due
from .due import DueError

ENTRY_STATES = ("unconfirmed", "planned", "in progress", "waiting")
DATE_HELP = "2030-03-15, or 45d, 6w or 3m after the step it waits for; add ? if it's unconfirmed"
FILE_HELP = "the list; due.json in this folder if left out"


def add_parser(sub):
    c = sub.add_parser("due", help="show and edit one dated list of money owed, credits, offers and deadlines")
    c.add_argument("--file", default="due.json", help=FILE_HELP)
    c.set_defaults(action="show", item=None, today=None, all=False)
    shared = _parser_with_file()
    actions = c.add_subparsers(metavar="ACTION")

    def action(name, text):
        p = actions.add_parser(name, help=text, description=text, parents=[shared])
        p.set_defaults(action=name)
        return p

    a = action("show", "show what needs doing next, or everything about one item")
    a.add_argument("item", nargs="?", help="an id, or part of a name")
    a.add_argument("--all", action="store_true", help="include steps more than 60 days away")
    a.add_argument("--today", help="show the list as of another day")

    a = action("add", "add an item; asks for each part if you give no name")
    a.add_argument("name", nargs="?")
    _step_arguments(a, optional=True)
    a.add_argument("--owner")
    a.add_argument("--amount")
    a.add_argument("--source", help="a link, or where the terms are")
    a.add_argument("--state", help=f"{', '.join(ENTRY_STATES)}; planned if left out")
    a.add_argument("--waiting-on", help="who, for the waiting state")

    a = action("step", "add a step to an item")
    a.add_argument("item")
    _step_arguments(a)
    a.add_argument("--after", type=int, help="number of the step it waits for")

    a = action("done", "mark a step done")
    a.add_argument("item")
    a.add_argument("step", type=int)
    a.add_argument("--on", help="the day it was done; today if left out")

    a = action("change", "change an item, or one of its steps; 'none' clears an optional part")
    a.add_argument("item")
    a.add_argument("step", type=int, nargs="?")
    for flag in ("--name", "--owner", "--amount", "--source", "--state", "--waiting-on"):
        a.add_argument(flag)
    for flag in ("--type", "--date", "--text", "--held", "--after"):
        a.add_argument(flag, help="needs a step number")
    a.add_argument("--not-done", action="store_true", help="needs a step number")

    a = action("give-up", "stop following an item, and say why")
    a.add_argument("item")
    a.add_argument("reason")


def _parser_with_file():
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument("--file", default=argparse.SUPPRESS, help=FILE_HELP)
    return p


def _step_arguments(parser, optional=False):
    nargs = "?" if optional else None
    parser.add_argument("type", nargs=nargs, help=", ".join(t.replace(" ", "-") for t in due.TYPES))
    parser.add_argument("date", nargs=nargs, help=DATE_HELP)
    parser.add_argument("text", nargs=nargs, help="what to do")
    parser.add_argument("--held", help="money tied up, for hold-until")


def run(args):
    """Do one action and return a list of problems."""
    try:
        print(ACTIONS[args.action](args))
    except (DueError, OSError) as e:
        return [str(e)]
    return []


def today():
    return datetime.date.today()


# --- actions ---


def show(args):
    data = due.load(args.file)
    if args.item:
        return due.show_item(due.find_item(data, args.item))
    return due.view(data, due.parse_day(args.today) if args.today else today(), args.all)


def add(args):
    exists = Path(args.file).exists()
    data: dict[str, Any] = due.load(args.file) if exists else {"version": due.VERSION, "items": []}
    given = (args.name, args.type, args.date, args.text)
    if None not in given:
        if args.owner is None:
            raise DueError("--owner is needed")
        item: dict[str, Any] = {
            "id": "new", "name": args.name.strip(), "owner": args.owner.strip(),
            **_some(amount=args.amount and dollars(args.amount), source=args.source and args.source.strip()),
            **_state(args.state, args.waiting_on),
            "steps": [_step(1, args.type, args.date, args.text, args.held)],
        }
    elif any(given) or any((args.owner, args.amount, args.source, args.state, args.waiting_on, args.held)):
        raise DueError("give a name, type, date and text, or nothing at all to be asked for each part")
    else:
        item = ask_for_item(data)
        if exists:
            data = due.load(args.file)  # someone may have changed it while the questions were answered
    item["id"] = new_id(data, item["name"])
    data["items"].append(item)
    due.save(args.file, data)
    saved = f"Saved in {Path(args.file).resolve()}"
    return saved if args.name is None else f"{saved}\n{due.show_item(item)}"


def step(args):
    def edit(item):
        number = max(s["id"] for s in item["steps"]) + 1
        item["steps"].append(_step(number, args.type, args.date, args.text, args.held, args.after))
    return _edit(args, edit)


def done(args):
    def edit(item):
        s = due.find_step(item, args.step)
        if "done" in s:
            raise DueError(f"{item['name']}: step {args.step} was already done on {s['done']}")
        day = due.parse_day(args.on) if args.on else today()
        if day > today():
            raise DueError(f"{day} is in the future; a step is done once it has happened")
        s["done"] = str(day)
        if all("done" in s for s in item["steps"]) and item["state"] != "given up":
            _set_state(item, {"state": "arrived"})
    return _edit(args, edit)


def change(args):
    for_item = _some(name=args.name, owner=args.owner, amount=args.amount, source=args.source)
    for_step = _some(type=args.type, date=args.date, text=args.text, held=args.held, after=args.after)
    changes_item = bool(for_item) or args.state is not None or args.waiting_on is not None
    changes_step = bool(for_step) or args.not_done
    if args.step is None and changes_step:
        raise DueError("say which step to change, by its number")
    if args.step is not None and changes_item:
        raise DueError("leave out the step number to change the item itself")
    if not changes_item and not changes_step:
        raise DueError("nothing to change; see due change --help")

    def edit(item):
        if args.step is None:
            _apply(item, for_item, clearable=("amount", "source"))
            if args.state is not None or args.waiting_on is not None:
                _set_state(item, _state(args.state, args.waiting_on, (*ENTRY_STATES, "arrived")))
            return
        s = due.find_step(item, args.step)
        date = for_step.pop("date", None)
        _apply(s, for_step, clearable=("held", "after"))
        if date is not None:
            s.pop("unconfirmed", None)
            s.update(parse_date(date))
        if args.not_done:
            if s.pop("done", None) is None:
                raise DueError(f"{item['name']}: step {args.step} isn't done")
            if item["state"] == "arrived":
                _set_state(item, {"state": "in progress"})
    return _edit(args, edit)


def give_up(args):
    return _edit(args, lambda item: _set_state(item, {"state": "given up", "reason": args.reason.strip()}))


ACTIONS = {"show": show, "add": add, "step": step, "done": done, "change": change, "give-up": give_up}


def _edit(args, edit):
    data = due.load(args.file)
    item = due.find_item(data, args.item)
    edit(item)
    due.save(args.file, data)
    return due.show_item(item)


def _apply(record, changes, clearable):
    parsers = {"amount": dollars, "held": dollars, "type": step_type, "after": step_number}
    for key, value in changes.items():
        if value == "none" and key in clearable:
            record.pop(key, None)
        else:
            record[key] = parsers.get(key, str.strip)(value)


def _set_state(item, fields):
    for key in ("waiting_on", "reason"):
        item.pop(key, None)
    item.update(fields)


def _some(**fields):
    return {k: v for k, v in fields.items() if v is not None}


# --- reading what someone typed ---


def dollars(text):
    """Accept $1,200.50 as well as 1200.50. A comma anywhere else is an error."""
    text = text.strip().removeprefix("$")
    if re.fullmatch(r"\d{1,3}(,\d{3})+(\.\d\d)?", text):
        text = text.replace(",", "")
    due.check_amount({"amount": text}, "amount")
    return text


def choice(text, options, what):
    """Accept any beginning that fits only one option, with a space or a hyphen between words."""
    text = " ".join(text.lower().replace("-", " ").split())
    hits = [o for o in options if text and o.startswith(text)]
    if text in options or len(hits) == 1:
        return text if text in options else hits[0]
    raise DueError(f"{what} {text!r} must be one of: {', '.join(options)}")


def step_type(text):
    return choice(text, due.TYPES, "type")


def step_number(text):
    if not re.fullmatch(r"[1-9]\d*", text.strip(), re.ASCII):
        raise DueError(f"{text!r} isn't a step number")
    return int(text)


def parse_date(text):
    text = text.strip()
    fields = {"date": text.removesuffix("?").strip()}
    if re.fullmatch(r"\d+[dwm]", fields["date"], re.ASCII):
        fields["date"] = "+" + fields["date"]
    if text.endswith("?"):
        fields["unconfirmed"] = True
    return fields


def _state(text, waiting_on=None, options=ENTRY_STATES):
    text = text or ("planned" if waiting_on is None else "waiting")
    if due.STATES[-1].startswith(text.strip().lower().replace("-", " ") or "-"):
        raise DueError("to give up, run: due give-up ITEM REASON")
    fields = {"state": choice(text, options, "state")}
    if waiting_on is not None:
        fields["waiting_on"] = waiting_on.strip()
    return fields


def _step(number, kind, date, text, held=None, after=None):
    return {"id": number, "type": step_type(kind), "text": text.strip(), **parse_date(date),
            **_some(held=held and dollars(held), after=after)}


def new_id(data, name):
    base = "-".join(re.findall(r"[a-z0-9]+", name.lower())) or "item"
    taken = {i["id"] for i in data["items"]}
    return next(i for i in (base, *(f"{base}-{n}" for n in range(2, len(taken) + 3))) if i not in taken)


# --- questions ---


def ask(label, parse=str, default=None, optional=False):
    """Ask until the answer is valid. The default shows in brackets."""
    while True:
        answer = input(f"{label} [{default}]: " if default else f"{label}: ").strip() or default
        if answer is None:
            if optional:
                return None
            print("  This one is needed.")
            continue
        try:
            return parse(answer)
        except DueError as e:
            print(f"  {e}")


def ask_for_item(data):
    try:
        return _ask_for_item(data)
    except (EOFError, KeyboardInterrupt):
        raise DueError("stopped; nothing was saved") from None


def _ask_for_item(data):
    item = {"id": "new", "name": ask("Name"), "owner": ask("Owner", default=data["items"][-1]["owner"] if data["items"] else None)}
    item |= _some(amount=ask("Amount (blank if none)", dollars, optional=True), source=ask("Source (blank if none)", optional=True))
    item |= ask(f"State: {', '.join(ENTRY_STATES)}", _state, default="planned")
    if item["state"] == "waiting":
        item["waiting_on"] = ask("Waiting on whom")
    item["steps"] = []
    print(f"\nSteps: {', '.join(due.TYPES)}. The first letters are enough.")
    while step := _ask_for_step(item):
        item["steps"].append(step)
    print("\n" + due.show_item(item))
    if ask("Save? y or n", lambda a: choice(a, ("yes", "no"), "answer"), default="y") == "no":
        raise DueError("nothing was saved")
    return item


def _ask_for_step(item):
    number = len(item["steps"]) + 1
    first = number == 1
    kind = ask(f"Step {number} type" + ("" if first else " (blank to finish)"), step_type, optional=not first)
    if kind is None:
        return None
    step = {"id": number, "type": kind, "text": ask("  What to do, or what happens")}
    if kind == "hold until":
        step |= _some(held=ask("  Amount held (blank if none)", dollars, optional=True))

    def earlier_step(text):
        return due.find_step(item, step_number(text))["id"]

    def date(text):
        fields = parse_date(text)
        due.check_item({**item, "steps": [*item["steps"], {**step, **fields}]})
        return fields

    if not first:
        step |= _some(after=ask("  Waits for step number (blank if none)", earlier_step, optional=True))
    example = "2030-03-15" if step.get("after") is None else f"2030-03-15, or 45d after step {step['after']}"
    return step | ask(f"  Date ({example}; end with ? if unconfirmed)", date)
