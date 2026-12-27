"""Record a cost that others owe part of, and what they pay back. Each is one new entry in the ledger, marked `!`."""

from datetime import date
from decimal import Decimal
from pathlib import Path

from . import due, due_ledger, household
from .bank_import import MATCH_DAYS
from .due import DueError
from .due_ledger import Owed, Person, dollars, under
from .ledger_edit import Ledger, money, quote_exact

PAYS = ("Assets:", "Liabilities:")
ACCOUNT_WIDTH, AMOUNT_WIDTH = 26, 7  # so amounts line up from one entry to the next


def shared(file, args, today: date) -> list[str]:
    """Add the entry to the ledger and an item to the list, or neither. Return lines to print."""
    data = due.load(file)
    before = Path(file).read_bytes()
    day, amount = _past(args.date, today), Decimal(args.amount)
    shares = _shares(args.share, amount)
    mine = amount - sum(shares.values())
    payee, name = _line(args.payee, "payee"), _line(args.description, "description")
    path = _ledger_path(file, data)
    owed_account = household.load(path).owed_account
    if owed_account is None:
        raise DueError(f'say where shares go: add owed_account = "Assets:Owed" to {path.with_name("household.toml")}, above any [section]')
    _paying_account(args.paid_from, owed_account)
    if mine and not args.category:
        raise DueError(f"your part is {dollars(mine)}, so it needs --category")
    if args.category and not args.category.startswith("Expenses:"):
        raise DueError(f"{args.category}: the category must be under Expenses:")

    ledger = Ledger(path)
    for account in (args.paid_from, owed_account, *([args.category] if mine else [])):
        ledger.require_open(account, day)
    links = {link for e in ledger.entries for link in getattr(e, "links", None) or ()}
    link = due.new_id(name, {i["id"] for i in data["items"]} | {i["link"] for i in data["items"] if "link" in i} | links)
    item = {
        "id": link, "name": name, "owner": args.owner.strip(), **({"group": args.group.strip()} if args.group is not None else {}),
        "link": link, "account": owed_account, "state": "waiting", "waiting_on": ", ".join(shares),
        "steps": [{"id": 1, "type": "expect by", "text": "shares paid back", **args.by}],
    }
    data["items"].append(item)
    due.validate(data)

    entry = [f"{day} ! {quote_exact(payee)} {quote_exact(name)} ^{link}", _posting(args.paid_from, -amount)]
    if mine:
        entry.append(_posting(args.category, mine))
    for who, share in shares.items():
        entry += [_posting(owed_account, share), f"    from: {quote_exact(who)}"]
    notes = ledger.similar(args.paid_from, -amount, day, MATCH_DAYS)
    ledger.insert(day, "\n".join(entry))
    changed, = ledger.render()
    if Path(file).read_bytes() != before:
        raise DueError(f"{file} changed since it was read; run this again")
    due.save(file, data)
    try:
        ledger.write()  # puts its own file back if it fails
    except BaseException:
        due.write_text(file, before.decode("utf-8"))
        raise
    figures = Owed(amount, [Person(who, share) for who, share in shares.items()])
    return [f"Added to {changed}:", *entry, *notes, f"Saved in {Path(file).resolve()}:", due.show_item({**item, "owed": figures})]


def paid(file, args, today: date) -> list[str]:
    """Add a repayment to the ledger. The list doesn't change. Return lines to print."""
    data = due.load(file)
    item = due.find_item(data, args.item)
    if "link" not in item:
        raise DueError(f"{item['name']} isn't a shared cost in the ledger")
    day, amount = _past(args.on, today) if args.on else today, Decimal(args.amount)
    account = item["account"]
    _paying_account(args.to, account)

    ledger = Ledger(_ledger_path(file, data))
    for name in (args.to, account):
        ledger.require_open(name, day)
    figures = due_ledger.owed(item, due_ledger.book(ledger.entries, today))
    wanted = " ".join(args.by.split()).casefold()
    person = next((p for p in figures.people if p.name and p.name.casefold() == wanted), None)
    if person is None or person.name is None or person.left <= 0:
        raise DueError(f"{person or args.by} owes nothing on {item['name']}")
    if amount > person.left:
        raise DueError(f"{person} has only {dollars(person.left)} left on {item['name']}")

    entry = [f"{day} ! {quote_exact(person.name)} {quote_exact(item['name'])} ^{item['link']}",
             _posting(args.to, amount), _posting(account, -amount), f"    from: {quote_exact(person.name)}"]
    notes = ledger.similar(args.to, amount, day, MATCH_DAYS)
    ledger.insert(day, "\n".join(entry))
    changed, = ledger.render()
    ledger.write()
    person.paid.append((day, amount))
    return [f"Added to {changed}:", *entry, *notes, *(f"Warning: {w}" for w in figures.warnings),
            f"{item['name']}: {figures.summary()}", *(f"  {line}" for line in figures.lines())]


def _posting(account: str, amount: Decimal) -> str:
    return f"  {account:<{ACCOUNT_WIDTH}}  {money(amount):>{AMOUNT_WIDTH}} USD"


def _past(text: str, today: date) -> date:
    day = due.parse_day(text)
    if day > today:
        raise DueError(f"{day} is in the future; use the day it happened")
    return day


def _line(text: str, what: str) -> str:
    if not text.strip() or not text.strip().isprintable():
        raise DueError(f"{what} must be one line of text, not {text!r}")
    return text.strip()


def _shares(given, amount: Decimal) -> dict[str, Decimal]:
    shares: dict[str, Decimal] = {}
    for name, share in given:
        name = " ".join(_line(name, "a name").split())
        if name.casefold() in (n.casefold() for n in shares):
            raise DueError(f"{name} has two shares; add them together")
        shares[name] = Decimal(share)
    if sum(shares.values()) > amount:
        raise DueError(f"the shares add up to {dollars(sum(shares.values(), Decimal(0)))}, more than the {dollars(amount)} it cost")
    return shares


def _paying_account(account: str, owed_account: str) -> None:
    if not account.startswith(PAYS):
        raise DueError(f"{account}: use an account under Assets: or Liabilities:")
    if under(account, owed_account):
        raise DueError(f"{account} is where shares are kept; use the account the money moved through")


def _ledger_path(file, data) -> Path:
    path = due_ledger.path_of(file, data)
    if path is None:
        raise DueError("this needs the ledger; set it with: due ledger PATH")
    if not path.is_file():
        raise DueError(f"{path} doesn't exist; set the ledger with: due ledger PATH")
    return path
