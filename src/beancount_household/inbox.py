"""Check a dedicated download folder before previewing bank rows."""

import argparse
import hashlib
import sys
from pathlib import Path

from . import bank_files, bank_import, household, ledger_edit


def scan(path: Path) -> list[str]:
    config = bank_import.load_config(path)
    folder = config.folder
    problems: list[str] = []
    routes: dict[Path, list[str]] = {}
    for account in config.accounts:
        for pattern in account.files:
            if Path(pattern).anchor or ".." in Path(pattern).parts:
                raise bank_import.ImportProblem("Keep patterns inside the inbox")
            matches = list(folder.glob(pattern))
            if not matches:
                problems.append(f"{account.account}: download {pattern}")
            for f in matches:
                routes.setdefault(f, []).append(account.account)
    if not folder.is_dir() or not routes:
        return problems + ["Check inbox path and download at least one configured file"]
    hashes: dict[str, Path] = {}
    periods: dict[str, list[tuple]] = {}
    for f in sorted(folder.rglob("*")):
        if f.is_symlink() or not f.resolve().is_relative_to(folder.resolve()):
            problems.append(f"{f.name}: link outside normal downloads")
            continue
        if f.is_dir():
            continue
        if not f.is_file() or f.suffix.lower() in {".tmp", ".part", ".crdownload", ".partial"}:
            problems.append(f"{f.name}: wait for download to finish")
            continue
        if len(routes.get(f, [])) != 1:
            problems.append(f"{f.name}: expected exactly one configured route")
            continue
        name = routes[f][0]
        raw = f.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if digest in hashes:
            problems.append(f"{f.name}: identical to {hashes[digest].name}, keep only one in the inbox")
            continue
        hashes[digest] = f
        statement = bank_files.read(f)
        if raw != f.read_bytes():
            problems.append(f"{f.name}: changed during scan")
            continue
        dates = [r.date for r in statement.rows]
        print(name, f.name, digest, len(dates), "rows, coverage unverified")
        if dates:
            periods.setdefault(name, []).append((min(dates), max(dates)))
        else:
            print(name, "no dated rows, verify independently")
    for name, ranges in periods.items():
        latest = None
        for start, end in sorted(ranges):
            if latest and start <= latest:
                print(name, "activity overlaps", start, latest)
            elif latest and (start - latest).days > 1:
                print(name, "check activity gap", latest, start)
            latest = max(latest, end) if latest else end
    if problems:
        return problems
    return bank_import.run("rows", path, False)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    try:
        problems = scan(parser.parse_args().config)
    except (OSError, bank_import.ImportProblem, bank_files.BankFileError, ledger_edit.EditError, household.SettingsError) as exc:
        problems = [str(exc)]
    for problem in problems:
        print(problem, file=sys.stderr)
    return int(bool(problems))


if __name__ == "__main__":
    sys.exit(main())
