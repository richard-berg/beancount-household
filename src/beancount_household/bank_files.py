"""Read the files banks let you download: OFX or QFX, and Fidelity's account history CSV.

Anything unexpected is refused with the reason, never skipped. Bank files can be wrong about themselves, so what a
file says is checked against its own rows before it's trusted.
"""

import csv
import hashlib
import html
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal as D
from decimal import InvalidOperation
from pathlib import Path


class BankFileError(ValueError):
    """A file that can't be read safely."""


@dataclass(frozen=True)
class Row:
    date: date
    amount: D
    payee: str
    memo: str
    bank_id: str
    symbol: str = ""  # a fund whose shares moved with this money
    shares: D = D(0)

    @property
    def text(self) -> str:
        return f"{self.payee} {self.memo}".strip()


@dataclass
class Statement:
    source: str
    number: str  # the account number, as the file gives it
    rows: list[Row]
    balance: D | None  # None when the file doesn't give one that can be trusted
    balance_date: date | None
    opening: D | None = None  # before the first row, for files with a running balance
    notes: list[str] = field(default_factory=list)


def read(path) -> Statement:
    raw = Path(path).read_bytes()
    name = Path(path).name
    if b"<OFX>" in raw:
        return _ofx(name, raw)
    text = raw.decode("utf-8-sig", errors="replace")
    if any(line.startswith("Run Date,Action,") for line in text.splitlines()[:10]):
        return _fidelity(name, text)
    raise BankFileError(f"{name}: not a layout this can read (OFX, QFX, or Fidelity's account history CSV)")


def _number(name: str, what: str, text: str) -> D:
    try:
        value = D(text.replace(",", ""))
    except InvalidOperation:
        value = D("nan")
    if not value.is_finite():
        raise BankFileError(f"{name}: {what} {text!r} isn't a number")
    return value + 0  # some banks write zero as -0.0


# -- OFX and QFX. Version 1 leaves most tags unclosed, and version 2 is XML. The same patterns read both. --

ROW_TAGS = {"TRNTYPE", "DTPOSTED", "DTUSER", "DTAVAIL", "TRNAMT", "FITID", "REFNUM", "CHECKNUM", "SIC", "NAME", "MEMO", "STMTTRN"}


def _value(block: str, tag: str) -> str:
    m = re.search(rf"<{re.escape(tag)}>([^<]*)", block)
    return re.sub(r"\s+", " ", html.unescape(m[1])).strip() if m else ""


def _day(name: str, text: str) -> date:
    try:
        return datetime.strptime(text[:8], "%Y%m%d").date()
    except ValueError as e:
        raise BankFileError(f"{name}: {text!r} isn't a date") from e


def _ofx(name: str, raw: bytes) -> Statement:
    text = raw.decode("cp1252" if b"CHARSET:1252" in raw[:400] else "utf-8", errors="replace")
    if "<INVSTMTRS>" in text:
        raise BankFileError(f"{name}: an investment account, which this can't read yet")
    found = re.findall(r"<((?:CC)?STMTRS)>(.*?)</\1>", text, re.DOTALL)
    if len(found) != 1:
        raise BankFileError(f"{name}: has {len(found)} accounts; download one account to a file")
    body = found[0][1]
    if (currency := _value(body, "CURDEF")) != "USD":
        raise BankFileError(f"{name}: is in {currency or 'an unknown currency'}, not USD")
    rows = []
    for block in re.findall(r"<STMTTRN>(.*?)(?=<STMTTRN>|</BANKTRANLIST>)", body, re.DOTALL):
        if unknown := {t for t in re.findall(r"</?([A-Z0-9.]+)>", block)} - ROW_TAGS:
            raise BankFileError(f"{name}: a row has {', '.join(sorted(unknown))}, which this doesn't understand")
        bank_id = _value(block, "FITID")
        if not bank_id:
            raise BankFileError(f"{name}: a row on {_value(block, 'DTPOSTED')[:8]} has no bank ID")
        payee, memo = _value(block, "NAME"), _value(block, "MEMO")
        rows.append(Row(_day(name, _value(block, "DTPOSTED")), _number(name, "amount", _value(block, "TRNAMT")), payee or memo,
                        memo if payee and memo != payee else "", bank_id))
    if len(rows) != body.count("<STMTTRN>"):
        raise BankFileError(f"{name}: has {body.count('<STMTTRN>')} rows, but only {len(rows)} could be read")
    if repeats := [i for i, n in Counter(r.bank_id for r in rows).items() if n > 1]:
        raise BankFileError(f"{name}: bank ID {repeats[0]} is on more than one row")
    out = Statement(name, _value(body, "ACCTID"), rows, None, None)
    ledger = re.search(r"<LEDGERBAL>(.*?)(?=</LEDGERBAL>|<AVAILBAL>|$)", body, re.DOTALL)
    if ledger:
        balance, as_of = _number(name, "balance", _value(ledger[1], "BALAMT")), _day(name, _value(ledger[1], "DTASOF"))
        start, end = _day(name, _value(body, "DTSTART")), _day(name, _value(body, "DTEND"))
        # One bank swaps these dates, and its "current" balance is really the oldest one.
        if start > end or any(r.date > end for r in rows):
            out.notes.append(f"{name}: its dates run {start} to {end}, which don't fit its rows, so its balance of {balance} isn't used")
        elif any(r.date > as_of for r in rows):
            out.notes.append(f"{name}: has rows after its balance date, {as_of}, so its balance of {balance} isn't used")
        else:
            out.balance, out.balance_date = balance, as_of
    return out


# -- Fidelity's account history --

COLUMNS = ["Run Date", "Action", "Symbol", "Description", "Type", "Price ($)", "Quantity", "Commission ($)", "Fees ($)",
           "Accrued Interest ($)", "Amount ($)", "Cash Balance ($)", "Settlement Date"]


def _fidelity(name: str, text: str) -> Statement:
    """Rows are newest first. There are no bank IDs, so each is identified by its date, amount, text and running balance."""
    table = csv.reader(text.splitlines())
    header = next(r for r in table if r and r[0] == "Run Date")
    if header != COLUMNS:
        raise BankFileError(f"{name}: its columns have changed: {', '.join(header)}")
    rows: list[Row] = []
    balances: list[D] = []
    seen: Counter[str] = Counter()
    ended = False
    for r in table:
        if not r:
            continue
        day = r[0].strip()
        if not re.fullmatch(r"\d\d/\d\d/\d{4}", day):
            if len(r) == 1:  # Fidelity's small print occupies a single field.
                ended = True
                continue
            raise BankFileError(f"{name}: row {table.line_num}: {day!r} isn't a date in MM/DD/YYYY format")
        if ended or len(r) != len(COLUMNS):
            raise BankFileError(f"{name}: can't read the row for {r[0]}")
        try:
            when = datetime.strptime(day, "%m/%d/%Y").date()
        except ValueError as e:
            raise BankFileError(f"{name}: row {table.line_num}: {day!r} isn't a date") from e
        amount, cash = _number(name, "amount", r[10]), _number(name, "cash balance", r[11])
        shares = _number(name, "quantity", r[6] or "0")
        if shares and not r[2]:
            raise BankFileError(f"{name}: {when} moves shares, but doesn't name the fund")
        key = f"{when}|{amount.normalize():f}|{r[1]}|{cash.normalize():f}"
        seen[key] += 1
        digest = hashlib.sha256(f"{key}|{seen[key]}".encode()).hexdigest()[:12]
        payee = re.sub(r"\s*\(Cash\)$", "", r[1].strip())
        rows.append(Row(when, amount, payee, "", f"{when:%Y%m%d}-{digest}", r[2].strip() if shares else "", shares))
        balances.append(cash)
    if not rows:
        raise BankFileError(f"{name}: has no rows")
    for i in range(len(rows) - 1):
        if balances[i] != balances[i + 1] + rows[i].amount or rows[i].date < rows[i + 1].date:
            raise BankFileError(f"{name}: the running balance breaks on {rows[i].date} at {rows[i].payee!r}; a row may be missing")
    return Statement(name, name, rows, balances[0], rows[0].date, balances[-1] - rows[-1].amount)
