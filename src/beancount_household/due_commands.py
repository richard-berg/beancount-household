"""The `due` command: see the dated list, and enter or change its items."""

import argparse
import datetime
import os
import re
import sys
from pathlib import Path
from typing import Any

from . import due, due_calendar, due_ledger, due_shared
from .due import DueError
from .household import SettingsError
from .ledger_edit import EditError

ENTRY_STATES = ("unconfirmed", "planned", "in progress", "waiting")
DATE_HELP = "2030-03-15, or 45d, 6w or 3m after the step it waits for; add ? if it's unconfirmed"
FILE_HELP = "the list; due.json in this folder if left out"
NO_LEDGER_HELP = "don't read the ledger this time; use what was typed"
TODAY_HELP = "use this as today's date"


def add_parser(sub):
    c = sub.add_parser("due", help="show and edit one dated list of money owed, credits, offers and deadlines")
    c.add_argument("--file", default="due.json", help=FILE_HELP)
    c.add_argument("--no-ledger", action="store_true", help=NO_LEDGER_HELP)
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

    a = action("shared", "record a cost that others owe part of, in the ledger and the list")
    a.add_argument("date", help="the day it was paid, such as 2030-02-01")
    a.add_argument("amount", help="the full cost")
    a.add_argument("payee")
    a.add_argument("description", help="what it was; the item's name")
    a.add_argument("--paid-from", required=True, metavar="ACCOUNT")
    a.add_argument("--category", metavar="ACCOUNT", help="for your part; not needed if others owe all of it")
    a.add_argument("--share", required=True, nargs=2, action="append", metavar=("NAME", "AMOUNT"), help="repeat for each person")
    a.add_argument("--owner", required=True)
    a.add_argument("--by", required=True, metavar="DATE", help="when you expect the money")
    a.add_argument("--group", help="for `due statement`")
    a.add_argument("--today", help=TODAY_HELP)

    a = action("paid", "record what someone paid back on a shared cost, in the ledger")
    a.add_argument("item")
    a.add_argument("amount")
    a.add_argument("--by", required=True, metavar="NAME")
    a.add_argument("--to", required=True, metavar="ACCOUNT", help="the account the money went to")
    a.add_argument("--on", metavar="DATE", help="the day it was paid; today if left out")
    a.add_argument("--today", help=TODAY_HELP)

    a = action("statement", "print what one group owes, and nothing else from the list")
    a.add_argument("group")
    a.add_argument("--all", action="store_true", help="include what's paid in full")
    a.add_argument("--today", help=TODAY_HELP)

    a = action("ledger", "remember which ledger goes with the list")
    a.add_argument("path", help="the main ledger file, or none to forget it")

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
    for flag in ("--name", "--owner", "--amount", "--source", "--group", "--state", "--waiting-on", "--repeats"):
        a.add_argument(flag)
    a.add_argument("--link", help="its link in the ledger, without the ^; needs --account")
    a.add_argument("--account", help="where the ledger keeps what's owed; needs --link")
    for flag in ("--type", "--date", "--text", "--held", "--target", "--kind", "--month-end", "--after", "--counts-account", "--counts-from"):
        a.add_argument(flag, help="needs a step number")
    a.add_argument("--not-done", action="store_true", help="needs a step number")

    a = action("give-up", "stop following an item, and say why")
    a.add_argument("item")
    a.add_argument("reason")


def _parser_with_file():
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument("--file", default=argparse.SUPPRESS, help=FILE_HELP)
    p.add_argument("--no-ledger", action="store_true", default=argparse.SUPPRESS, help=NO_LEDGER_HELP)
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
        text, problems = ACTIONS[args.action](args)
    except (DueError, EditError, SettingsError, OSError) as e:
        return [str(e)]
    print(text)
    return problems


def today():
    return datetime.date.today()


# --- actions ---


def show(args):
    data, day = due.load(args.file), _today(args)
    if args.item:
        return _shown(args, data, due.find_item(data, args.item), day)
    data, warnings, problems = due_ledger.read(args.file, data, data["items"], day, args.no_ledger)
    return _with_warnings(due.view(data, day, args.all), warnings), problems


def _shown(args, data, item, day=None):
    """Everything about one item, and problems with the accounts it names."""
    data, warnings, problems = due_ledger.read(args.file, data, [item], day or today(), args.no_ledger)
    return _with_warnings(due.show_item(due.find_item(data, item["id"])), warnings), problems


def _with_warnings(text, warnings):
    return "\n".join([text, *([""] if warnings else []), *(f"Warning: {w}" for w in warnings)])


def _today(args):
    return due.parse_day(args.today) if args.today else today()


def add(args):
    existed = Path(args.file).exists()
    data: dict[str, Any] = due.load(args.file) if existed else {"version": due.VERSION, "items": []}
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
        # Reload a list created or changed during the questions, and fail if the original disappeared.
        if existed or Path(args.file).exists():
            data = due.load(args.file)
    item["id"] = due.new_id(item["name"], {i["id"] for i in data["items"]})
    data["items"].append(item)
    due.save(args.file, data)
    saved = f"Saved in {Path(args.file).resolve()}"
    return saved if args.name is None else f"{saved}\n{due.show_item(item)}", []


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


def shared(args):
    _needs_ledger(args)
    args.amount, args.by = dollars(args.amount), parse_date(args.by)
    args.share = [(name, dollars(amount)) for name, amount in args.share]
    return "\n".join(due_shared.shared(args.file, args, _today(args))), []


def paid(args):
    _needs_ledger(args)
    args.amount = dollars(args.amount)
    return "\n".join(due_shared.paid(args.file, args, _today(args))), []


def statement(args):
    _needs_ledger(args)
    text, warnings = due_ledger.statement(args.file, due.load(args.file), args.group, _today(args), args.all)
    for warning in warnings:  # kept apart, so the statement can be sent as it is
        print(f"Warning: {warning}", file=sys.stderr)
    return text, []


def ledger(args):
    file = Path(args.file)
    if args.path == "none":
        data = due.load(file)
        data.pop("ledger", None)
        due.save(file, data)
        return "Ledger: none", []
    data = due.load(file) if file.exists() else {"version": due.VERSION, "items": []}
    path = Path(args.path).expanduser()
    if not path.is_file():
        raise DueError(f"{path} doesn't exist")
    try:
        data["ledger"] = Path(os.path.relpath(path.resolve(), file.resolve().parent)).as_posix()
    except ValueError:
        raise DueError(f"{path} must be on the same drive as the list") from None
    due.save(file, data)
    return f"Ledger: {data['ledger']}", []


def _needs_ledger(args):
    if args.no_ledger:
        raise DueError(f"due {args.action} needs the ledger; leave out --no-ledger")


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
    return f"Monthly amount for spending targets: {due.money(data['monthly_spending']) if 'monthly_spending' in data else 'none'}", []


def change(args):
    for_item = _some(name=args.name, owner=args.owner, amount=args.amount, source=args.source, group=args.group, link=args.link,
                     account=args.account, repeats=args.repeats)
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
            _apply(item, for_item, clearable=("amount", "source", "group", "link", "account", "repeats"))
            _clear_pair(item, for_item, ("link", "account"))
            if args.state is not None or args.waiting_on is not None:
                _set_state(item, _state(args.state, args.waiting_on, (*ENTRY_STATES, "arrived")))
            return
        s = due.find_step(item, args.step)
        date = for_step.pop("date", None)
        _apply(s, for_step, clearable=("held", "target", "after", "counts_account", "counts_from"))
        _clear_pair(s, for_step, ("counts_account", "counts_from"))
        if "target" not in s:
            if args.kind is not None:
                raise DueError("--kind needs --target")
            if {args.counts_account, args.counts_from} - {None, "none"}:
                raise DueError("--counts-account and --counts-from need --target")
            for key in ("kind", "counts_account", "counts_from", "progress", "progress_on"):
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
    text, count, numbered = due_calendar.export(due.load(args.file), datetime.datetime.now(datetime.UTC))
    due.write_text(out, text, protect_list=args.file)
    lines = [f"Wrote {due.plural(count, 'event')} to {out.resolve()}"]
    if numbered:
        lines += ["Amounts were left out. These titles still have a number, in case one is an amount:", *(f"  {t}" for t in numbered)]
    return "\n".join(lines), []


ACTIONS = {
    "show": show, "add": add, "step": step, "done": done, "progress": progress, "shared": shared, "paid": paid,
    "statement": statement, "ledger": ledger, "skip": skip, "limit": limit, "calendar": calendar, "change": change, "give-up": give_up,
}


def _edit(args, edit):
    data = due.load(args.file)
    item = due.find_item(data, args.item)
    edit(item)
    due.save(args.file, data)
    return _shown(args, data, item)


def _clear_pair(record, changes, pair):
    """Clearing one of two fields that go together clears both."""
    if "none" in (changes.get(key) for key in pair):
        for key in pair:
            record.pop(key, None)


def _apply(record, changes, clearable):
    parsers = {"amount": dollars, "held": dollars, "target": dollars, "type": step_type, "after": step_number,
               "repeats": repeat, "kind": kind}
    for key, value in changes.items():
        if value == "none" and key in clearable:
            record.pop(key, None)
        else:
            record[key] = parsers.get(key, str.strip)(value)


def _past_day(text):
    day = due.parse_day(text) if text else today()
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
