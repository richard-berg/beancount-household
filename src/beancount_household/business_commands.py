"""Enter a business purchase or print a yearly report."""

import argparse
import os
import re
import stat
import time
from contextlib import contextmanager
from datetime import date
from decimal import Decimal, localcontext
from pathlib import Path
from uuid import uuid4

from beancount import loader
from beancount.core import getters
from beancount.parser import parser

from . import atomic, business_report, due, household
from .acemoney import LEDGER_PRECISION, LITERAL_LIMIT

HAND = "by-hand.beancount"
MAX_WRITE_ATTEMPTS = 3


def add_parser(sub):
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--ledger", default=argparse.SUPPRESS, help="main ledger (default: main.beancount)")
    shared.add_argument("--settings", default=argparse.SUPPRESS, help="settings (default: household.toml beside the ledger)")
    command = sub.add_parser("business", parents=[shared], help="enter purchases and report income and expenses")
    actions = command.add_subparsers(dest="action", required=True)
    add = actions.add_parser("add", parents=[shared], help="record a purchase, asking for each part if given none")
    add.add_argument("date", nargs="?", help="purchase date, such as 2030-05-20")
    add.add_argument("amount", nargs="?", help="positive USD amount")
    add.add_argument("payee", nargs="?")
    add.add_argument("--from", dest="source", metavar="ACCOUNT", help="asset or liability used to pay")
    add.add_argument("--category", metavar="ACCOUNT", help="household expense account")
    add.add_argument("--business", metavar="KEY")
    add.add_argument("--purpose", help="business reason and narration")
    add.add_argument("--receipt", help="where to find the receipt")
    add.add_argument("--today", help="use this date as today")
    report = actions.add_parser("report", parents=[shared], help="show totals and missing details")
    report.add_argument("year", type=int)
    report.add_argument("--business", metavar="KEY", help="show just one business")


def run(args):
    try:
        name = os.path.expandvars(os.path.expanduser(getattr(args, "ledger", "main.beancount")))
        ledger = Path(os.path.abspath(name))
        if args.action == "add":
            _purchase_details(args)
        settings = household.load(ledger, getattr(args, "settings", None))
        if args.business is not None and args.business not in settings.businesses:
            raise ValueError(f"no business called {args.business!r} in the household settings")
        if args.action == "add":
            _add(ledger, args)
            print(f"Saved in {ledger.with_name(HAND)}")
            return []
        text, problems = _report(ledger, settings, args.year, args.business)
        print(text)
        return problems
    except (OSError, ValueError) as error:
        return [str(error)]


def _report(ledger, settings, year, business):
    if not 1 <= year <= 9999:
        raise ValueError("use a calendar year such as 2030")

    # Discover nested and globbed includes before booking. The label checker
    # reopens these paths, so verify both reads before matching by line number.
    files = loader._parse_recursive([(str(ledger), True)], log_timings=None)[2]["include"]
    before = _versions(files)
    entries, files = _load(ledger)
    sources = business_report.Sources(entries, files, settings)
    if before != _versions(files):
        raise ValueError("Ledger files changed while preparing the report. Try again")
    with localcontext(prec=LEDGER_PRECISION):
        return business_report.report(entries, sources, settings, year, business)


def _versions(files):
    versions = {}
    for filename in files:
        info = os.stat(filename)
        versions[filename] = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    return versions


def _purchase_details(args):
    fields = {
        "date": "Date (YYYY-MM-DD)", "amount": "Amount (USD)", "payee": "Payee",
        "source": "From account", "category": "Expense category", "business": "Business key",
        "purpose": "Purpose", "receipt": "Receipt (blank if none)",
    }
    if all(getattr(args, key) is None for key in fields):
        try:
            for key, prompt in fields.items():
                answer = input(f"{prompt}: ")
                setattr(args, key, None if key == "receipt" and not answer else answer)
        except (EOFError, KeyboardInterrupt):
            raise ValueError("stopped without saving the purchase") from None
    for key, prompt in fields.items():
        value = getattr(args, key)
        if key == "receipt" and value is None:
            continue
        if not value or not value.strip():
            raise ValueError(f"{prompt} is required")
        if value.splitlines() != [value]:
            raise ValueError(f"{prompt} cannot contain line breaks")


def _missing_include(files, hand):
    # Loader errors give the include text but omit the declaring filename.
    # Resolve each explicit include relative to the file that declared it.
    if not hand.exists():
        for filename in files:
            _, _, options = parser.parse_file(filename)
            for name in options["include"]:
                if Path(os.path.abspath(Path(filename).parent / name)) == hand:
                    return name
    return None


def _load(ledger, *, adding=False):
    # Require the same validation as check, then book wide amounts without
    # rounding them. Either precision can expose an imbalance the other hides.
    with localcontext() as context:
        if context.prec != LEDGER_PRECISION:
            _checked_ledger(ledger, adding)
            context.prec = LEDGER_PRECISION
        return _checked_ledger(ledger, adding)


def _checked_ledger(ledger, adding):
    # Bypass the disk cache. Reports leave the folder untouched and
    # verification must see the exact bytes just written.
    entries, errors, options = loader._uncached_load_file(str(ledger), log_timings=None, extra_validations=None, encoding=None)
    files = options["include"]
    problems = []
    hand = ledger.with_name(HAND)
    if adding and hand not in map(Path, files):
        name = _missing_include(files, hand)
        if name is None:
            problems.append(f'add this line to {ledger}: include "{HAND}"')
        elif (len(errors) == 1 and isinstance(errors[0], loader.LoadError)
              and errors[0].message == f'File glob "{name}" does not match any files'):
            return entries, files
    problems.extend(f"{e.source.get('filename', '?')}:{e.source.get('lineno', '?')}: {e.message}" for e in errors)
    if problems:
        raise ValueError("\n".join(problems))
    return entries, files


def _quote(text):
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _add(ledger, args):
    today = due.parse_day(args.today) if args.today is not None else date.today()
    day = due.parse_day(args.date)
    if day > today:
        raise ValueError(f"{day} is in the future")
    if not re.fullmatch(r"(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)", args.amount) or Decimal(args.amount) <= 0:
        raise ValueError("amount must be a positive number in USD, such as 25 or 19.95")
    amount = format(Decimal(args.amount), "f")
    if len(amount) > LITERAL_LIMIT:
        raise ValueError(f"amount is longer than the {LITERAL_LIMIT} characters Beancount can read")
    if not args.source.startswith(("Assets:", "Liabilities:")):
        raise ValueError("--from must be under Assets: or Liabilities:")
    if not args.category.startswith("Expenses:"):
        raise ValueError("--category must be under Expenses:")

    lines = [
        f"{day} ! {_quote(args.payee)} {_quote(args.purpose)}",
        f"  {args.source}  -{amount} USD",
        f"  {args.category}  {amount} USD",
        f"    business: {_quote(args.business)}",
        f"    purpose: {_quote(args.purpose)}",
    ]
    if args.receipt is not None:
        lines.append(f"    receipt: {_quote(args.receipt)}")
    lines.append(f"    added: {today}")

    hand = ledger.with_name(HAND)
    entry = "\n".join(lines) + "\n"
    with _exclusive_add(hand):
        for attempt in range(MAX_WRITE_ATTEMPTS):
            try:
                _append(ledger, hand, day, (args.source, args.category), entry)
                return
            except _Changed as conflict:
                # Restart from the ledger checks so the new entries are validated too.
                if not conflict.append_only or attempt + 1 == MAX_WRITE_ATTEMPTS:
                    raise


@contextmanager
def _exclusive_add(hand):
    """Lock a stable name, since replacing the file also replaces its inode."""
    lock = hand.with_name(f".{hand.name}.lock")
    deadline = time.monotonic() + 10
    while True:
        try:
            lock.mkdir()
            break
        except FileExistsError:
            if time.monotonic() >= deadline:
                raise ValueError(f"{hand} is busy. Check for another business add before removing {lock}") from None
            time.sleep(0.05)
    try:
        yield
    finally:
        lock.rmdir()


def _read(hand):
    try:
        info = hand.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"{hand} must be a regular file")
    # Keep CRLF and a missing final newline exactly as written.
    return hand.read_bytes().decode("utf-8")


class _Changed(ValueError):
    """Another editor changed the file while a replacement was staged."""

    def __init__(self, hand, expected, current):
        super().__init__(f"{hand} changed while saving. Check the file before trying again")
        self.append_only = current is not None and current.startswith(expected or "")


def _replace(hand, expected, replacement, *, recovering=False):
    if expected is None:
        try:
            atomic.write_text(hand, replacement, create=True)
        except FileExistsError:
            raise _Changed(hand, expected, _read(hand)) from None
        return

    # An editor can still append between the last check and replace/unlink.
    # Keep a name for the displaced inode until we have checked it afterwards.
    saved = hand.with_name(f".{hand.name}.{uuid4().hex}.recovery")
    os.link(hand, saved, follow_symlinks=False)

    def check():
        current = _read(hand)
        if current != expected or not hand.samefile(saved):
            raise _Changed(hand, expected, current)

    try:
        if replacement is None:
            check()
            hand.unlink()
        else:
            atomic.write_text(hand, replacement, before_replace=check)
    except BaseException:
        saved.unlink()
        raise

    try:
        displaced = _read(saved)
        if displaced != expected:
            # Restore the editor's version before retrying the add or rollback.
            # Never overwrite another concurrent edit to make that recovery.
            if recovering or displaced is None:
                raise ValueError("another change during recovery")
            _replace(hand, replacement, displaced, recovering=True)
            if _read(saved) != displaced:
                raise ValueError("the editor kept writing during recovery")
    except (OSError, ValueError) as error:
        raise ValueError(f"{hand} changed. Check the displaced file at {saved} before retrying: {error}") from error
    saved.unlink()
    if displaced != expected:
        raise _Changed(hand, expected, displaced)


def _rollback(hand, original, candidate):
    # Remove only our addition. An editor may have appended after we saved,
    # including while the rollback itself was being flushed to disk.
    for _ in range(MAX_WRITE_ATTEMPTS):
        current = _read(hand)
        if current is None or not current.startswith(candidate):
            break
        suffix = current[len(candidate):]
        restored = original
        if suffix:
            prefix = original or ""
            if prefix and not prefix.endswith("\n") and not suffix.startswith(("\r", "\n")):
                prefix += "\n"
            restored = prefix + suffix
        try:
            _replace(hand, current, restored)
            return
        except _Changed:
            continue
    raise ValueError(f"{hand} changed during validation. Check the purchase manually")


def _append(ledger, hand, day, required_accounts, entry):
    original = _read(hand)
    if hand == ledger or (original is not None and hand.samefile(ledger)):
        raise ValueError(f"{hand} must be a separate regular file beside the main ledger")
    entries, _ = _load(ledger, adding=True)
    accounts = getters.get_account_open_close(entries)
    for account in required_accounts:
        opened, closed = accounts.get(account, (None, None))
        if not opened or opened.date > day or (closed and closed.date < day):
            raise ValueError(f"{account} is not open on {day}")

    prefix = original or ""
    if prefix:
        prefix += "\n" if prefix.endswith("\n") else "\n\n"
    candidate = prefix + entry
    _replace(hand, original, candidate)
    try:
        _, files = _load(ledger)
        if hand not in map(Path, files):
            raise ValueError(f"{ledger} no longer includes {hand}")
    except BaseException as error:
        try:
            _rollback(hand, original, candidate)
        except (OSError, ValueError) as failure:
            raise ValueError(f"{error}\nCould not undo the purchase: {failure}") from error
        raise
    if not (_read(hand) or "").startswith(candidate):
        raise ValueError(f"{hand} changed during validation. Check the purchase before trying again")
