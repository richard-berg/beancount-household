"""Tools for a household Beancount ledger."""

import argparse
import collections
import sys
from datetime import date
from pathlib import Path

from beancount.core import data

from . import (
    acemoney,
    acemoney_sanitize,
    bank_files,
    bank_import,
    business_add,
    business_report,
    checks,
    due_commands,
    entries,
    household,
    labels,
    ledger_edit,
    loans,
    pay_import,
    paystubs,
    status,
)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="command", required=True)
    c = sub.add_parser("paystub", help="print entries for pay stubs, or put them in a ledger")
    c.add_argument("--config", required=True, help="see examples/paystubs.toml")
    c.add_argument("--ledger", help="enter them here, replacing the deposits they explain; see `waiting` in the config")
    c.add_argument("--write", action="store_true", help="change the ledger; without this, only show what would change")
    c.add_argument("files", nargs="+")
    c = sub.add_parser("check", help="check a ledger for problems Beancount doesn't catch")
    c.add_argument("ledger")
    c.add_argument("--settings", help="businesses and labels (default: household.toml beside the ledger)")
    c.add_argument("--limits", help="TOML file with the number of known problems to tolerate")
    c = sub.add_parser("incomplete", help="list entries that still need a category, details or a clear payee")
    c.add_argument("ledger")
    c.add_argument("--settings", help="businesses, labels and parts (default: household.toml beside the ledger)")
    c.add_argument("--kind", choices=list(status.KINDS), action="append", help="only these; can be repeated")
    c.add_argument("--since", type=date.fromisoformat, default=date.min, metavar="YYYY-MM-DD")
    c = sub.add_parser("bank", help="bring downloaded bank files into a ledger, one reviewed step at a time")
    c.add_argument("step", choices=("rows", "transfers", "loans", "reconcile"))
    c.add_argument("config", help="see examples/import.toml")
    c.add_argument("--write", action="store_true", help="change the ledger; without this, only show what would change")
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--ledger", default="main.beancount", help="default: main.beancount in this folder")
    shared.add_argument("--settings", help="businesses and labels (default: household.toml beside the ledger)")
    actions = sub.add_parser("business", help="enter a business purchase, or report a year").add_subparsers(dest="action", required=True)
    c = actions.add_parser("add", parents=[shared], help="add a purchase to the ledger; asks for each part if you give none")
    c.add_argument("date", nargs="?", help="such as 2030-05-20")
    c.add_argument("amount", nargs="?", help="in USD, above zero")
    c.add_argument("payee", nargs="?")
    c.add_argument("--from", dest="source", metavar="ACCOUNT", help="the account that paid")
    c.add_argument("--category", metavar="ACCOUNT", help="the usual expense account")
    c.add_argument("--business", metavar="KEY")
    c.add_argument("--purpose", help="why it was for the business")
    c.add_argument("--receipt", help="where the receipt is")
    c.add_argument("--today", metavar="YYYY-MM-DD", help="use this as today's date")
    c = actions.add_parser("report", parents=[shared], help="a year's income, expenses and missing details for each business")
    c.add_argument("year", type=int)
    c.add_argument("--business", metavar="KEY", help="only this one")
    c = sub.add_parser("scan", help="look for secrets and source documents in the files git would commit")
    c.add_argument("root", nargs="?", default=".")
    c = sub.add_parser("convert-acemoney", help="build a ledger's history from an AceMoney XML export, then verify it")
    c.add_argument("xml")
    c.add_argument("out", help="ledger folder, containing main.beancount")
    c.add_argument("--config", help="see examples/acemoney.toml")
    c.add_argument("--db", default=":memory:", help="also keep the data in this SQLite file")
    c.add_argument("--force", action="store_true", help="overwrite existing files; review the git diff for lost edits")
    c = sub.add_parser("verify-acemoney", help="compare a ledger with an AceMoney XML export")
    c.add_argument("xml")
    c.add_argument("ledger")
    c.add_argument("--config", help="see examples/acemoney.toml")
    c = sub.add_parser("sanitize-acemoney", help="copy an AceMoney XML export without its online banking logins")
    c.add_argument("xml")
    c.add_argument("out", help="new file; compressed if the name ends in .gz")
    c.add_argument("--force", action="store_true", help="overwrite an existing copy")
    due_commands.add_parser(sub)
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    problems = []
    limit = 50
    if args.command == "paystub":
        if args.write and not args.ledger:
            ap.error("--write needs --ledger")
        config = entries.load_config(args.config)
        if args.ledger:
            try:
                problems = pay_import.run(args.files, config, args.ledger, args.write)
            except (paystubs.StubError, ledger_edit.EditError) as e:
                problems = [str(e)]
        else:
            problems = paystub(args.files, config)
    elif args.command == "check":
        problems, notes, counts, n = checks.run(args.ledger, args.limits, args.settings)
        limit += sum(isinstance(p, labels.LabelProblem) for p in problems)
        print(f"{n} transactions; " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
        for note in notes:
            print(f"note: {note}")
    elif args.command == "incomplete":
        problems = incomplete(args)
    elif args.command == "bank":
        try:
            questions = bank_import.run(args.step, args.config, args.write)
        except (bank_import.ImportProblem, bank_files.BankFileError, ledger_edit.EditError, household.SettingsError, loans.LoanProblem) as e:
            problems = [str(e)]
        else:
            print(f"{len(questions)} need an answer")
            for question in questions:
                print(f"ASK {question}")
    elif args.command == "business":
        try:
            if args.action == "add":
                text = "\n".join(business_add.run(args))
            else:
                text, problems = business_report.run(args.ledger, args.year, args.business, args.settings)
        except (OSError, ValueError) as e:
            problems = str(e).split("\n")
        else:
            print(text)
            limit = len(problems)
    elif args.command == "scan":
        problems = list(checks.file_problems(args.root))
    elif args.command == "due":
        problems = due_commands.run(args)
    elif args.command == "sanitize-acemoney":
        problems = sanitize(args)
    else:
        problems = convert(ap, args)
    for p in problems[:limit]:
        print(f"PROBLEM {p}", file=sys.stderr)
    if len(problems) > limit:
        print(f"... and {len(problems) - limit} more", file=sys.stderr)
    return 1 if problems else 0


def incomplete(args):
    loaded, errors, _ = ledger_edit.load(args.ledger)
    if errors:
        return [f"{e.source.get('filename', '?')}:{e.source.get('lineno', '?')}: {e.message}" for e in errors]
    try:
        settings = household.load(args.ledger, args.settings)
    except household.SettingsError as e:
        return [str(e)]
    counts: collections.Counter[str] = collections.Counter()
    n = 0
    for txn in loaded:
        if isinstance(txn, data.Transaction) and txn.date >= args.since:
            reasons = [r for r in status.incomplete(txn, settings) if not args.kind or r in args.kind]
            if reasons:
                n += 1
                counts.update(reasons)
                amount = max((abs(p.units.number) for p in txn.postings if p.units and p.units.number), default=0)
                print(f"{txn.date}  {amount:>12,.2f}  {', '.join(reasons)}: {status.text(txn)[:70]}")
    print(f"{n} incomplete; " + ", ".join(f"{k} {counts[k]} ({status.KINDS[k]})" for k in status.KINDS if counts[k]))
    return []


def paystub(files, config):
    problems = []
    for f in files:
        try:
            stubs = paystubs.read(f)
        except paystubs.StubError as e:
            problems.append(str(e))
            continue
        for stub in stubs:
            try:
                print(entries.entry(stub, config))
            except paystubs.StubError as e:
                problems.append(str(e))
    return problems


def sanitize(args):
    try:
        dropped = acemoney_sanitize.write(args.xml, args.out, args.force)
    except acemoney_sanitize.SanitizeError as e:
        return str(e).split("\n")
    print(f"wrote {args.out}, which converts to the same data as the export")
    print("left out: " + (", ".join(f"{k} {v}" for k, v in sorted(dropped.items())) or "nothing"))
    return []


def convert(ap, args):
    config = acemoney.load_config(args.config)
    if args.command == "convert-acemoney":
        out = Path(args.out)
        history, ledger = out / "history", out / "main.beancount"
        if not ledger.exists():
            ap.error(f"{ledger} doesn't exist; create it first, see the README")
        if not args.force:
            if history.exists() and any(history.iterdir()):
                ap.error(f"{history} already has files; use --force to overwrite them")
            for name in ("accounts.beancount", "commodities.beancount", "acemoney-rules.tsv"):
                path = out / name
                if path.exists() or path.is_symlink():
                    ap.error(f"{path} already exists; use --force to overwrite it")
        db = acemoney.to_sqlite(acemoney.read_xml(args.xml), args.db)
        print(f"wrote {acemoney.write(db, out, config)} transactions")
    else:
        ledger = args.ledger
        db = acemoney.to_sqlite(acemoney.read_xml(args.xml))
    problems, checked, count = acemoney.verify(db, ledger, config)
    print(f"{count} transactions, {checked} balances compared with AceMoney, {len(problems)} problems")
    return problems


if __name__ == "__main__":
    raise SystemExit(main())
