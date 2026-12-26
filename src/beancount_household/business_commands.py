"""Enter purchases and report the year's business income and expenses."""

import argparse
from datetime import date
from pathlib import Path

from . import business

LEDGER_HELP = "main ledger, default main.beancount in this folder"


def add_parser(sub):
    command = sub.add_parser("business", help=__doc__)
    command.add_argument("--ledger", default="main.beancount", help=LEDGER_HELP)
    actions = command.add_subparsers(dest="action", required=True)

    add = actions.add_parser("add", help="record one purchase, or ask for each part if given no arguments")
    add.add_argument("day", nargs="?", metavar="DATE", help="purchase date in YYYY-MM-DD")
    add.add_argument("amount", nargs="?", metavar="AMOUNT", help="positive amount in USD")
    add.add_argument("payee", nargs="?", metavar="PAYEE")
    add.add_argument("--from", dest="source", metavar="ACCOUNT", help="Assets: or Liabilities: account")
    add.add_argument("--category", metavar="ACCOUNT", help="Expenses: account")
    add.add_argument("--business", dest="key", metavar="KEY")
    add.add_argument("--purpose", metavar="TEXT")
    add.add_argument("--receipt", metavar="TEXT", help="where the receipt is kept")
    add.add_argument("--today", help="use this date as today")

    report = actions.add_parser("report", help="show annual totals and missing details")
    report.add_argument("year", type=int, metavar="YEAR")
    report.add_argument("--business", dest="key", metavar="KEY", help="only this business")
    for action in (add, report):
        action.add_argument("--ledger", default=argparse.SUPPRESS, help=LEDGER_HELP)


def _purchase(args):
    prompts = {
        "day": "Date (YYYY-MM-DD)", "amount": "Amount in USD", "payee": "Payee", "source": "Paid from",
        "category": "Expense category", "key": "Business key", "purpose": "Purpose", "receipt": "Receipt (optional)",
    }
    fields = {k: getattr(args, k) for k in prompts}
    if all(v is None for v in fields.values()):
        try:
            return {k: input(f"{prompt}: ") for k, prompt in prompts.items()}
        except (EOFError, KeyboardInterrupt):
            raise business.BusinessError("stopped, nothing was saved") from None
    if any(v is None for k, v in fields.items() if k != "receipt"):
        raise business.BusinessError("give DATE AMOUNT PAYEE, --from, --category, --business and --purpose, or leave them all out")
    return fields


def run(args):
    try:
        ledger = Path(args.ledger).resolve()
        if args.action == "add":
            fields = _purchase(args)
            today = business.parse_date(args.today) if args.today is not None else date.today()
            hand = business.add(ledger, today=today, **fields)
            print(f"Saved in {hand}")
            return []
        text, problems = business.report(ledger, args.year, args.key)
        print(text)
        return problems
    except (business.BusinessError, OSError, UnicodeError) as e:
        return [str(e)]
