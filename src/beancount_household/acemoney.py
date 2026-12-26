"""Convert an AceMoney XML export into a Beancount ledger, and prove the result matches.

AceMoney conventions, checked against real data:
- Transaction type 1 is a deposit, 2 a withdrawal (amount is negative), 3 a transfer from
  the first account to the second.
- A split leg with an account is a transfer: that account moves by minus the leg's amount.
- State 2 means reconciled. Anything else is flagged `!`.
- Investment types: 1 buy, 2 sell, 3 dividend, 4 reinvest, 5 shares in, 6 shares out,
  7 short-term gain, 8 long-term gain.

Account groups and income categories differ between households; see `load_config`.

Not converted: tax lots, cost basis and capital gains.

The export also holds online banking user names and passwords. They are removed before
parsing and never reach the database or the ledger.
"""

import collections
import gzip
import os
import re
import sqlite3
import tomllib
import xml.etree.ElementTree as ET
from contextlib import suppress
from datetime import date, timedelta
from decimal import MAX_PREC, InvalidOperation, getcontext, localcontext
from decimal import Decimal as D
from pathlib import Path

from beancount import loader
from beancount.core import data

GROUPS = {"Credit cards": "Liabilities:Cards", "Loans": "Liabilities:Loans", "Demand deposit": "Assets:Bank",
          "Investment accounts": "Assets:Investments"}
INCOME = ("Wages", "Investment Income", "Gift Received")
KINDS = {1: "Buy", 2: "Sell", 3: "Dividend", 4: "Reinvest", 5: "Shares in", 6: "Shares out", 7: "Short gain", 8: "Long gain"}
GAINS = {3: "Dividends", 7: "Short-Gains", 8: "Long-Gains"}
DISCREPANCY = "Equity:Import-Discrepancy"
ATTRIBUTE = re.compile(r"""\s([^\s=<>"'/]+)\s*=\s*("[^"]*"|'[^']*')""")
LOGINS = ("UserID", "Password")

# Beancount 3.2 accepts up to 255 bytes per numeric literal, without its sign. Allow that
# many digits on each side of the point, plus carries for a 64-bit posting count.
LITERAL_LIMIT = 255
LEDGER_PRECISION = 2 * LITERAL_LIMIT + 20

SCHEMA = """
create table acct(id, name, closed, grp, num, init text, comment);
create table grp(id, name);
create table cat(id, name);
create table payee(id, name);
create table inv(id, name, sym);
create table rule(search, payee, category);
create table txn(id, date, amt text, tamt text, type, a1, s1, a2, s2, payee, cat, comment, num);
create table split(txn, n, amt text, tamt text, cat, acct, state, comment);
create table itx(txn, type, inv, div text, cnt text);
-- SQLite would coerce decimal text to floating point for unary minus.
create view post as
  select txn, date, acct,
    case when not negate then amt
         when substr(amt, 1, 1) = '-' then substr(amt, 2)
         else '-' || amt end amt
  from (
    select id txn, date, a1 acct, amt, type = 3 as negate from txn
    union all select id, date, a2, coalesce(tamt, amt), 0 from txn where type = 3
    union all select t.id, t.date, s.acct, coalesce(s.tamt, s.amt), 1 from split s join txn t on t.id = s.txn
      where s.acct is not null
  );
"""


def load_config(path=None):
    """Read account groups and income categories from TOML, on top of the defaults. See examples/acemoney.toml."""
    given = tomllib.loads(Path(path).read_text(encoding="utf-8")) if path else {}
    if unknown := set(given) - {"groups", "income"}:
        raise ValueError(f"{path}: unknown setting {', '.join(sorted(unknown))}")
    return {"groups": GROUPS | given.get("groups", {}), "income": tuple(given.get("income", INCOME))}


def read_xml(path):
    """Read an export, or a copy from `sanitize-acemoney`, without its online banking logins."""
    return parse(path, logins=False)


def parse(source, *, logins=True):
    """Parse a file, or the bytes of one. The sanitizer keeps the logins here so it can count what it leaves out."""
    raw = source if isinstance(source, bytes) else Path(source).read_bytes()
    if raw.startswith(b"\x1f\x8b"):
        raw = gzip.decompress(raw)
    s = raw.decode("cp1252", "replace")
    s = re.sub(r"^<\?xml[^>]*\?>", "", s)
    if not logins:
        # Match each attribute whole, so nothing inside another one's value is taken for a login.
        s = ATTRIBUTE.sub(lambda m: "" if m[1] in LOGINS else m[0], s)
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", s)
    s = re.sub(r"&(?!(?:amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);)", "&amp;", s)
    s = re.sub(r"\s52Week(Low|High)=", r" W52\1=", s)  # attribute names can't start with a digit
    return ET.fromstring(s)


class TransactionDateError(ValueError):
    """Identify the transaction without quoting its untrusted Date value."""


def validate_transaction_dates(root):
    for position, txn in enumerate(root.iterfind("TransactionCollection/*"), start=1):
        raw = txn.get("Date", "")
        # Round-trip because fromisoformat also accepts compact dates and ISO week dates.
        with suppress(ValueError):
            if date.fromisoformat(raw).isoformat() == raw:
                continue
        identifier = txn.find("TransactionID")
        tid = identifier.get("ID", "") if identifier is not None else ""
        where = tid if re.fullmatch(r"[0-9]+", tid) else f"at position {position} in TransactionCollection"
        raise TransactionDateError(f"transaction {where}: invalid Date, expected a calendar date in YYYY-MM-DD format")


def to_sqlite(root, path=":memory:"):
    """Load the export into SQLite. A file on disk is handy for ad hoc queries."""
    validate_transaction_dates(root)
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)

    def ref(e, tag):
        x = e.find(tag)
        return int(x.get("ID")) if x is not None else None

    def put(table, *row):
        db.execute(f"insert into {table} values({','.join('?' * len(row))})", row)

    for a in root.find("AccountCollection"):
        put("acct", ref(a, "AccountID"), a.get("Name"), a.get("IsClosed") == "TRUE", ref(a, "AccountGroupID"), a.get("Number"),
            decimal_text(a, "InitialBalance"), a.get("Comment"))
    for a in root.find("AccountGroupCollection"):
        put("grp", ref(a, "AccountGroupID"), a.get("Name"))
    for a in root.find("CategoryCollection"):
        put("cat", ref(a, "CategoryID"), a.get("Name"))
    for a in root.find("PayeeCollection"):
        put("payee", ref(a, "PayeeID"), a.get("Name"))
    for a in root.find("InvestmentCollection"):
        put("inv", ref(a, "InvestmentID"), a.get("Name"), a.get("Symbol"))
    for a in root.find("ImportRuleCollection"):
        put("rule", a.get("SearchString"), a.get("Payee"), a.get("Category"))
    for x in root.find("TransactionCollection"):
        accts = [int(q.get("ID")) for q in x.findall("AccountID")] + [None, None]
        states = [int(q.get("State")) for q in x.findall("TransactionState")] + [None, None]
        tid = ref(x, "TransactionID")
        put("txn", tid, x.get("Date"), decimal_text(x, "Amount"), decimal_text(x, "TransferAmount"),
            int(x.find("TransactionType").get("Type")), accts[0], states[0], accts[1], states[1],
            ref(x, "PayeeID"), ref(x, "CategoryID"), x.get("Comment"), x.get("Number"))
        for n, q in enumerate(x.findall("SplitList/SplitItem")):
            z = q.find("TransactionState")
            put("split", tid, n, decimal_text(q, "Amount"), decimal_text(q, "TransferAmount"), ref(q, "CategoryID"),
                ref(q, "AccountID"), int(z.get("State")) if z is not None else None, q.get("Comment"))
        q = x.find("InvestmentTransaction")
        if q is not None:
            put("itx", tid, int(q.find("InvestmentTransactionType").get("Type")), ref(q, "InvestmentID"),
                decimal_text(q, "Dividend"), decimal_text(q, "Count"))
    db.commit()
    return db


def decimal_text(element, attribute):
    """Store a validated decimal as text, keeping missing transfer amounts distinct from zero."""
    raw = element.get(attribute)
    if raw in (None, ""):
        return None
    try:
        value = D(raw)
    except InvalidOperation as exc:
        raise ValueError(f"invalid AceMoney {attribute}: expected a decimal number") from exc
    # Decimal silently strips even misplaced underscores.
    if not value.is_finite() or re.search(r"(?<!\d)_|_(?!\d)", raw):
        raise ValueError(f"invalid AceMoney {attribute}: expected a finite decimal number")
    if not getcontext().Emin <= value.adjusted() <= getcontext().Emax:
        raise ValueError(f"invalid AceMoney {attribute}: decimal exponent out of range")
    return str(without_noise(value))


def without_noise(value):
    """Undo AceMoney's floating-point noise: it exports 9.37 as 9.369999999999999.

    A binary float has at most 17 significant digits. When a shorter decimal is the same float, that is what was
    entered. Amounts in whole cents, or with more digits than a float holds, are already exact.
    """
    digits, exponent = value.as_tuple()[1:]
    if exponent < -2 and len(digits) <= 17:
        shortest = D(repr(float(value)))
        if len(shortest.as_tuple().digits) < len(digits):
            return shortest
    return value


def dec(x):
    return D(x) if x not in (None, "") else D(0)


def fmt(x):
    # Keep all significant fractional places, with at least two for cents.
    whole, _, fraction = format(x, "f").partition(".")
    literal = whole + "." + fraction.rstrip("0").ljust(2, "0")
    if len(literal.lstrip("-")) > LITERAL_LIMIT:
        raise ValueError(f"amount {x:.6e} needs more than the {LITERAL_LIMIT} characters Beancount can read; correct it in AceMoney")
    return literal


def esc(s):
    return re.sub(r"\s+", " ", (s or "").replace("\\", "/").replace('"', "'")).strip()


def component(s):
    s = s.replace("*", "").replace("'", "").replace("&", "and")
    s = re.sub(r"[^A-Za-z0-9]+", "-", s).strip("-")
    return s[:1].upper() + s[1:]


class Names:
    """Beancount names for AceMoney accounts, categories and securities."""

    def __init__(self, db, config=None):
        config = config or load_config()
        rows = db.execute("select a.id, a.name, g.name from acct a left join grp g on g.id = a.grp").fetchall()
        if missing := {str(g) for _, _, g in rows} - set(config["groups"]):
            raise ValueError(f"no ledger account configured for AceMoney group {', '.join(sorted(missing))}")
        self.accounts = {i: f"{config['groups'][g]}:{component(n)}" for i, n, g in rows}
        if len(set(self.accounts.values())) != len(self.accounts):
            raise ValueError("two AceMoney accounts have the same Beancount name")
        self.categories: dict[int, str] = {}
        for i, n in db.execute("select id, coalesce(name, '') from cat"):
            parts = ":".join(component(p) for p in n.split(":") if component(p))
            self.categories[i] = ("Income:" if n.startswith(config["income"]) else "Expenses:") + (parts or "Unnamed")
        self.symbols: dict[int, str] = {}
        for i, s in db.execute("select id, sym from inv"):
            b = re.sub(r"[^A-Z0-9-]", "", (s or "").upper().replace("_", "-")).strip("-")
            if not b or not b[0].isalpha():
                b = f"INV{i}"
            while b in self.symbols.values():
                b += f"-{i}"
            self.symbols[i] = b


class Entry:
    def __init__(self, date, reconciled, payee, narration, meta):
        self.date, self.head = date, f'{date} {"*" if reconciled else "!"} "{esc(payee)}" "{esc(narration)}"'
        self.meta, self.lines, self.accounts = meta, [], []

    def post(self, account, amount, currency="USD", price="", state=None):
        flag = "! " if state is not None and state != 2 else ""
        self.accounts.append(account)
        self.lines.append(f"  {flag}{account}  {fmt(amount)} {currency}{price}")

    def __str__(self):
        return "\n".join([self.head, *(f'  {k}: "{esc(v)}"' for k, v in self.meta.items() if v), *self.lines]) + "\n"


def entries(db, names):
    splits = collections.defaultdict(list)
    for r in db.execute("select txn, amt, tamt, cat, acct, state, comment from split order by txn, n"):
        splits[r[0]].append(r[1:])
    trades = {}
    for tid, kind, inv, div, count in db.execute("select txn, type, inv, div, cnt from itx"):
        if kind not in KINDS:
            raise ValueError(f"transaction {tid}: unsupported investment type {kind}")
        trades[tid] = (kind, inv, div, count)
    payees = dict(db.execute("select id, name from payee"))
    first = dict(db.execute("select acct, min(date) from post group by 1"))
    for i, init in db.execute("select id, init from acct"):
        if balance := dec(init):
            e = Entry(first.get(i, "1971-01-01"), True, "", "Opening Balance", {"ace_id": f"account-{i}"})
            e.post(names.accounts[i], balance)
            e.post("Equity:Opening-Balances", balance.copy_negate())
            yield e
    for tid, day, amt, tamt, kind, a1, s1, a2, s2, payee, cat, comment, number in db.execute(
            "select id, date, amt, tamt, type, a1, s1, a2, s2, payee, cat, comment, num from txn order by date, id"):
        if kind not in (1, 2, 3):
            raise ValueError(f"transaction {tid}: unsupported transaction type {kind}")
        amt, main = dec(amt), names.accounts[a1]
        narration = comment or ("Transfer" if kind == 3 else "")
        if tid in trades and not esc(comment):
            narration = f"{KINDS[trades[tid][0]]} {names.symbols[trades[tid][1]]}"
        e = Entry(day, s1 == 2, payees.get(payee, ""), narration, {"ace_id": str(tid), "number": number})
        # Sign changes and split remainders must be exact. Restore the caller's
        # context before yielding each entry.
        with localcontext(prec=MAX_PREC):
            if tid in trades:
                trade(e, trades[tid], names, main, amt, s1, tid)
            elif kind == 3:
                other = dec(tamt) if tamt is not None else amt
                e.post(main, -amt, state=s1)
                e.post(names.accounts[a2], other, state=s2)
                if other != amt:
                    e.post(DISCREPANCY, amt - other)
            else:
                e.post(main, amt, state=s1)
                legs, left = splits.get(tid), amt
                for a, ta, c, acct, state, memo in legs or ():
                    a = dec(ta if acct and ta is not None else a)
                    account = names.accounts[acct] if acct else names.categories.get(c, "Expenses:Uncategorized")
                    e.post(account, -a, state=state if acct else None)
                    if memo:
                        e.lines.append(f'    memo: "{esc(memo)}"')
                    left -= a
                if legs:
                    if left:
                        e.post(DISCREPANCY, -left)
                elif cat:
                    e.post(names.categories[cat], -amt)
                elif comment == "Opening Balance":
                    e.post("Equity:Opening-Balances", -amt)
                else:
                    e.post(("Expenses" if amt < 0 else "Income") + ":Uncategorized", -amt)
        yield e


def trade(e, itx, names, main, amt, state, tid):
    kind, inv, div, count = itx
    div, count, sym = dec(div), dec(count), names.symbols[inv]
    holding = f"{main}:{sym}"
    if amt:
        e.post(main, amt, state=state)
    if kind in (1, 2):
        e.post(holding, count if kind == 1 else -count, sym, f" @@ {fmt(abs(amt))} USD", state)
    elif kind in GAINS:
        if amt:
            e.post(f"Income:Investment-Income:{GAINS[kind]}", -amt)
    elif kind == 4:
        cost = div - amt
        if cost < 0:
            raise ValueError(f"transaction {tid}: reinvested more than the dividend")
        if count:
            e.post(holding, count, sym, f" @@ {fmt(cost)} USD", state)
        elif cost:
            e.post(DISCREPANCY, cost)
        if div:
            e.post("Income:Investment-Income:Dividends", -div)
    else:
        shares = count if kind == 5 else -count
        e.post(holding, shares, sym, "", state)
        e.post("Equity:Share-Transfers", -shares, sym)


def write(db, out, config=None):
    """Write accounts.beancount, commodities.beancount, acemoney-rules.tsv and history/YYYY.beancount."""
    out, names = Path(out), Names(db, config)
    years = collections.defaultdict(list)
    opened: dict[str, str] = {}
    last: dict[str, str] = {}
    for e in entries(db, names):  # Validate all entries before touching any files.
        years[e.date[:4]].append(str(e))
        for a in e.accounts:
            opened[a] = min(opened.get(a, e.date), e.date)
            last[a] = max(last.get(a, e.date), e.date)
    start = min(opened.values())
    info = {names.accounts[i]: (n, number, closed, c)
            for i, n, number, closed, c in db.execute("select id, name, num, closed, comment from acct")}
    lines = ["; Every account. Generated from AceMoney; edit here from now on.\n"]
    for a in sorted(set(opened) | set(info)):
        lines.append(f"{opened.get(a, start)} open {a}")
        if a in info:
            name, number, _, comment = info[a]
            lines += [f'  {k}: "{esc(v)}"' for k, v in (("name", name), ("number", number), ("note", comment)) if v]
    shut = tuple(a for a, v in info.items() if v[2])
    for a in sorted(last):
        if a in shut or a.startswith(tuple(f"{x}:" for x in shut)):
            lines.append(f"{date.fromisoformat(last[a]) + timedelta(1)} close {a}")
    (out / "history").mkdir(parents=True, exist_ok=True)
    save(out / "accounts.beancount", lines)
    save(out / "commodities.beancount", [f'{start} commodity {names.symbols[i]}\n  name: "{esc(n)}"' for i, n in db.execute(
        "select id, name from inv order by id")])
    save(out / "acemoney-rules.tsv", ["search\tpayee\tcategory"] + [
        "\t".join(re.sub(r"\s", " ", x or "") for x in r) for r in db.execute("select * from rule")])
    for year, items in sorted(years.items()):
        save(out / "history" / f"{year}.beancount", ["\n".join(items).rstrip()])
    return sum(map(len, years.values()))


def save(path, lines):
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def verify(db, main, config=None):
    """Compare the ledger with AceMoney: account balances at each year end, share positions, and category totals by year."""
    filename = os.path.abspath(os.path.expanduser(os.path.expandvars(str(main))))
    # Negative ledger literals can be wider than the XML. Preserve them during
    # parsing while keeping division for total prices (@@) bounded.
    with localcontext(prec=LEDGER_PRECISION) as ctx:
        # load_file's disk cache ignores decimal precision. Use the uncached
        # loader so an earlier reader's rounded postings cannot hide edits.
        loaded, errors, _ = loader._uncached_load_file(filename, log_timings=None, extra_validations=None, encoding=None)
        ctx.prec = MAX_PREC  # Only sums, differences and signs remain.
        return _compare(db, Names(db, config), loaded, errors)


def _compare(db, names, loaded, errors):
    cash: dict[tuple, D] = collections.defaultdict(D)
    shares: dict[str, D] = collections.defaultdict(D)
    spent: dict[tuple, D] = collections.defaultdict(D)
    ids = {e.meta["ace_id"] for e in loaded if isinstance(e, data.Transaction) and "ace_id" in e.meta}
    for e in loaded:
        if isinstance(e, data.Transaction) and "ace_id" in e.meta:
            for p in e.postings:
                if p.units is None or p.units.number is None:
                    continue
                if p.account.startswith(("Income:", "Expenses:")) and "Investment-Income:" not in p.account:
                    spent[p.account, str(e.date.year)] += p.units.number
                if p.units.currency == "USD":
                    cash[p.account, e.date.year] += p.units.number
                else:
                    shares[p.account] += p.units.number
    want: dict[tuple, D] = collections.defaultdict(D)
    for i, init in db.execute("select id, init from acct"):
        if balance := dec(init):
            year = db.execute("select min(date) from post where acct = ?", (i,)).fetchone()[0][:4]
            want[names.accounts[i], int(year)] += balance
    # SQLite SUM converts decimal text to binary floats. Add each posting in Decimal.
    for i, year, amount in db.execute("select acct, substr(date, 1, 4), amt from post"):
        want[names.accounts[i], int(year)] += dec(amount)
    problems, checked = [f"ledger error: {e.message}" for e in errors], 0
    years = range(min(y for _, y in want), max(y for _, y in want) + 1)
    for a in names.accounts.values():
        have = need = D(0)
        for y in years:
            have, need, checked = have + cash[a, y], need + want[a, y], checked + 1
            if abs(have - need) > D("0.005"):
                problems.append(f"{a} at the end of {y}: ledger {have}, AceMoney {need}")
    want_shares: dict[str, D] = collections.defaultdict(D)
    for i, inv, kind, qty in db.execute("select t.a1, x.inv, x.type, x.cnt from itx x join txn t on t.id = x.txn"):
        a = f"{names.accounts[i]}:{names.symbols[inv]}"
        want_shares[a] += -dec(qty) if kind in (2, 6) else dec(qty)
    for a, total in want_shares.items():
        checked += 1
        if abs(shares[a] - total) > D("0.0005"):
            problems.append(f"{a}: ledger {shares[a]} shares, AceMoney {total}")
    want_spent: dict[tuple, D] = collections.defaultdict(D)
    for cat, year, amount, is_split in db.execute("""
            select cat, substr(date, 1, 4), amt, 0 from txn
              where type <> 3 and id not in (select txn from split) and id not in (select txn from itx)
                and not (cat is null and coalesce(comment, '') = 'Opening Balance')
            union all select s.cat, substr(t.date, 1, 4), s.amt, 1 from split s join txn t on t.id = s.txn
              where s.acct is null and t.id not in (select txn from itx)"""):
        value = dec(amount)
        a = names.categories[cat] if cat else ("Expenses" if is_split or value < 0 else "Income") + ":Uncategorized"
        want_spent[a, year] -= value
    for key in sorted(set(spent) | set(want_spent)):
        checked += 1
        if key[0].startswith("Income:Investment-Income"):
            continue
        if abs(spent[key] - want_spent[key]) > D("0.005"):
            problems.append(f"{key[0]} in {key[1]}: ledger {spent[key]}, AceMoney {want_spent[key]}")
    count = db.execute("select count(*) from txn").fetchone()[0] + sum(1 for (x,) in db.execute("select init from acct") if dec(x))
    if len(ids) != count:
        problems.append(f"{len(ids)} transactions in the ledger, {count} expected")
    return problems, checked, count
