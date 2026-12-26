"""Tools for a household Beancount ledger."""

import argparse
import sys
from pathlib import Path

from . import acemoney, acemoney_sanitize, business_commands, checks, due_commands, entries, labels, paystubs


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="command", required=True)
    c = sub.add_parser("paystub", help="print entries for pay stubs")
    c.add_argument("--config", required=True, help="see examples/paystubs.toml")
    c.add_argument("files", nargs="+")
    c = sub.add_parser("check", help="check a ledger for problems Beancount doesn't catch")
    c.add_argument("ledger")
    c.add_argument("--settings", help="businesses and labels (default: household.toml beside the ledger)")
    c.add_argument("--limits", help="TOML file with the number of known problems to tolerate")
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
    business_commands.add_parser(sub)
    due_commands.add_parser(sub)
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    problems = []
    limit = 50
    if args.command == "paystub":
        problems = paystub(args.files, entries.load_config(args.config))
    elif args.command == "check":
        problems, notes, counts, n = checks.run(args.ledger, args.limits, args.settings)
        limit += sum(isinstance(p, labels.LabelProblem) for p in problems)
        print(f"{n} transactions; " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
        for note in notes:
            print(f"note: {note}")
    elif args.command == "scan":
        problems = list(checks.file_problems(args.root))
    elif args.command == "business":
        problems = business_commands.run(args)
        limit = len(problems)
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
