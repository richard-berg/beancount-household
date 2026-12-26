"""The `due` command: see the dated list, and enter or change its items."""

import argparse
import datetime
import os
import re
import sys
from pathlib import Path
from typing import Any

from . import due, due_calendar, due_ledger
from .due import DueError

ENTRY_STATES = ("unconfirmed", "planned", "in progress", "waiting")
DATE_HELP = "2030-03-15, or 45d, 6w or 3m after the step it waits for; add ? if it's unconfirmed"
FILE_HELP = "the list; due.json in this folder if left out"


def add_parser(sub):
    c = sub.add_parser("due", help="show and edit one dated list of money owed, credits, offers and deadlines")
    c.add_argument("--file", default="due.json", help=FILE_HELP)
    c.set_defaults(action="show", item=None, today=None, all=False, no_ledger=False)
    _view_options(c)
    shared = _parser_with_file()
    actions = c.add_subparsers(metavar="ACTION")

    def action(name, text):
        p = actions.add_parser(name, help=text, description=text, parents=[shared])
        p.set_defaults(action=name)
        return p

    a = action("show", "show what needs doing next, or everything about one item")
    a.add_argument("item", nargs="?", help="an id, or part of a name")
    _view_options(a)

    a = action("share", "set or remove each person's share of a cost")
    a.add_argument("item")
    a.add_argument("amount", help="or none to remove the share")
    a.add_argument("names", metavar="name", nargs="+")
    _no_ledger(a)

    a = action("paid", "record a payment or undo the last one entered")
    a.add_argument("item")
    a.add_argument("amount", nargs="?")
    a.add_argument("--from", dest="payer", metavar="NAME")
    a.add_argument("--on", help="payment date, today if left out")
    a.add_argument("--undo", action="store_true")
    _no_ledger(a)

    a = action("statement", "show just what one group owes")
    a.add_argument("group")
    _view_options(a, statement=True)

    a = action("ledger", "remember a ledger path relative to the list, or none to forget it")
    a.add_argument("path")

    a = action("add", "add an item; asks for each part if you give no name")
    a.add_argument("name", nargs="?")
    _step_arguments(a, optional=True)
    a.add_argument("--owner")
    a.add_argument("--amount")
    a.add_argument("--source", help="a link, or where the terms are")
    a.add_argument("--state", help=f"{', '.join(ENTRY_STATES)}; planned if left out")
    a.add_argument("--waiting-on", help="who, for the waiting state")
    a.add_argument("--repeats", help=", ".join(due.REPEATS))

    a = action("step", "add a step to an item")
    a.add_argument("item")
    _step_arguments(a)
    a.add_argument("--after", type=int, help="number of the step it waits for")

    a = action("done", "mark a step done")
    a.add_argument("item")
    a.add_argument("step", type=int)
    a.add_argument("--on", help="the day it was done; today if left out")

    a = action("progress", "enter the total so far toward a target")
    a.add_argument("item")
    a.add_argument("amount", help="the total, not what was added")
    a.add_argument("--step", type=int, help="its number, if the item has several targets")
    a.add_argument("--on", help="the day the total was right; today if left out")

    a = action("skip", "skip this period of a repeating item")
    a.add_argument("item")
    a.add_argument("reason", nargs="?", default="no reason given")
    a.add_argument("--missed", action="store_true", help="skip every period that's already over")

    a = action("limit", "set how much a month you can put toward spending targets")
    a.add_argument("amount", help="or none")

    a = action("calendar", "write a calendar file to import; importing a newer one updates the same events")
    a.add_argument("out", nargs="?", help="a file name ending in .ics; if left out, the list's name with that ending")

    a = action("change", "change an item, or one of its steps; 'none' clears an optional part")
    a.add_argument("item")
    a.add_argument("step", type=int, nargs="?")
    for flag in ("--name", "--owner", "--amount", "--source", "--state", "--waiting-on", "--repeats", "--group", "--link", "--account"):
        a.add_argument(flag)
    for flag in ("--type", "--date", "--text", "--held", "--target", "--kind", "--month-end", "--after", "--counts-account", "--counts-from"):
        a.add_argument(flag, help="needs a step number")
    a.add_argument("--not-done", action="store_true", help="needs a step number")

    a = action("give-up", "stop following an item, and say why")
    a.add_argument("item")
    a.add_argument("reason")


def _no_ledger(parser):
    parser.add_argument("--no-ledger", action="store_true", default=argparse.SUPPRESS, help="use only typed figures this time")


def _view_options(parser, statement=False):
    _no_ledger(parser)
    parser.add_argument("--today", default=argparse.SUPPRESS, help="show figures as of another day")
    parser.add_argument("--all", action="store_true", default=argparse.SUPPRESS,
                        help="include items paid in full" if statement else "include steps more than 60 days away")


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
    parser.add_argument("--target", help="an amount to reach by the date, for do-by and expires")
    parser.add_argument("--kind", help=f"what the target counts: {', '.join(due.KINDS)}; spending if left out")
    parser.add_argument("--month-end", help="yes or no: does a repeating date always fall on the month's last day?")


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


def _figures(args, data, items, day):
    if "ledger" not in data or args.no_ledger or not items:
        return items
    path = Path(args.file).parent / data["ledger"]
    shown, warnings = due_ledger.figures(path, items, day, statement=args.action == "statement")
    for warning in warnings:
        print(f"Warning: {warning}", file=sys.stderr)
    return shown


def show(args):
    data = due.load(args.file)
    day = due.parse_day(args.today) if args.today else today()
    if args.item:
        item = due.find_item(data, args.item)
        return due.show_item(_figures(args, data, [item], day)[0])
    return due.view({**data, "items": _figures(args, data, data["items"], day)}, day, args.all)


def statement(args):
    data = due.load(args.file)
    day = due.parse_day(args.today) if args.today else today()
    name = args.group.strip().casefold()
    items = [i for i in data["items"] if "group" in i and i["group"].casefold() == name]
    if not items:
        raise DueError(f"unknown group {args.group!r}")
    group = items[0]["group"]
    # Ledger payments can only decrease what is left. Keep excluded items out of warnings too.
    eligible = [i for i in items if i["state"] != "given up" and "amount" in i and (args.all or due.balance(i).left)]
    return due.statement(group, _figures(args, data, eligible, day), day, args.all)


def ledger(args):
    data = due.load(args.file)
    if args.path == "none":
        data.pop("ledger", None)
    else:
        path = Path(args.path)
        data["ledger"] = os.path.relpath(path, Path(args.file).parent) if path.is_absolute() else args.path
    due.save(args.file, data)
    return f"Ledger: {data.get('ledger', 'none')}"


def share(args):
    def edit(item, view):
        shares = item.setdefault("shares", [])
        for raw in args.names:
            name = raw.strip()
            found = next((s for s in shares if s["name"].casefold() == name.casefold()), None)
            if args.amount == "none":
                if not found:
                    raise DueError(f"no share for {name!r}")
                if due.balance(view, found).paid:
                    raise DueError(f"{found['name']} has a recorded payment")
                shares.remove(found)
            elif found:
                found["amount"] = dollars(args.amount)
            else:
                shares.append({"name": name, "amount": dollars(args.amount)})
        if not shares:
            del item["shares"]
    return _edit_payments(args, edit)


def paid(args):
    def edit(item, view):
        if args.undo:
            if any(v is not None for v in (args.amount, args.on, args.payer)):
                raise DueError("use --undo on its own")
            if not item.get("payments"):
                raise DueError("no payment to undo")
            item["payments"].pop()
            if not item["payments"]:
                del item["payments"]
            return
        if args.amount is None:
            raise DueError("give an amount or --undo")
        payment = {"amount": dollars(args.amount), "date": str(_past_day(args.on))}
        if "shares" in item:
            if args.payer is None:
                choices = [s for s in item["shares"] if due.balance(view, s).left]
                if len(choices) != 1:
                    raise DueError("say who paid with --from NAME")
            else:
                choices = [s for s in item["shares"] if s["name"].casefold() == args.payer.strip().casefold()]
                if not choices:
                    raise DueError(f"no share for {args.payer!r}")
            payment["from"] = choices[0]["name"]
        elif args.payer is not None:
            raise DueError("--from is only for an item with shares")
        item.setdefault("payments", []).append(payment)
    return _edit_payments(args, edit)


def _edit_payments(args, edit):
    data = due.load(args.file)
    item = due.find_item(data, args.item)
    view = _figures(args, data, [item], today())[0] if "link" in item else item
    try:
        edit(item, view)
    except DueError as e:
        raise DueError(f"{item['name']}: {e}") from None
    due.save(args.file, data)
    return due.show_item(item)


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
            **_some(repeats=args.repeats and repeat(args.repeats)),
            "steps": [_step(1, args)],
        }
    elif any(given) or any((args.owner, args.amount, args.source, args.state, args.waiting_on, args.repeats,
                            args.held, args.target, args.kind, args.month_end)):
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
        item["steps"].append(_step(number, args, args.after))
    return _edit(args, edit)


def done(args):
    def edit(item):
        s = due.find_step(item, args.step)
        if "done" in s:
            raise DueError(f"{item['name']}: step {args.step} was already done on {s['done']}")
        s["done"] = str(_past_day(args.on))
        if all("done" in s for s in item["steps"]) and item["state"] != "given up":
            if "repeats" in item:
                due.next_period(item)
            else:
                _set_state(item, {"state": "arrived"})
    return _edit(args, edit)


def progress(args):
    def edit(item):
        targets = [s for s in item["steps"] if "target" in s and "done" not in s]
        if args.step is not None:
            s = due.find_step(item, args.step)
            if s not in targets:
                raise DueError(f"{item['name']}: step {args.step} has no unfinished target")
        elif len(targets) == 1:
            s = targets[0]
        else:
            raise DueError(f"{item['name']} has {due.plural(len(targets), 'unfinished target')}" + ("; add --step" if targets else ""))
        s.update(progress=dollars(args.amount, zero=True), progress_on=str(_past_day(args.on)))
    return _edit(args, edit)


def skip(args):
    def edit(item):
        if "repeats" not in item or item["state"] == "given up":
            raise DueError(f"{item['name']} doesn't repeat; to stop following it, run: due give-up {item['id']} REASON")
        count = due.periods_missed(item, today()) if args.missed else 1
        if not count:
            raise DueError(f"{item['name']}: no period is over yet; leave out --missed to skip this one")
        for _ in range(count):
            due.next_period(item, args.reason.strip())
    return _edit(args, edit)


def limit(args):
    data = due.load(args.file)
    data.pop("monthly_spending", None)
    if args.amount != "none":
        data["monthly_spending"] = dollars(args.amount)
    due.save(args.file, data)
    return f"Monthly amount for spending targets: {due.money(data['monthly_spending']) if 'monthly_spending' in data else 'none'}"


def change(args):
    for_item = _some(name=args.name, owner=args.owner, amount=args.amount, source=args.source, repeats=args.repeats,
                     group=args.group, link=args.link, account=args.account)
    for_step = _some(type=args.type, date=args.date, text=args.text, held=args.held, target=args.target, kind=args.kind, after=args.after,
                     counts_account=args.counts_account, counts_from=args.counts_from)
    changes_item = bool(for_item) or args.state is not None or args.waiting_on is not None
    changes_step = bool(for_step) or args.not_done or args.month_end is not None
    if args.step is None and changes_step:
        raise DueError("say which step to change, by its number")
    if args.step is not None and changes_item:
        raise DueError("leave out the step number to change the item itself")
    if not changes_item and not changes_step:
        raise DueError("nothing to change; see due change --help")

    def edit(item):
        if args.step is None:
            _clear_pair(item, for_item, "link", "account")
            _apply(item, for_item, clearable=("amount", "source", "repeats", "group"))
            if args.state is not None or args.waiting_on is not None:
                _set_state(item, _state(args.state, args.waiting_on, (*ENTRY_STATES, "arrived")))
            return
        s = due.find_step(item, args.step)
        date = for_step.pop("date", None)
        _clear_pair(s, for_step, "counts_account", "counts_from")
        _apply(s, for_step, clearable=("held", "target", "after"))
        if "target" not in s:
            if args.kind is not None:
                raise DueError("--kind needs --target")
            if "counts_account" in for_step or "counts_from" in for_step:
                raise DueError(f"{item['name']}: step {args.step}: counts_account and counts_from need a target")
            for key in ("kind", "progress", "progress_on", "counts_account", "counts_from"):
                s.pop(key, None)
        elif args.target is not None:
            s.setdefault("kind", "spending")
        if date is not None:
            s.pop("unconfirmed", None)
            s.pop("day", None)
            s.update(parse_date(date))
        if args.month_end is not None:
            s["day"] = month_end(args.month_end, s["date"])
        if args.not_done:
            if "done" not in s and item.get("history"):
                due.previous_period(item, args.step)
            elif s.pop("done", None) is None:
                raise DueError(f"{item['name']}: step {args.step} isn't done")
            if item["state"] == "arrived":
                _set_state(item, {"state": "in progress"})
    return _edit(args, edit)


def give_up(args):
    return _edit(args, lambda item: _set_state(item, {"state": "given up", "reason": args.reason.strip()}))


def calendar(args):
    out = Path(args.out) if args.out else Path(args.file).with_suffix(".ics")
    if out.suffix.lower() != ".ics":
        raise DueError(f"{out} must end in .ics")
    data = due.load(args.file)
    if "ledger" in data and out.resolve() == (Path(args.file).parent / data["ledger"]).resolve():
        raise DueError("choose a calendar file separate from the ledger")
    text, count, numbered = due_calendar.export(data, datetime.datetime.now(datetime.UTC))
    due.write_text(out, text)
    lines = [f"Wrote {due.plural(count, 'event')} to {out.resolve()}"]
    if numbered:
        lines += ["Amounts were left out. These titles still have a number, in case one is an amount:", *(f"  {t}" for t in numbered)]
    return "\n".join(lines)


ACTIONS = {
    "show": show, "add": add, "step": step, "done": done, "progress": progress, "skip": skip, "limit": limit,
    "paid": paid, "share": share, "statement": statement, "ledger": ledger,
    "calendar": calendar, "change": change, "give-up": give_up,
}


def _edit(args, edit):
    data = due.load(args.file)
    item = due.find_item(data, args.item)
    edit(item)
    due.save(args.file, data)
    return due.show_item(item)


def _clear_pair(record, changes, first, second):
    if changes.get(first) == "none" or changes.get(second) == "none":
        for key in (first, second):
            record.pop(key, None)
            changes.pop(key, None)


def _apply(record, changes, clearable):
    parsers = {"amount": dollars, "held": dollars, "target": dollars, "type": step_type, "after": step_number,
               "repeats": repeat, "kind": kind}
    for key, value in changes.items():
        if value == "none" and key in clearable:
            record.pop(key, None)
        else:
            record[key] = parsers.get(key, str.strip)(value)


def _past_day(text):
    day = due.parse_day(text) if text is not None else today()
    if day > today():
        raise DueError(f"{day} is in the future; use the day it happened")
    return day


def _set_state(item, fields):
    for key in ("waiting_on", "reason"):
        item.pop(key, None)
    item.update(fields)


def _some(**fields):
    return {k: v for k, v in fields.items() if v is not None}


# --- reading what someone typed ---


def dollars(text, zero=False):
    """Accept $1,200.50 as well as 1200.50. A comma anywhere else is an error."""
    text = text.strip().removeprefix("$")
    if re.fullmatch(r"\d{1,3}(,\d{3})+(\.\d\d)?", text):
        text = text.replace(",", "")
    due.check_amount({"amount": text}, "amount", zero)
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


def repeat(text):
    return choice(text, due.REPEATS, "repeats")


def kind(text):
    return choice(text, due.KINDS, "kind of target")


def month_end(text, date):
    """Turn yes or no into the day of the month a repeating date aims for."""
    return 31 if choice(text, ("yes", "no"), "month end") == "yes" else due.parse_day(date).day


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


def _step(number, args, after=None):
    step = {"id": number, "type": step_type(args.type), "text": args.text.strip(), **parse_date(args.date),
            **_some(held=args.held and dollars(args.held), after=after)}
    if args.target is not None:
        step |= {"target": dollars(args.target), "kind": kind(args.kind or "spending")}
    elif args.kind is not None:
        raise DueError("--kind needs --target")
    if args.month_end is not None:
        step["day"] = month_end(args.month_end, step["date"])
    return step


def new_id(data, name):
    # The id becomes a permanent calendar UID, even if shares are first entered much later.
    words = due_calendar.PLAIN_NUMBER.sub(" ", due_calendar.LOOKS_LIKE_MONEY.sub(" ", name))
    base = "-".join(re.findall(r"[a-z0-9]+", words.lower())) or "item"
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
    item |= _some(repeats=ask(f"Repeats: {', '.join(due.REPEATS)} (blank if it doesn't)", repeat, optional=True))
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
    type_ = ask(f"Step {number} type" + ("" if first else " (blank to finish)"), step_type, optional=not first)
    if type_ is None:
        return None
    step = {"id": number, "type": type_, "text": ask("  What to do, or what happens")}
    if type_ == "hold until":
        step |= _some(held=ask("  Amount held (blank if none)", dollars, optional=True))
    if type_ in due.WITH_TARGET:
        step |= _some(target=ask("  Amount to reach, such as a spending target (blank if none)", dollars, optional=True))
    if "target" in step:
        step["kind"] = ask(f"  It counts {', '.join(due.KINDS)}", kind, default="spending")

    def earlier_step(text):
        return due.find_step(item, step_number(text))["id"]

    def date(text):
        fields = parse_date(text)
        if "repeats" in item and due.month_end_unclear(fields["date"], due.REPEATS[item["repeats"]]):
            fields["day"] = ask("  Always the last day of the month? yes or no", lambda a: month_end(a, fields["date"]))
        due.check_item({**item, "steps": [*item["steps"], {**step, **fields}]})
        return fields

    if not first:
        step |= _some(after=ask("  Waits for step number (blank if none)", earlier_step, optional=True))
    example = "2030-03-15" if step.get("after") is None else f"2030-03-15, or 45d after step {step['after']}"
    return step | ask(f"  Date ({example}; end with ? if unconfirmed)", date)
